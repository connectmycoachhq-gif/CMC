"""Booking lifecycle: every state change and money movement goes through here.

Status flow (spec "Booking status flow"):
  Requested -> Confirmed and paid -> Completed / No-show -> Coach paid
  Requested -> Declined or expired
  Confirmed -> Cancelled (refund per policy)
  Completed -> Issue reported -> Coach paid, or Refunded
Coaches are paid only from Completed, after the hold period (F-18).
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Avg, Count
from django.utils import timezone

from accounts.models import WaiverSignature
from coaches.models import CoachProfile
from core.audit import activity
from core.models import LegalDocument, SiteSettings
from core.notify import booking_summary, notify, notify_owners, policy_text, url, when

from . import slots
from .models import Booking, PackagePurchase, PaymentTransaction, RescheduleProposal, Review
from .payments import PaymentError, get_gateway
from .pricing import quote

S = Booking.Status


class BookingError(Exception):
    def __init__(self, message, alternatives=None):
        super().__init__(message)
        self.message = message
        self.alternatives = alternatives or []


# ---------------------------------------------------------------- waivers (F-14)

def waiver_documents():
    return list(LegalDocument.objects.filter(kind=LegalDocument.Kind.WAIVER).order_by("id"))


def missing_waivers(player):
    signed = set(player.waivers.values_list("document_slug", "document_version"))
    return [d for d in waiver_documents() if (d.slug, d.version) not in signed]


def sign_waivers(player, signer, signer_name, photo_consent, ip):
    for doc in missing_waivers(player):
        WaiverSignature.objects.create(
            player=player, signer=signer, signer_name=signer_name.strip(), document_slug=doc.slug,
            document_version=doc.version, photo_consent=photo_consent if doc.slug == "photo-consent" else None,
            ip_address=ip,
        )
    activity(signer, f"Signed waivers for {player.first_name}")


# ---------------------------------------------------------------- helpers

def _txn(kind, amount, booking=None, package=None, family=None, coach=None, ref="", fee=0, last4="", note="", by=None):
    return PaymentTransaction.objects.create(
        kind=kind, amount_cents=amount, booking=booking, package=package,
        family=family or (booking.family if booking else package.family if package else None),
        coach=coach or (booking.coach if booking else package.coach if package else None),
        processor_ref=ref, fee_cents=fee, card_last4=last4, note=note[:255], created_by=by,
    )


def _card_or_error(card, amount):
    if amount > 0 and not card:
        raise BookingError("Please add a card to pay for this session.")


def _remember_card(family, card):
    if card and card.get("last4") and card.get("token") != "saved":
        family.saved_card_last4 = card["last4"]
        family.saved_card_brand = card.get("brand", "Card")
        family.save(update_fields=["saved_card_last4", "saved_card_brand"])


def _use_credit(family, amount_due, booking=None, package=None, by=None):
    credit = min(family.credit_cents, amount_due)
    if credit:
        family.credit_cents -= credit
        family.save(update_fields=["credit_cents"])
        _txn(PaymentTransaction.Kind.CREDIT_USED, credit, booking=booking, package=package, family=family, by=by, note="Account credit applied")
    return credit


def _restore_credit(booking, by=None, note="Credit returned"):
    if booking.credit_applied_cents:
        fam = booking.family
        fam.credit_cents += booking.credit_applied_cents
        fam.save(update_fields=["credit_cents"])
        _txn(PaymentTransaction.Kind.CREDIT_ISSUED, booking.credit_applied_cents, booking=booking, by=by, note=note)


def _refund_card(booking, amount, by=None, note="Refund"):
    amount = min(amount, booking.refundable_cents)
    if amount <= 0:
        return 0
    ref = get_gateway().refund(booking.payment_ref, amount)
    _txn(PaymentTransaction.Kind.REFUND, amount, booking=booking, ref=ref, by=by, note=note)
    booking.refunded_cents += amount
    return amount


def _full_refund(booking, by, note):
    """Everything back to the family: card refund, credit returned, pack session returned."""
    if booking.package_id:
        booking.package_session_consumed = False
        return "The session has been returned to your package."
    if booking.status == S.REQUESTED:
        if booking.payment_ref:
            get_gateway().void(booking.payment_ref)
            _txn(PaymentTransaction.Kind.VOID, booking.total_cents - booking.credit_applied_cents, booking=booking, ref=booking.payment_ref, by=by, note=note)
        _restore_credit(booking, by)
        return "The hold on your card has been released."
    refunded = _refund_card(booking, booking.refundable_cents, by=by, note=note)
    _restore_credit(booking, by)
    parts = []
    if refunded:
        parts.append(f"${refunded / 100:,.2f} is on its way back to your card (5 to 10 business days)")
    if booking.credit_applied_cents:
        parts.append(f"${booking.credit_applied_cents / 100:,.2f} of account credit was returned")
    return (". ".join(parts) + ".") if parts else "Nothing was charged."


def is_first_with_coach(family, coach, exclude_id=None):
    qs = Booking.objects.filter(family=family, coach=coach, status__in=[S.CONFIRMED, S.COMPLETED, S.PAID_OUT, S.ISSUE, S.NO_SHOW])
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return not qs.exists()


# ---------------------------------------------------------------- create (F-06, F-07, F-19)

@transaction.atomic
def create_booking(*, family, coach, player, start, length, session_type="one_on_one", second_player=None,
                   field=None, family_address="", note="", option="single", package=None, offer=None,
                   package_any_player=False, card=None, actor=None):
    user = family.user
    if not user.email_verified:
        raise BookingError("Please confirm your email address before booking.")
    if user.is_suspended:
        raise BookingError("Your account is on hold. Please contact us.")
    if not coach.is_public:
        raise BookingError("This coach isn't taking bookings right now.")
    if player.family_id != family.pk or not player.is_active:
        raise BookingError("Please choose one of your players.")
    if session_type == "sibling":
        if not second_player or second_player.family_id != family.pk or second_player.pk == player.pk:
            raise BookingError("A sibling session needs two different players from your family.")
    else:
        second_player = None
    price = coach.price_for(session_type, length)
    if not price:
        raise BookingError("This coach doesn't offer that session length.")
    if field is not None and field.coach_id != coach.pk:
        raise BookingError("Please choose one of the coach's fields.")
    if field is None:
        if not coach.allows_family_location or not family_address.strip():
            raise BookingError("Please choose where the session will happen.")
        location_label = f"Family's location: {family_address.strip()}"
    else:
        location_label = f"{field.name}, {field.address + ', ' if field.address else ''}{field.city} {field.state}".strip()
    for p in filter(None, [player, second_player]):
        if missing_waivers(p):
            raise BookingError(f"Please sign the waivers for {p.first_name} before booking.")

    end = start + timedelta(minutes=length)
    CoachProfile.objects.select_for_update().get(pk=coach.pk)  # one booking per coach at a time
    if not slots.is_available(coach, start, end):
        raise BookingError(
            "This slot was just booked. Here are the next 3 open times.",
            alternatives=slots.next_open(coach, after=None, n=3, length=length, exclude=start),
        )

    site = SiteSettings.get()
    gateway = get_gateway()
    request_mode = coach.booking_mode == CoachProfile.BookingMode.REQUEST
    status = S.REQUESTED if request_mode else S.CONFIRMED
    now = timezone.now()
    first = is_first_with_coach(family, coach)
    common = dict(
        coach=coach, family=family, player=player, second_player=second_player, start=start, end=end,
        session_type=session_type, length_minutes=length, field=field, location_label=location_label[:255],
        note=note.strip()[:2000], status=status, is_first_with_coach=first,
        request_expires_at=now + timedelta(hours=site.request_expiry_hours) if request_mode else None,
        confirmed_at=None if request_mode else now,
    )

    try:
        if option == "buy_package":
            if not offer or offer.coach_id != coach.pk or not offer.is_active:
                raise BookingError("That package is no longer available.")
            if offer.session_type != session_type or offer.length_minutes != length:
                raise BookingError("That package is for a different session type or length.")
            q = quote(offer.total_price_cents, site)
            credit = min(family.credit_cents, q.family_cents)
            due = q.family_cents - credit
            _card_or_error(card, due)
            ref = gateway.charge(due, card, f"{offer.sessions}-session pack") if due else ""
            package = PackagePurchase.objects.create(
                coach=coach, family=family, player=None if package_any_player else player, offer=offer,
                sessions_total=offer.sessions, session_type=offer.session_type, length_minutes=offer.length_minutes,
                price_cents=q.price_cents, fee_cents=q.fee_cents, family_paid_cents=q.family_cents,
                coach_share_total_cents=q.coach_cents, payment_ref=ref,
                expires_at=now + timedelta(days=offer.expiry_days or site.package_default_expiry_days),
            )
            _use_credit(family, credit, package=package, by=actor)
            if due:
                _txn(PaymentTransaction.Kind.CHARGE, due, package=package, ref=ref, fee=q.fee_cents, last4=(card or {}).get("last4", ""), by=actor, note=f"{offer.sessions}-session pack")
            _remember_card(family, card)
            option = "package"
            notify(family.user, "package_purchased", "Your session package is ready",
                   f"You bought {offer.sessions} sessions with {coach.public_name}. Sessions expire {when(package.expires_at)}.\n"
                   f"See your packages: {url('/packages/')}")
            notify(coach.user, "package_purchased", "A family bought a package",
                   f"{family.user.public_name} bought a {offer.sessions}-session pack. You are paid per session, after each one is completed.")

        if option == "package":
            if not package or package.family_id != family.pk or package.coach_id != coach.pk:
                raise BookingError("That package can't be used with this coach.")
            if not package.is_usable:
                raise BookingError("That package has no sessions left or has expired.")
            if not package.covers_player(player):
                raise BookingError("That package is for a different player.")
            if package.session_type != session_type or package.length_minutes != length:
                raise BookingError(f"That package covers {package.length_minutes}-minute {package.get_session_type_display()} sessions.")
            booking = Booking.objects.create(
                **common, package=package, package_session_consumed=True,
                price_cents=package.per_session_price_cents, fee_cents=package.per_session_fee_cents,
                total_cents=package.per_session_value_cents, coach_share_cents=package.per_session_coach_share_cents,
            )
        else:
            q = quote(price, site)
            credit = min(family.credit_cents, q.family_cents)
            due = q.family_cents - credit
            _card_or_error(card, due)
            ref = ""
            if due:
                ref = gateway.authorize(due, card, "Session request") if request_mode else gateway.charge(due, card, "Training session")
            booking = Booking.objects.create(
                **common, price_cents=q.price_cents, fee_cents=q.fee_cents, total_cents=q.family_cents,
                coach_share_cents=q.coach_cents, credit_applied_cents=credit, payment_ref=ref,
                charged_cents=0 if request_mode else due,
            )
            _use_credit(family, credit, booking=booking, by=actor)
            if due:
                kind = PaymentTransaction.Kind.AUTHORIZATION if request_mode else PaymentTransaction.Kind.CHARGE
                _txn(kind, due, booking=booking, ref=ref, fee=q.fee_cents, last4=(card or {}).get("last4", ""), by=actor)
            _remember_card(family, card)
    except PaymentError as e:
        raise BookingError(str(e))

    activity(family.user, f"Booked {coach.public_name} for {when(start)} (#{booking.pk})", actor=actor)
    activity(coach.user, f"New {'request' if request_mode else 'booking'} from {family.user.public_name} (#{booking.pk})")
    transaction.on_commit(lambda: _after_create(booking.pk))
    return booking


def _after_create(booking_id):
    b = Booking.objects.select_related("coach__user", "family__user", "player").get(pk=booking_id)
    site = SiteSettings.get()
    if b.status == S.REQUESTED:
        notify(b.family.user, "booking_requested", f"Request sent to {b.coach.public_name}",
               f"Your request is with {b.coach.public_name}. They have {site.request_expiry_hours} hours to accept. "
               f"Your card is authorized but not charged until they accept.\n\n{booking_summary(b)}\n\n{policy_text()}")
        notify(b.coach.user, "booking_requested", "New session request: please reply within 12 hours",
               f"{b.family.user.public_name} requested a session.\n\n{booking_summary(b, 'coach')}\n\nAccept or decline: {url(b.get_absolute_url())}",
               sms=f"New request for {when(b.start)}. Reply in {site.request_expiry_hours}h: {url(b.get_absolute_url())}")
    else:
        _notify_confirmed(b)
    from coaches import gcal
    gcal.push_booking(b)


def _notify_confirmed(b):
    notify(b.family.user, "booking_confirmed", f"Confirmed: {b.coach.public_name}, {when(b.start)}",
           f"Your session is booked.\n\n{booking_summary(b)}\n\nAdd to calendar: {url(b.get_absolute_url())}\n\n{policy_text()}")
    notify(b.coach.user, "booking_confirmed", f"New session: {b.player.first_name}, {when(b.start)}",
           f"You have a new session.\n\n{booking_summary(b, 'coach')}",
           sms=f"New session {when(b.start)} at {b.location_label[:60]}. {url(b.get_absolute_url())}")


# ---------------------------------------------------------------- requests

@transaction.atomic
def accept_request(booking, by):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.REQUESTED:
        raise BookingError("This request has already been answered.")
    if b.request_expires_at and b.request_expires_at < timezone.now():
        expire_request(b)
        raise BookingError("This request expired, so the family's card hold was released.")
    due = b.total_cents - b.credit_applied_cents if not b.package_id else 0
    if due and b.payment_ref:
        get_gateway().capture(b.payment_ref, due)
        _txn(PaymentTransaction.Kind.CHARGE, due, booking=b, ref=b.payment_ref, fee=b.fee_cents, by=by, note="Captured on acceptance")
        b.charged_cents = due
    b.status = S.CONFIRMED
    b.confirmed_at = timezone.now()
    b.save()
    activity(b.coach.user, f"Accepted request #{b.pk}", actor=by)
    transaction.on_commit(lambda: _notify_confirmed(Booking.objects.get(pk=b.pk)))
    return b


@transaction.atomic
def decline_request(booking, by, reason=""):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.REQUESTED:
        raise BookingError("This request has already been answered.")
    msg = _full_refund(b, by, "Request declined")
    b.status = S.DECLINED
    b.cancel_reason = reason[:255]
    b.cancelled_at = timezone.now()
    b.save()
    notify(b.family.user, "request_declined", f"{b.coach.public_name} can't make {when(b.start)}",
           f"Sorry, {b.coach.public_name} declined this request{': ' + reason if reason else ''}. {msg}\n\n"
           f"Find another time: {url(b.coach.get_absolute_url())}")
    return b


def expire_request(b):
    msg = _full_refund(b, None, "Request expired")
    b.status = S.EXPIRED
    b.cancelled_at = timezone.now()
    b.save()
    notify(b.family.user, "request_expired", "Your session request expired",
           f"{b.coach.public_name} didn't reply in time, so your request for {when(b.start)} expired. {msg}\n\n"
           f"Book another time or another coach: {url('/coaches/')}")
    notify(b.coach.user, "request_expired", "A session request expired",
           f"The request for {when(b.start)} expired because it wasn't answered in time.")


# ---------------------------------------------------------------- cancel (F-15)

def cancellation_preview(booking, user):
    """Plain-English outcome shown before someone confirms a cancellation."""
    site = SiteSettings.get()
    hours = (booking.start - timezone.now()).total_seconds() / 3600
    if user.is_coach:
        return "full", "The family gets a full refund. Repeated coach cancellations are flagged to ConnectMyCoach."
    if booking.status == S.REQUESTED or hours >= site.free_cancel_hours:
        return "full", "You'll get a full refund." if not booking.package_id else "The session goes back to your package."
    return "none", (
        f"This session starts in less than {site.free_cancel_hours} hours, so it can't be refunded and the coach is paid. "
        "If the weather is the problem, message your coach: they can reschedule for free."
    )


@transaction.atomic
def cancel_booking(booking, by, reason="", weather=False, refund_cents=None, cancel_payout=True):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status not in Booking.UPCOMING:
        raise BookingError("Only upcoming sessions can be cancelled.")
    site = SiteSettings.get()
    now = timezone.now()
    hours = (b.start - now).total_seconds() / 3600
    msg = ""
    if by.is_owner:
        b.cancel_kind = Booking.CancelKind.OWNER
        if refund_cents is None or refund_cents >= b.refundable_cents:
            msg = _full_refund(b, by, "Cancelled by ConnectMyCoach")
            b.coach_share_cents = 0
        else:
            msg = f"${_refund_card(b, refund_cents, by, 'Partial refund on cancellation') / 100:,.2f} refunded."
            if cancel_payout:
                b.coach_share_cents = 0
            else:
                b.payout_hold_until = b.end
    elif weather and by.is_coach:
        b.cancel_kind = Booking.CancelKind.WEATHER
        msg = _full_refund(b, by, "Weather cancellation")
        b.coach_share_cents = 0
    elif by.is_coach:
        b.cancel_kind = Booking.CancelKind.COACH
        msg = _full_refund(b, by, "Coach cancelled")
        b.coach_share_cents = 0
        recent = Booking.objects.filter(coach=b.coach, cancel_kind=Booking.CancelKind.COACH, cancelled_at__gte=now - timedelta(days=90)).count() + 1
        if recent >= site.coach_cancel_flag_count:
            transaction.on_commit(lambda: notify_owners(
                "coach_flagged", f"Coach flagged: {b.coach.public_name} cancelled {recent} times in 90 days",
                f"Review the coach: {url(f'/owner/coaches/{b.coach.pk}/')}"))
    elif b.status == S.REQUESTED or hours >= site.free_cancel_hours:
        b.cancel_kind = Booking.CancelKind.FAMILY_EARLY
        msg = _full_refund(b, by, "Family cancelled in time")
        b.coach_share_cents = 0
    else:
        b.cancel_kind = Booking.CancelKind.FAMILY_LATE
        msg = "This late cancellation is not refunded."
        b.payout_hold_until = b.end  # coach still gets their full share once the session time has passed
    b.status = S.CANCELLED
    b.cancelled_at = now
    b.cancelled_by = by
    b.cancel_reason = reason[:255]
    b.save()
    activity(b.family.user, f"Session #{b.pk} cancelled ({b.get_cancel_kind_display()})", actor=by)
    activity(b.coach.user, f"Session #{b.pk} cancelled ({b.get_cancel_kind_display()})", actor=by)
    from coaches import gcal
    transaction.on_commit(lambda: gcal.remove_booking(b))
    who = "ConnectMyCoach" if by.is_owner else ("your coach" if by.is_coach else "you")
    notify(b.family.user, "booking_cancelled", f"Cancelled: {when(b.start)}",
           f"This session was cancelled by {who}{' (weather)' if weather else ''}.{' Reason: ' + reason if reason else ''}\n{msg}\n\n{booking_summary(b)}")
    notify(b.coach.user, "booking_cancelled", f"Cancelled: {b.player.first_name}, {when(b.start)}",
           f"This session was cancelled ({b.get_cancel_kind_display().lower()}).{' Reason: ' + reason if reason else ''}"
           + (" You will still be paid your full share." if b.cancel_kind == Booking.CancelKind.FAMILY_LATE else ""),
           sms=f"Cancelled: {when(b.start)} with {b.player.first_name}.")
    return b, msg


# ---------------------------------------------------------------- complete, issues, payouts (F-18)

@transaction.atomic
def mark_complete(booking, by, no_show=False):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.CONFIRMED:
        raise BookingError("This session can't be marked complete.")
    if not b.has_ended:
        raise BookingError("You can mark the session complete once it has ended.")
    _complete(b, no_show=no_show, by=by)
    return b


def _complete(b, no_show=False, by=None, auto=False):
    site = SiteSettings.get()
    now = timezone.now()
    b.status = S.NO_SHOW if no_show else S.COMPLETED
    b.completed_at = now
    b.payout_hold_until = now + timedelta(hours=site.issue_window_hours)
    b.save()
    how = "automatically" if auto else "by your coach"
    if no_show:
        notify(b.family.user, "session_completed", "Your coach marked a no-show",
               f"{b.coach.public_name} marked the session on {when(b.start)} as a no-show. Under the cancellation policy it isn't refunded.\n"
               f"If this is wrong, report a problem within {site.issue_window_hours} hours: {url(b.get_absolute_url())}")
    else:
        notify(b.family.user, "session_completed", f"How was training with {b.coach.public_name}?",
               f"Your session on {when(b.start)} was marked complete {how}.\n\n"
               f"Leave a review (takes 30 seconds): {url(b.get_absolute_url())}#review\n"
               f"Something wrong? Report it within {site.issue_window_hours} hours from the same page.\n"
               f"Book again: {url(b.coach.get_absolute_url())}")


def can_report_issue(b):
    now = timezone.now()
    if b.paid_out_at:
        return False
    if b.status == S.CONFIRMED:
        return b.start <= now
    if b.status in (S.COMPLETED, S.NO_SHOW):
        return b.payout_hold_until is None or now <= b.payout_hold_until
    return False


@transaction.atomic
def report_issue(booking, by, description, satisfaction=False):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if not can_report_issue(b):
        raise BookingError("The window to report a problem with this session has closed. Please contact us instead.")
    if satisfaction and not b.is_first_with_coach:
        raise BookingError("The satisfaction credit is only for a first session with a new coach.")
    b.status = S.ISSUE
    b.issue_description = description.strip()[:2000]
    b.issue_reported_at = timezone.now()
    b.issue_is_satisfaction_claim = satisfaction
    b.save()
    activity(b.family.user, f"Reported a problem with session #{b.pk}", actor=by)
    notify_owners("issue_reported", f"Issue reported on booking #{b.pk}" + (" (satisfaction credit)" if satisfaction else ""),
                  f"{b.family.user.get_full_name()} reported: {b.issue_description}\n\nThe coach payout is paused.\n"
                  f"Resolve: {url(f'/owner/bookings/{b.pk}/')}")
    return b


@transaction.atomic
def resolve_issue(booking, by, refund_cents=0, coach_payout_cents=None, as_credit=False, note=""):
    """Owner decision on a reported issue: pay the coach, refund the family, or both."""
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.ISSUE:
        raise BookingError("This booking has no open issue.")
    refund_cents = max(int(refund_cents or 0), 0)
    if refund_cents:
        if b.package_id:
            b.package_session_consumed = False
        elif as_credit:
            fam = b.family
            fam.credit_cents += refund_cents
            fam.save(update_fields=["credit_cents"])
            _txn(PaymentTransaction.Kind.CREDIT_ISSUED, refund_cents, booking=b, by=by, note=note or "Satisfaction credit")
        else:
            _refund_card(b, refund_cents, by=by, note=note or "Refund after reported issue")
    b.coach_share_cents = b.coach_share_cents if coach_payout_cents is None else max(int(coach_payout_cents), 0)
    b.status = S.COMPLETED if b.coach_share_cents else S.REFUNDED
    b.payout_hold_until = timezone.now()
    b.save()
    if b.coach_share_cents:
        pay_coach(b)
    result = []
    if refund_cents:
        result.append("credit added to your account" if as_credit else "a refund to your card" if not b.package_id else "the session returned to your package")
    notify(b.family.user, "account", "Update on the problem you reported",
           f"We've reviewed your report about the session on {when(b.start)}." + (f" Outcome: {', '.join(result)}." if result else " The session stands as completed.")
           + (f"\nNote: {note}" if note else ""))
    return b


def pay_coach(b):
    """Send the coach's share. Called only after the hold ends or an owner resolves an issue."""
    if b.paid_out_at or not b.coach_share_cents:
        return None
    coach = b.coach
    try:
        ref = get_gateway().transfer(coach.stripe_account_id, b.coach_share_cents, f"Booking {b.pk}")
    except PaymentError:
        return None
    _txn(PaymentTransaction.Kind.TRANSFER, b.coach_share_cents, booking=b, ref=ref, note="Coach share")
    b.paid_out_at = timezone.now()
    b.payout_ref = ref
    if b.status in (S.COMPLETED, S.NO_SHOW):
        b.status = S.PAID_OUT
    b.save()
    notify(coach.user, "payout_sent", f"Payout sent: ${b.coach_share_cents / 100:,.2f}",
           f"We sent ${b.coach_share_cents / 100:,.2f} for your session on {when(b.start)}. "
           "Stripe pays it to your bank on its normal schedule.")
    return ref


