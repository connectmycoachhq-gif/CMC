"""Booking lifecycle: every state change and money movement goes through here.

Status flow (spec "Booking status flow", Dec 6 payments):
  Requested -> Confirmed and paid -> Completed / No-show
  Requested -> Declined or expired (card hold released)
  Confirmed -> Cancelled (refund per policy)
  Completed -> Issue reported -> Completed (refund decided by the owner) or Refunded
Payments are Stripe direct charges on the player's own account, so the player is paid when the charge
succeeds; there is no payout hold (F-18). Refunds come out of the player's Stripe balance and the platform
returns its share of the application fee (see `pricing.refund_split`).
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Avg, Count, F, Sum
from django.utils import timezone

from accounts.models import WaiverSignature
from coaches.models import CoachProfile
from compliance import nil
from compliance.models import AthleteRecord
from compliance.services import athlete_for
from core.audit import activity
from core.models import LegalDocument, SiteSettings
from core.notify import booking_summary, notify, notify_owners, policy_text, url, when

from . import slots
from .models import Booking, PackagePurchase, PaymentTransaction, RescheduleProposal, Review
from .payments import PaymentError, get_gateway
from .pricing import dollars, refund_split, single_split, split

S = Booking.Status
TX = PaymentTransaction.Kind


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

def _txn(kind, amount, booking=None, package=None, family=None, coach=None, ref="", fee=0, processing=0, player=0,
         last4="", note="", by=None):
    coach = coach or (booking.coach if booking else package.coach if package else None)
    return PaymentTransaction.objects.create(
        kind=kind, amount_cents=amount, booking=booking, package=package,
        family=family or (booking.family if booking else package.family if package else None),
        coach=coach, athlete=athlete_for(coach.user) if coach else None,
        processor_ref=ref, fee_cents=fee, processing_fee_cents=processing, player_cents=player, card_last4=last4,
        note=note[:255], created_by=by,
    )


def _card_or_error(card, amount):
    if amount > 0 and not card:
        raise BookingError("Please add a card to pay for this session.")


def _remember_card(family, card):
    if card and card.get("last4") and card.get("token") != "saved":
        family.saved_card_last4 = card["last4"]
        family.saved_card_brand = card.get("brand", "Card")
        family.save(update_fields=["saved_card_last4", "saved_card_brand"])


def _locked_athlete(coach):
    """The coach's player record, locked so a processing credit is never repaid twice."""
    a = AthleteRecord.objects.select_for_update().get(pk=athlete_for(coach.user).pk)
    if not a.can_take_payments:
        raise BookingError("This coach can't take payments right now. Please try again later.")
    return a


def _repay_credit(athlete, used):
    if used:
        AthleteRecord.objects.filter(pk=athlete.pk).update(processing_credit_cents=F("processing_credit_cents") - used)


def _charge_note(base, used):
    return base + (f" (includes {dollars(used)} processing repaid to the player)" if used else "")


def _fee_refunded(obj):
    flt = {"booking": obj} if isinstance(obj, Booking) else {"package": obj}
    return PaymentTransaction.objects.filter(kind=TX.REFUND, **flt).aggregate(s=Sum("fee_cents"))["s"] or 0


def _refund_direct(obj, amount, by=None, note="Refund"):
    """Refund part of a booking's or pack's charge from the player's Stripe balance (F-18, F-19)."""
    is_booking = isinstance(obj, Booking)
    charged = obj.charged_cents if is_booking else obj.family_paid_cents
    amount = min(int(amount), charged - obj.refunded_cents)
    if amount <= 0 or not obj.payment_ref:
        return 0
    athlete = AthleteRecord.objects.select_for_update().get(pk=athlete_for(obj.coach.user).pk)
    fee_back, credit, player_cost = refund_split(
        charged, obj.fee_cents, obj.processing_fee_cents, obj.application_fee_cents - _fee_refunded(obj), amount)
    ref = get_gateway().refund(obj.payment_ref, amount, account=athlete.stripe_account_id, application_fee_refund_cents=fee_back)
    target = {"booking": obj} if is_booking else {"package": obj}
    _txn(TX.REFUND, amount, ref=ref, fee=fee_back, player=-player_cost, by=by, note=note, **target)
    if credit:
        AthleteRecord.objects.filter(pk=athlete.pk).update(processing_credit_cents=F("processing_credit_cents") + credit)
        _txn(TX.PROCESSING_CREDIT, credit, by=by, note="Stripe keeps its fee on refunds: repaid to the player out of later platform fees", **target)
    obj.refunded_cents += amount
    if is_booking:
        obj.coach_share_cents = max(obj.coach_share_cents - player_cost, 0)
    return amount


def _full_refund(booking, by, note):
    """Everything back to the family: card refund (or hold released), or the session returned to the pack."""
    if booking.package_id:
        booking.package_session_consumed = False
        booking.coach_share_cents = 0
        return "The session has been returned to your package."
    if booking.status == S.REQUESTED:
        if booking.payment_ref:
            get_gateway().void(booking.payment_ref, account=athlete_for(booking.coach.user).stripe_account_id)
            _txn(TX.VOID, booking.total_cents, booking=booking, ref=booking.payment_ref, by=by, note=note)
        booking.coach_share_cents = 0
        return "The hold on your card has been released."
    refunded = _refund_direct(booking, booking.refundable_cents, by=by, note=note)
    return f"{dollars(refunded)} is on its way back to your card (5 to 10 business days)." if refunded else "Nothing was charged."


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
        athlete = _locked_athlete(coach)
        acct = athlete.stripe_account_id
        if option == "buy_package":
            if not offer or offer.coach_id != coach.pk or not offer.is_active:
                raise BookingError("That package is no longer available.")
            if offer.session_type != session_type or offer.length_minutes != length:
                raise BookingError("That package is for a different session type or length.")
            sp = split(offer.total_price_cents, offer.player_share_cents, site, credit_cents=athlete.processing_credit_cents)
            _card_or_error(card, sp.total_cents)
            ref = gateway.charge(sp.total_cents, card, f"{offer.sessions}-session pack", account=acct,
                                 application_fee_cents=sp.application_fee_cents)
            package = PackagePurchase.objects.create(
                coach=coach, family=family, player=None if package_any_player else player, offer=offer,
                sessions_total=offer.sessions, session_type=offer.session_type, length_minutes=offer.length_minutes,
                price_cents=sp.player_cents, fee_cents=sp.fee_cents, processing_fee_cents=sp.processing_cents,
                application_fee_cents=sp.application_fee_cents, family_paid_cents=sp.total_cents,
                coach_share_total_cents=sp.player_cents, payment_ref=ref,
                expires_at=now + timedelta(days=offer.expiry_days or site.package_default_expiry_days),
            )
            _repay_credit(athlete, sp.credit_cents)
            _txn(TX.CHARGE, sp.total_cents, package=package, ref=ref, fee=sp.application_fee_cents, processing=sp.processing_cents,
                 player=sp.player_receives_cents, last4=(card or {}).get("last4", ""), by=actor,
                 note=_charge_note(f"{offer.sessions}-session pack", sp.credit_cents))
            nil.after_charge(athlete, family, sp.total_cents, f"{offer.sessions}-session training pack", single_package=True)
            _remember_card(family, card)
            option = "package"
            notify(family.user, "package_purchased", "Your session package is ready",
                   f"You bought {offer.sessions} sessions with {coach.public_name} for {dollars(sp.total_cents)}. "
                   f"Sessions expire {when(package.expires_at)}.\nSee your packages: {url('/packages/')}")
            notify(coach.user, "package_purchased", "A family bought a package",
                   f"{family.user.public_name} bought a {offer.sessions}-session pack. Your share, {dollars(sp.player_cents)} "
                   f"({offer.sessions} x {dollars(sp.player_cents // offer.sessions)}), was paid to your Stripe account today.")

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
                processing_fee_cents=package.per_session_processing_cents, total_cents=package.per_session_value_cents,
                coach_share_cents=package.per_session_coach_share_cents,
            )
        else:
            sp = single_split(price, site, credit_cents=0 if request_mode else athlete.processing_credit_cents)
            _card_or_error(card, sp.total_cents)
            if request_mode:  # the application fee is set when the hold is captured
                ref = gateway.authorize(sp.total_cents, card, "Session request", account=acct, application_fee_cents=sp.fee_cents)
            else:
                ref = gateway.charge(sp.total_cents, card, "Training session", account=acct, application_fee_cents=sp.application_fee_cents)
            booking = Booking.objects.create(
                **common, price_cents=price, fee_cents=sp.fee_cents, processing_fee_cents=sp.processing_cents,
                application_fee_cents=0 if request_mode else sp.application_fee_cents, total_cents=sp.total_cents,
                coach_share_cents=price, payment_ref=ref, charged_cents=0 if request_mode else sp.total_cents,
            )
            last4 = (card or {}).get("last4", "")
            if request_mode:
                _txn(TX.AUTHORIZATION, sp.total_cents, booking=booking, ref=ref, last4=last4, by=actor)
            else:
                _repay_credit(athlete, sp.credit_cents)
                _txn(TX.CHARGE, sp.total_cents, booking=booking, ref=ref, fee=sp.application_fee_cents, processing=sp.processing_cents,
                     player=sp.player_receives_cents, last4=last4, by=actor, note=_charge_note("Training session", sp.credit_cents))
                nil.after_charge(athlete, family, sp.total_cents, f"Training session on {when(start)}")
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
    if not b.package_id and b.payment_ref:
        athlete = AthleteRecord.objects.select_for_update().get(pk=athlete_for(b.coach.user).pk)
        used = min(athlete.processing_credit_cents, b.fee_cents)
        try:
            get_gateway().capture(b.payment_ref, b.total_cents, account=athlete.stripe_account_id, application_fee_cents=b.fee_cents - used)
        except PaymentError as e:
            raise BookingError(str(e))
        _repay_credit(athlete, used)
        b.application_fee_cents, b.charged_cents = b.fee_cents - used, b.total_cents
        _txn(TX.CHARGE, b.total_cents, booking=b, ref=b.payment_ref, fee=b.application_fee_cents, processing=b.processing_fee_cents,
             player=b.total_cents - b.application_fee_cents - b.processing_fee_cents, by=by, note=_charge_note("Captured on acceptance", used))
        nil.after_charge(athlete, b.family, b.total_cents, f"Training session on {when(b.start)}")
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
        f"This session starts in less than {site.free_cancel_hours} hours, so it can't be refunded and the coach keeps the payment. "
        "If the weather is the problem, message your coach: they can reschedule for free."
    )