@transaction.atomic
def owner_refund(booking, by, amount_cents, reason, cancel_payout=False, as_credit=False):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    amount_cents = int(amount_cents)
    if amount_cents <= 0:
        raise BookingError("Enter an amount to refund.")
    if as_credit:
        fam = b.family
        fam.credit_cents += amount_cents
        fam.save(update_fields=["credit_cents"])
        _txn(PaymentTransaction.Kind.CREDIT_ISSUED, amount_cents, booking=b, by=by, note=reason or "Owner credit")
    else:
        if amount_cents > b.refundable_cents:
            raise BookingError(f"You can refund at most ${b.refundable_cents / 100:,.2f} to the card for this booking.")
        _refund_card(b, amount_cents, by=by, note=reason or "Owner refund")
    if cancel_payout and not b.paid_out_at:
        b.coach_share_cents = 0
        if b.status in (S.COMPLETED, S.NO_SHOW, S.ISSUE):
            b.status = S.REFUNDED
    b.save()
    notify(b.family.user, "account", "A refund is on its way" if not as_credit else "We added credit to your account",
           f"${amount_cents / 100:,.2f} for your session on {when(b.start)}." + (f" Note: {reason}" if reason else ""))
    return b


# ---------------------------------------------------------------- reschedule (F-15)