@transaction.atomic
def cancel_booking(booking, by, reason="", weather=False, refund_cents=None):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status not in Booking.UPCOMING:
        raise BookingError("Only upcoming sessions can be cancelled.")
    site = SiteSettings.get()
    now = timezone.now()
    hours = (b.start - now).total_seconds() / 3600
    msg = ""
    if by.is_owner:
        b.cancel_kind = Booking.CancelKind.OWNER
        if refund_cents is None or refund_cents >= b.refundable_cents or b.status == S.REQUESTED or b.package_id:
            msg = _full_refund(b, by, "Cancelled by ConnectMyCoach")
        else:
            msg = f"{dollars(_refund_direct(b, refund_cents, by, 'Partial refund on cancellation'))} refunded."
    elif weather and by.is_coach:
        b.cancel_kind = Booking.CancelKind.WEATHER
        msg = _full_refund(b, by, "Weather cancellation")
    elif by.is_coach:
        b.cancel_kind = Booking.CancelKind.COACH
        msg = _full_refund(b, by, "Coach cancelled")
        recent = Booking.objects.filter(coach=b.coach, cancel_kind=Booking.CancelKind.COACH, cancelled_at__gte=now - timedelta(days=90)).count() + 1
        if recent >= site.coach_cancel_flag_count:
            transaction.on_commit(lambda: notify_owners(
                "coach_flagged", f"Coach flagged: {b.coach.public_name} cancelled {recent} times in 90 days",
                f"Review the coach: {url(f'/owner/coaches/{b.coach.pk}/')}"))
    elif b.status == S.REQUESTED or hours >= site.free_cancel_hours:
        b.cancel_kind = Booking.CancelKind.FAMILY_EARLY
        msg = _full_refund(b, by, "Family cancelled in time")
    else:
        b.cancel_kind = Booking.CancelKind.FAMILY_LATE
        msg = "This late cancellation is not refunded."  # the payment stays with the coach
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
           + (" You keep the payment for this session." if b.cancel_kind == Booking.CancelKind.FAMILY_LATE else
              " The refund came out of your Stripe balance, less the platform's share." if b.refunded_cents else ""),
           sms=f"Cancelled: {when(b.start)} with {b.player.first_name}.")
    return b, msg


# ---------------------------------------------------------------- complete and issues (F-18)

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
    b.issue_window_ends_at = now + timedelta(hours=site.issue_window_hours)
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
    """Families can report a problem from the session start until the report window closes (F-18)."""
    now = timezone.now()
    if b.status == S.CONFIRMED:
        return b.start <= now
    if b.status in (S.COMPLETED, S.NO_SHOW):
        return b.issue_window_ends_at is None or now <= b.issue_window_ends_at
    return False


@transaction.atomic
def report_issue(booking, by, description, satisfaction=False):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if not can_report_issue(b):
        raise BookingError("The window to report a problem with this session has closed. Please contact us instead.")
    if satisfaction and not b.is_first_with_coach:
        raise BookingError("The good-fit review is only for a first session with a new coach.")
    b.status = S.ISSUE
    b.issue_description = description.strip()[:2000]
    b.issue_reported_at = timezone.now()
    b.issue_is_satisfaction_claim = satisfaction
    b.save()
    activity(b.family.user, f"Reported a problem with session #{b.pk}", actor=by)
    notify_owners("issue_reported", f"Issue reported on booking #{b.pk}" + (" (first session not a good fit)" if satisfaction else ""),
                  f"{b.family.user.get_full_name()} reported: {b.issue_description}\n\nThe payment is on the coach's Stripe account: "
                  f"any refund you decide comes out of their balance, with the platform's share of the fee returned.\n"
                  f"Resolve: {url(f'/owner/bookings/{b.pk}/')}")
    notify(b.coach.user, "issue_reported", f"A family reported a problem: {when(b.start)}",
           "We're looking into it and will be in touch. If we decide on a refund it comes out of your Stripe balance, "
           "and we return our share of the platform fee.")
    return b