@transaction.atomic
def propose_reschedule(booking, by, new_start):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.CONFIRMED or b.has_ended:
        raise BookingError("Only upcoming confirmed sessions can be moved.")
    new_end = new_start + timedelta(minutes=b.length_minutes)
    if new_start <= timezone.now():
        raise BookingError("Please pick a time in the future.")
    if not slots.is_available(b.coach, new_start, new_end, exclude_booking_id=b.pk, ignore_notice=by.is_coach):
        raise BookingError("That time isn't open on the coach's calendar.",
                           alternatives=slots.next_open(b.coach, n=3, length=b.length_minutes))
    b.reschedules.filter(status=RescheduleProposal.Status.PENDING).update(status=RescheduleProposal.Status.WITHDRAWN)
    p = RescheduleProposal.objects.create(booking=b, proposed_by=by, new_start=new_start, new_end=new_end)
    other = b.family.user if by.is_coach else b.coach.user
    notify(other, "reschedule_proposed", "New time proposed for your session",
           f"{by.public_name} proposed moving the session on {when(b.start)} to {when(new_start)}.\n"
           f"Accept or decline in one tap: {url(b.get_absolute_url())}",
           sms=f"{by.public_name} proposed a new time: {when(new_start)}. {url(b.get_absolute_url())}")
    return p


@transaction.atomic
def respond_reschedule(proposal, by, accept):
    p = RescheduleProposal.objects.select_for_update().get(pk=proposal.pk)
    b = Booking.objects.select_for_update().get(pk=p.booking_id)
    if p.status != RescheduleProposal.Status.PENDING:
        raise BookingError("This proposal was already answered.")
    if p.proposed_by_id == by.pk:
        raise BookingError("The other side needs to answer this proposal.")
    p.responded_at = timezone.now()
    if not accept:
        p.status = RescheduleProposal.Status.DECLINED
        p.save()
        notify(p.proposed_by, "reschedule_proposed", "Your proposed time was declined",
               f"{by.public_name} declined moving the session to {when(p.new_start)}. The original time ({when(b.start)}) stands.")
        return b
    CoachProfile.objects.select_for_update().get(pk=b.coach_id)
    if not slots.is_available(b.coach, p.new_start, p.new_end, exclude_booking_id=b.pk, ignore_notice=True):
        p.status = RescheduleProposal.Status.DECLINED
        p.save()
        raise BookingError("That time was just taken. Please propose another time.")
    old = b.start
    b.start, b.end = p.new_start, p.new_end
    b.reminder_sent = False
    b.save()
    p.status = RescheduleProposal.Status.ACCEPTED
    p.save()
    from coaches import gcal
    transaction.on_commit(lambda: gcal.push_booking(b))
    for u in (b.family.user, b.coach.user):
        notify(u, "booking_rescheduled", f"Session moved to {when(b.start)}",
               f"The session originally on {when(old)} is now {when(b.start)}.\n\n{booking_summary(b, 'coach' if u.is_coach else 'family')}",
               sms=f"Session moved to {when(b.start)}.")
    return b