@transaction.atomic
def resolve_issue(booking, by, refund_cents=0, note=""):
    """Owner decision on a reported issue: refund none, part or all of it from the coach's Stripe balance."""
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    if b.status != S.ISSUE:
        raise BookingError("This booking has no open issue.")
    refund_cents = max(int(refund_cents or 0), 0)
    refunded = 0
    if refund_cents:
        if b.package_id:
            b.package_session_consumed = False
            b.coach_share_cents = 0
        else:
            refunded = _refund_direct(b, refund_cents, by=by, note=note or "Refund after reported issue")
    full = b.package_id and refund_cents or (b.charged_cents and b.refunded_cents >= b.charged_cents)
    b.status = S.REFUNDED if full else S.COMPLETED
    b.issue_window_ends_at = timezone.now()
    b.save()
    outcome = (" Outcome: the session was returned to your package." if b.package_id and refund_cents else
               f" Outcome: {dollars(refunded)} back to your card." if refunded else " The session stands as completed.")
    notify(b.family.user, "account", "Update on the problem you reported",
           f"We've reviewed your report about the session on {when(b.start)}.{outcome}" + (f"\nNote: {note}" if note else ""))
    notify(b.coach.user, "account", f"Problem resolved: {when(b.start)}",
           (f"We refunded {dollars(refunded)} to the family from your Stripe balance, less our share of the platform fee. "
            if refunded else "No refund was issued. ") + (f"\nNote: {note}" if note else ""))
    return b


@transaction.atomic
def owner_refund(booking, by, amount_cents, reason):
    b = Booking.objects.select_for_update().get(pk=booking.pk)
    amount_cents = int(amount_cents)
    if amount_cents <= 0:
        raise BookingError("Enter an amount to refund.")
    if amount_cents > b.refundable_cents:
        raise BookingError(f"You can refund at most {dollars(b.refundable_cents)} to the card for this booking.")
    _refund_direct(b, amount_cents, by=by, note=reason or "Owner refund")
    if b.refunded_cents >= b.charged_cents and b.status in (S.COMPLETED, S.NO_SHOW, S.ISSUE):
        b.status = S.REFUNDED
    b.save()
    notify(b.family.user, "account", "A refund is on its way",
           f"{dollars(amount_cents)} for your session on {when(b.start)}." + (f" Note: {reason}" if reason else ""))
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
    """The full pack price went to the player at purchase, so unused sessions are refunded from their Stripe balance."""
    p = PackagePurchase.objects.select_for_update().get(pk=pack.pk)
    left = p.sessions_left
    if not left:
        raise BookingError("This package has no unused sessions.")
    amount = _refund_direct(p, left * p.per_session_value_cents, by=by, note=note or f"Refund of {left} unused sessions")
    p.refunded_sessions += left
    p.status = PackagePurchase.Status.REFUNDED
    p.save()
    notify(p.family.user, "account", "Package refund on its way",
           f"We refunded {left} unused session{'s' if left > 1 else ''} ({dollars(amount)}) from your package with {p.coach.public_name}.")
    notify(p.coach.user, "account", "Unused pack sessions refunded",
           f"{left} unused session{'s' if left > 1 else ''} from {p.family.user.public_name}'s pack were refunded ({dollars(amount)}) "
           "from your Stripe balance, less our share of the platform fee.")
    return amount


def move_package(pack, new_coach, by):
    """Packs are paid to the player who sold them (direct charges), so they can't move to another coach."""
    raise BookingError("Packs are paid directly to the coach who sold them, so they can't move to another coach. "
                       "Refund the unused sessions instead.")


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
        b.save()
        cancelled += 1
        notify(b.family.user, "booking_cancelled", f"Cancelled: {when(b.start)}",
               f"{coach.public_name} is no longer available, so we cancelled your session on {when(b.start)}. {msg}\n"
               f"Find another coach: {url('/coaches/')}")
    for p in PackagePurchase.objects.filter(coach=coach, status=PackagePurchase.Status.ACTIVE):
        if p.sessions_left:
            refund_unused_sessions(p, by, note="Coach no longer available")
    activity(coach.user, f"Suspended: {reason}", actor=by)
    return cancelled