# ---------------------------------------------------------------- reviews (F-09)

def can_review(b):
    if b.status not in (S.COMPLETED, S.PAID_OUT) or not b.completed_at:
        return False
    if hasattr(b, "review"):
        return False
    return timezone.now() <= b.completed_at + timedelta(days=SiteSettings.get().review_window_days)


def leave_review(booking, by, stars, text):
    if booking.family.user_id != by.pk:
        raise BookingError("Only the family who booked can review this session.")
    if not can_review(booking):
        raise BookingError("Reviews can be left once per completed session, within 14 days.")
    stars = int(stars)
    if not 1 <= stars <= 5:
        raise BookingError("Please choose 1 to 5 stars.")
    r = Review.objects.create(booking=booking, coach=booking.coach, family=booking.family, stars=stars, text=text.strip()[:1000])
    recompute_rating(booking.coach)
    return r


def recompute_rating(coach):
    agg = coach.reviews.filter(is_hidden=False).aggregate(avg=Avg("stars"), n=Count("id"))
    coach.rating_avg = round(agg["avg"] or 0, 2)
    coach.rating_count = agg["n"]
    coach.save(update_fields=["rating_avg", "rating_count"])


# ---------------------------------------------------------------- packages (F-19)

@transaction.atomic
def refund_unused_sessions(pack, by, note=""):
    p = PackagePurchase.objects.select_for_update().get(pk=pack.pk)
    left = p.sessions_left
    if not left:
        raise BookingError("This package has no unused sessions.")
    amount = left * p.per_session_value_cents
    ref = get_gateway().refund(p.payment_ref, amount) if p.payment_ref else ""
    _txn(PaymentTransaction.Kind.REFUND, amount, package=p, ref=ref, by=by, note=note or f"Refund of {left} unused sessions")
    p.refunded_sessions += left
    p.refunded_cents += amount
    p.status = PackagePurchase.Status.REFUNDED
    p.save()
    notify(p.family.user, "account", "Package refund on its way",
           f"We refunded {left} unused session{'s' if left > 1 else ''} (${amount / 100:,.2f}) from your package with {p.coach.public_name}.")
    return amount


@transaction.atomic
def move_package(pack, new_coach, by):
    p = PackagePurchase.objects.select_for_update().get(pk=pack.pk)
    if not new_coach.is_public:
        raise BookingError("Please choose an approved coach.")
    if not new_coach.price_for(p.session_type, p.length_minutes):
        raise BookingError(f"{new_coach.public_name} doesn't offer {p.length_minutes}-minute {p.get_session_type_display()} sessions.")
    old = p.coach
    p.original_coach = p.original_coach or old
    p.coach = new_coach
    # The new coach's share per session matches what the pack pays out.
    p.save()
    activity(p.family.user, f"Package #{p.pk} moved from {old.public_name} to {new_coach.public_name}", actor=by)
    notify(new_coach.user, "package_purchased", "A family's package moved to you",
           f"{p.family.user.public_name}'s package ({p.sessions_left} sessions left) now books with you.")
    return p


# ---------------------------------------------------------------- suspension (F-24)

@transaction.atomic
def suspend_coach(coach, by, reason):
    coach.status = CoachProfile.Status.SUSPENDED
    coach.status_reason = reason
    coach.save(update_fields=["status", "status_reason"])
    cancelled = 0
    for b in Booking.objects.filter(coach=coach, status__in=Booking.UPCOMING, start__gt=timezone.now()):
        msg = _full_refund(b, by, "Coach unavailable")
        b.status = S.CANCELLED
        b.cancel_kind = Booking.CancelKind.COACH_SUSPENDED
        b.cancelled_at = timezone.now()
        b.cancelled_by = by
        b.coach_share_cents = 0
        b.save()
        cancelled += 1
        notify(b.family.user, "booking_cancelled", f"Cancelled: {when(b.start)}",
               f"{coach.public_name} is no longer available, so we cancelled your session on {when(b.start)}. {msg}\n"
               f"Find another coach: {url('/coaches/')}")
    for p in PackagePurchase.objects.filter(coach=coach, status=PackagePurchase.Status.ACTIVE):
        if p.sessions_left:
            notify(p.family.user, "account", "Choose what happens to your package",
                   f"{coach.public_name} is no longer coaching on ConnectMyCoach. You have {p.sessions_left} unused sessions. "
                   f"Choose a refund or move them to another coach: {url('/packages/')}")
    activity(coach.user, f"Suspended: {reason}", actor=by)
    return cancelled
