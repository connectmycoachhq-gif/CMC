"""Mentorship booking lifecycle (F-29, Dec 6). Every state change and every money movement goes through here.

What families buy:
  * a free intro call (20 minutes, once per family per mentor)
  * a plan of 45-minute calls (4 for $199 or 8 for $349, from Settings), paid up front; each call is then
    booked against the plan at no charge
  * optional written film reviews of uploaded footage, priced by the mentor (owner toggle)

Live call:     (requested ->) confirmed -> completed
Film review:   pending_payment -> (requested ->) confirmed -> submitted -> in_review -> completed
Side exits:    payment_failed, declined, expired, cancelled (refund or call returned per policy), refunded (owner)

Money: every payment is a Stripe direct charge on the mentor's own connected account, with the platform fee
(40%, Settings) as the application fee. The mentor is paid the moment the charge succeeds, so there are no
payout holds; refunds come back out of the mentor's Stripe balance (F-18 proposal, see README).

Rules that keep money safe:
  * Prices come from Settings or the mentor's film-review package, computed here, never from the browser.
  * A booking or plan is only treated as paid once the payment provider confirms it.
  * Each booking form carries an idempotency key, and every money step locks the row and re-checks its state
    first, so a double click, a retried webhook or two job runs can't charge or refund twice.
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Min, Q, Sum
from django.utils import timezone

from accounts.models import LegalAcceptance
from bookings.models import PaymentTransaction
from bookings.payments import PaymentError, get_gateway
from compliance import nil
from compliance.models import AthleteRecord
from compliance.services import athlete_for
from core.audit import activity
from core.models import LegalDocument, SiteSettings
from core.notify import notify, notify_owners, url, when_in

from . import meetings, slots
from .models import (
    ActionItem, BookingEvent, MentorFeedback, MentorPackage, MentorPlan, MentorProfile, MentorReview, MentorshipBooking,
)
from .pricing import direct_split, dollars, refund_amounts

B = MentorshipBooking
S = MentorshipBooking.Status
PS = MentorshipBooking.PaymentStatus
PO = MentorshipBooking.PayoutStatus
K = MentorPackage.Kind
TX = PaymentTransaction.Kind
PAYMENT_WINDOW = timedelta(minutes=20)
# A booking in one of these statuses has used the family's free intro with this mentor
INTRO_USED = ["pending_payment", "requested", "confirmed", "completed"]


class MentorshipError(Exception):
    def __init__(self, message, alternatives=None):
        super().__init__(message)
        self.message = message
        self.alternatives = alternatives or []


# ---------------------------------------------------------------- helpers

def _event(b, kind, message, actor=None):
    BookingEvent.objects.create(booking=b, kind=kind, message=message[:300], actor=actor if getattr(actor, "is_authenticated", False) else None)


def _txn(kind, amount, *, mentor, family=None, b=None, plan=None, ref="", fee=0, processing=0, player=0, note="", by=None, last4=""):
    """One row in the shared ledger, tagged with the player whose Stripe account the money moved on (NIL)."""
    return PaymentTransaction.objects.create(
        kind=kind, mentorship_booking=b, mentor_plan=plan, mentor=mentor, family=family, athlete=athlete_for(mentor.user),
        amount_cents=amount, fee_cents=fee, processing_fee_cents=processing, player_cents=player, processor_ref=ref,
        card_last4=last4, note=note[:255], created_by=by if getattr(by, "is_authenticated", False) else None,
    )


def _btxn(b, kind, amount, **kw):
    return _txn(kind, amount, mentor=b.mentor, family=b.family, b=b, **kw)


def _locked(b):
    return B.objects.select_for_update().select_related("mentor__user", "family__user", "player", "package", "plan").get(pk=b.pk)


def _account(mentor):
    """The mentor's connected Stripe account, or an error if they can't take payments."""
    a = athlete_for(mentor.user)
    if not a.can_take_payments:
        raise MentorshipError("This mentor can't take payments right now. Please try again later.")
    return a


def _reserve_credit(athlete, fee_cents):
    """Processing credit the platform owes this player is repaid by lowering the next application fee."""
    with transaction.atomic():
        a = AthleteRecord.objects.select_for_update().get(pk=athlete.pk)
        used = min(a.processing_credit_cents, fee_cents)
        if used:
            AthleteRecord.objects.filter(pk=a.pk).update(processing_credit_cents=F("processing_credit_cents") - used)
    return used


def _restore_credit(athlete, used):
    if used:
        AthleteRecord.objects.filter(pk=athlete.pk).update(processing_credit_cents=F("processing_credit_cents") + used)


def _credit_note(used):
    return f" (includes {dollars(used)} processing repaid to the mentor)" if used else ""


def family_when(b):
    return when_in(b.start, b.family.user.timezone) if b.start else ""


def mentor_when(b):
    return when_in(b.start, b.mentor.timezone) if b.start else ""


def summary(b, for_role="family"):
    lines = [f"Booking: {b.reference}", f"What: {b.title}"]
    if for_role == "family":
        lines.append(f"Mentor: {b.mentor.display_name} ({b.mentor.college})")
    else:
        lines.append(f"Player: {b.player.first_name} (booked by {b.family.user.public_name})")
    if b.is_live:
        lines.append(f"When: {family_when(b) if for_role == 'family' else mentor_when(b)} ({b.duration_minutes} minutes, video call)")
        lines.append("Parent-visible: the video link goes only to the parent's account, and a parent can see and hear the call.")
    else:
        lines.append(f"Format: review delivered to your dashboard, {b.turnaround_days}-day turnaround once footage is submitted")
    if b.plan_id:
        lines.append(f"Paid with: {b.plan.title} ({b.plan.reference})")
    elif b.is_intro:
        lines.append("Price: free intro call")
    elif for_role == "family":
        lines.append(f"Paid: {dollars(b.price_cents)}")
    else:
        lines.append(f"Your earnings: {dollars(b.mentor_net_cents)} (paid straight to your Stripe account)")
    lines.append(f"Details{', video link' if b.is_live else ''} and messages: {url(b.get_absolute_url())}")
    return "\n".join(lines)


def _tell_family(b, event, subject, body, sms=None):
    notify(b.family.user, event, subject, body, sms=sms)


def _tell_mentor(b, event, subject, body, sms=None):
    notify(b.mentor.user, event, subject, body, sms=sms)


def free_cancel_hours(b):
    return b.mentor.free_cancel_hours


# ---------------------------------------------------------------- catalog (platform-set, F-29)

INTRO_TEXT = ("A short video call to meet the mentor and see if they're a good fit. Free, once per family per mentor. "
              "A parent is present and can see the call.")
PLAN_TEXT = ("{n} video calls of {m} minutes with a college player: recruiting, college life, training habits and "
             "reviewing your film together. Book each call when it suits you; calls are valid for {d} days. "
             "A parent is present and can see every call.")
PLAN_DELIVERABLES = "Recruiting and college-life guidance\nFilm reviewed together on the call\nWritten notes after each call"


def sync_catalog(mentor, site=None):
    """Keep every mentor's intro and plan packages in step with Settings. Safe to run any time."""
    site = site or SiteSettings.get()
    pk_intro = mentor.packages.filter(kind=K.INTRO).first()
    if site.mentor_intro_enabled:
        fields = dict(title=f"Free {site.mentor_intro_minutes}-minute intro call", description=INTRO_TEXT, format="live",
                      duration_minutes=site.mentor_intro_minutes, price_cents=0, is_active=True, order=0, turnaround_days=None)
        if pk_intro:
            MentorPackage.objects.filter(pk=pk_intro.pk).update(**fields)
        else:
            MentorPackage.objects.create(mentor=mentor, kind=K.INTRO, **fields)
    elif pk_intro:
        MentorPackage.objects.filter(pk=pk_intro.pk).update(is_active=False)

    sizes = [(site.mentor_plan_small_calls, site.mentor_plan_small_price_cents),
             (site.mentor_plan_large_calls, site.mentor_plan_large_price_cents)]
    keep = []
    for order, (n, price) in enumerate(sizes, start=1):
        if n < 2 or not price:
            continue
        fields = dict(title=f"{n}-call plan", description=PLAN_TEXT.format(n=n, m=site.mentor_call_minutes, d=site.mentor_plan_expiry_days),
                      deliverables=PLAN_DELIVERABLES, format="live", duration_minutes=site.mentor_call_minutes, turnaround_days=None,
                      price_cents=price, is_active=True, order=order)
        p = mentor.packages.filter(kind=K.PLAN, calls=n).first()
        if p:
            MentorPackage.objects.filter(pk=p.pk).update(**fields)
            keep.append(p.pk)
        else:
            keep.append(MentorPackage.objects.create(mentor=mentor, kind=K.PLAN, calls=n, **fields).pk)
    mentor.packages.filter(kind=K.PLAN).exclude(pk__in=keep).update(is_active=False)
    # Retired: the 30/60-minute sessions mentors priced themselves, and live specialized sessions
    mentor.packages.filter(Q(kind__in=[K.LIVE_30, K.LIVE_60]) | Q(kind=K.SPECIALIZED, format="live")).update(is_active=False)
    refresh_stats(mentor)


def sync_all_catalogs():
    site = SiteSettings.get()
    for m in MentorProfile.objects.all():
        sync_catalog(m, site)


def film_reviews_on():
    return SiteSettings.get().mentor_film_reviews_enabled


def intro_used(family, mentor, exclude_id=None):
    qs = B.objects.filter(family=family, mentor=mentor, package__kind=K.INTRO, status__in=INTRO_USED)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return qs.exists()


def bookable(package):
    """Can a family start a booking for this package (plans are bought, then their calls are booked)?"""
    if not package.is_active or package.kind in (K.LIVE_30, K.LIVE_60):
        return False
    if package.kind == K.SPECIALIZED:
        return package.format == "async" and film_reviews_on()
    if package.kind == K.INTRO:
        return SiteSettings.get().mentor_intro_enabled
    return True


# ---------------------------------------------------------------- plans

def buy_plan(*, family, player, package, card, actor, idempotency_key=None):
    """Charge the full plan price on the mentor's Stripe account (direct charge, 40% application fee)."""
    if idempotency_key:
        existing = MentorPlan.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if existing.family_id != family.pk:
                raise MentorshipError("This form has expired. Please start again.")
            return existing
    if not card:
        raise MentorshipError("Please add a card to pay for this plan.")
    package = MentorPackage.objects.select_related("mentor__user").get(pk=package.pk)
    mentor = package.mentor
    if package.kind != K.PLAN or not package.is_active or not mentor.is_public:
        raise MentorshipError("This plan is no longer available.")
    if mentor.user_id == family.user_id:
        raise MentorshipError("You can't buy a plan from yourself.")
    if player.family_id != family.pk:
        raise MentorshipError("Please choose one of your players.")
    site = SiteSettings.get()
    athlete = _account(mentor)
    d = direct_split(package.price_cents, site)
    used = _reserve_credit(athlete, d["application_fee_cents"])
    app_fee = d["application_fee_cents"] - used
    try:
        ref = get_gateway().charge(package.price_cents, card, f"ConnectMyCoach {package.title} with {mentor.display_name}",
                                   account=athlete.stripe_account_id, application_fee_cents=app_fee)
    except PaymentError as e:
        _restore_credit(athlete, used)
        raise MentorshipError(str(e))
    # The provider confirmed the charge: only now is the plan recorded as paid.
    try:
        with transaction.atomic():
            plan = _record_plan(idempotency_key, family, player, mentor, package, site, d, app_fee, ref, card, athlete, used, actor)
    except IntegrityError:  # the same form was submitted twice at the same moment: give the second charge back
        get_gateway().refund(ref, package.price_cents, account=athlete.stripe_account_id, application_fee_refund_cents=app_fee)
        _restore_credit(athlete, used)
        return MentorPlan.objects.get(idempotency_key=idempotency_key)
    return plan


def _record_plan(idempotency_key, family, player, mentor, package, site, d, app_fee, ref, card, athlete, used, actor):
    plan = MentorPlan.objects.create(
        idempotency_key=idempotency_key, family=family, player=player, mentor=mentor, package=package, title=package.title, calls_total=package.calls,
        call_minutes=package.duration_minutes, price_cents=package.price_cents, commission_pct=d["commission_pct"],
        platform_fee_cents=d["platform_fee_cents"], processing_fee_cents=d["processing_fee_cents"],
        processing_from_platform=d["processing_from_platform"], application_fee_cents=app_fee, payment_ref=ref,
        card_last4=card.get("last4", ""), paid_at=timezone.now(), expires_at=timezone.now() + timedelta(days=site.mentor_plan_expiry_days),
    )
    player_gets = plan.price_cents - app_fee - plan.processing_fee_cents
    _txn(TX.CHARGE, plan.price_cents, mentor=mentor, family=family, plan=plan, ref=ref, fee=app_fee,
         processing=plan.processing_fee_cents, player=player_gets, last4=plan.card_last4, by=actor,
         note=f"{plan.title} ({plan.reference}): platform fee {dollars(plan.platform_fee_cents)}, "
              f"processing {dollars(plan.processing_fee_cents)}" + _credit_note(used))
    nil.after_charge(athlete, family, plan.price_cents, f"Mentorship {plan.title} {plan.reference}", single_package=True)
    activity(family.user, f"Bought {plan.title} with {mentor.display_name} ({plan.reference})", actor=actor)

    def tell():
        notify(family.user, "m_payment", f"Payment received: {dollars(plan.price_cents)} ({plan.reference})",
               f"Thanks, your payment went through.\n\nAmount: {dollars(plan.price_cents)} (all in)\n"
               f"  Player's share: {dollars(plan.receipt_lines[0][1])}\n  Platform fee: {dollars(plan.platform_fee_cents)}\n"
               f"  Stripe processing: {dollars(plan.processing_fee_cents)}\n"
               f"For: {plan.title} with {mentor.display_name} ({plan.calls_total} calls of {plan.call_minutes} minutes)\n"
               f"Use by: {plan.expires_at:%B %-d, %Y}\n\nBook your first call: {url('/mentorship/plans/')}\n\n"
               "ConnectMyCoach never stores your card number.")
        notify(mentor.user, "m_booked", f"New plan: {plan.title} for {player.first_name}",
               f"{family.user.public_name} bought your {plan.title} for {player.first_name}. "
               f"{dollars(player_gets)} was paid straight to your Stripe account. They'll book each call from your calendar.")
    transaction.on_commit(tell)
    return plan


def plan_refund_amount(plan):
    """Unused calls at the plan's per-call price; the whole price if no call was ever used."""
    left = plan.calls_left
    if not left:
        return 0
    if left == plan.calls_total:
        return plan.price_cents - plan.refunded_cents
    return min(left * plan.per_call_cents, plan.price_cents - plan.refunded_cents)


def refund_plan(plan, by, note=""):
    """F-19: unused calls are refunded from the mentor's Stripe balance, less the platform's share of its fee."""
    with transaction.atomic():
        plan = MentorPlan.objects.select_for_update().select_related("mentor__user", "family__user").get(pk=plan.pk)
        left = plan.calls_left
        if plan.status != MentorPlan.Status.ACTIVE or not left:
            raise MentorshipError("This plan has no unused calls to refund.")
        # Booked but not yet held calls go back to the plan first, so they're cancelled before refunding
        upcoming = plan.bookings.filter(status__in=B.ACTIVE, plan_call_used=True)
        if upcoming.exists():
            raise MentorshipError("Cancel the plan's upcoming calls first, then refund the unused calls.")
        amount = plan_refund_amount(plan)
        refunded = _refund_direct(plan, amount, by, note or f"Refund of {left} unused call{'s' if left > 1 else ''} ({plan.reference})")
        plan.refunded_calls += left
        plan.status = MentorPlan.Status.REFUNDED
        plan.save()

        def tell():
            notify(plan.family.user, "m_refund", f"Refund: {dollars(refunded)} ({plan.reference})",
                   f"We refunded {left} unused call{'s' if left > 1 else ''} from your {plan.title} with {plan.mentor.display_name} "
                   f"({dollars(refunded)}). It takes 5 to 10 business days to appear." + (f"\n\nNote: {note}" if note else ""))
            notify(plan.mentor.user, "m_refund", f"Unused plan calls refunded ({plan.reference})",
                   f"{left} unused call{'s' if left > 1 else ''} from {plan.family.user.public_name}'s {plan.title} were refunded "
                   f"({dollars(refunded)}) from your Stripe balance, less our share of the platform fee.")
        transaction.on_commit(tell)
    return refunded


def close_expired_plans():
    """Plans past their use-by date stop taking bookings. Unused calls stay refundable by an owner."""
    n = 0
    for plan in MentorPlan.objects.filter(status=MentorPlan.Status.ACTIVE, expires_at__lte=timezone.now()):
        if not plan.bookings.filter(status__in=B.ACTIVE).exists():
            plan.status = MentorPlan.Status.CLOSED
            plan.save(update_fields=["status"])
            n += 1
    return n


# ---------------------------------------------------------------- refunds (the only place money goes back)

def _fee_refunded(obj):
    flt = {"mentor_plan": obj} if isinstance(obj, MentorPlan) else {"mentorship_booking": obj}
    return PaymentTransaction.objects.filter(kind=TX.REFUND, **flt).aggregate(s=Sum("fee_cents"))["s"] or 0


def _refund_direct(obj, amount, by, note):
    """Refund `amount` of a booking's or plan's direct charge from the mentor's Stripe balance.

    The platform returns its proportional share of the application fee. Must run inside a transaction on a
    locked row.
    """
    is_plan = isinstance(obj, MentorPlan)
    left = obj.price_cents - obj.refunded_cents
    amount = min(int(amount), left)
    if amount <= 0 or not obj.payment_ref:
        return 0
    athlete = AthleteRecord.objects.select_for_update().get(pk=athlete_for(obj.mentor.user).pk)
    fee_back, credit, mentor_cost = refund_amounts(obj, amount, _fee_refunded(obj))
    try:
        ref = get_gateway().refund(obj.payment_ref, amount, account=athlete.stripe_account_id, application_fee_refund_cents=fee_back)
    except PaymentError as e:
        raise MentorshipError(f"The refund failed at the payment provider: {e}")
    target = {"plan": obj} if is_plan else {"b": obj}
    _txn(TX.REFUND, amount, mentor=obj.mentor, family=obj.family, ref=ref, fee=fee_back, player=-mentor_cost, by=by,
         note=f"{note}: platform fee returned {dollars(fee_back)}", **target)
    if credit:
        AthleteRecord.objects.filter(pk=athlete.pk).update(processing_credit_cents=F("processing_credit_cents") + credit)
        _txn(TX.PROCESSING_CREDIT, credit, mentor=obj.mentor, family=obj.family, by=by,
             note="Stripe keeps its fee on refunds: repaid to the mentor out of later platform fees", **target)
    obj.refunded_cents += amount
    if not is_plan:
        obj.commission_refunded_cents += fee_back
        obj.mentor_refunded_cents += amount - fee_back
        obj.payment_status = PS.REFUNDED if obj.refunded_cents == obj.price_cents else PS.PARTIALLY_REFUNDED
        _event(obj, "refund", f"Refunded {dollars(amount)}: {note}", by)
    return amount


def _refund(b, amount, by, note):
    if amount <= 0:
        return 0
    if b.payment_status not in B.PAID_STATES:
        raise MentorshipError("Only paid bookings can be refunded.")
    if amount > b.price_cents - b.refunded_cents:
        raise MentorshipError(f"You can refund at most {dollars(b.price_cents - b.refunded_cents)}.")
    return _refund_direct(b, amount, by, f"{note} ({b.reference})")


# ---------------------------------------------------------------- booking and payment

def create_booking(*, family, player, package, card=None, actor, start=None, goals="", questions="", idempotency_key=None,
                   plan=None, parent_present=False):
    """Book an intro call, a call from a plan, or a paid film review. Returns the booking (an existing one for a repeated key)."""
    if idempotency_key:
        existing = B.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if existing.family_id != family.pk:
                raise MentorshipError("This booking form has expired. Please start again.")
            if existing.status == S.PAYMENT_FAILED:
                raise MentorshipError("That payment didn't go through. Please check your card and try again.")
            return existing
    site = SiteSettings.get()

    with transaction.atomic():
        mentor = MentorProfile.objects.select_for_update().select_related("user").get(pk=package.mentor_id)
        package = MentorPackage.objects.get(pk=package.pk)
        if plan is not None:
            plan = MentorPlan.objects.select_for_update().get(pk=plan.pk)
            package = plan.package
        if not mentor.is_public:
            raise MentorshipError("This mentor isn't taking bookings right now.")
        if mentor.user_id == family.user_id:
            raise MentorshipError("You can't book yourself.")
        if player.family_id != family.pk:
            raise MentorshipError("Please choose one of your players.")
        if package.kind == K.PLAN:
            if plan is None or plan.family_id != family.pk or plan.mentor_id != mentor.pk:
                raise MentorshipError("Please buy a plan first, then book its calls.")
            if not plan.is_usable:
                raise MentorshipError("This plan has no calls left to book." if plan.calls_left == 0 else "This plan can't be used any more.")
        elif not bookable(package):
            raise MentorshipError("This option is no longer available.")
        if package.kind == K.INTRO and intro_used(family, mentor):
            raise MentorshipError(f"You've already had your free intro call with {mentor.first_name}. Choose a plan to keep going.")

        free = package.kind in (K.INTRO, K.PLAN)
        length = plan.call_minutes if plan else package.duration_minutes
        if package.is_live:
            if not parent_present:
                raise MentorshipError("Please confirm a parent will be present and able to see the call.")
            if not start:
                raise MentorshipError("Please choose a time.")
            if not slots.is_available(mentor, start, length):
                raise MentorshipError("Sorry, that time was just taken or is no longer available.",
                                      alternatives=slots.next_open(mentor, length, n=3))
        if not free and not card:
            raise MentorshipError("Please add a card to pay for this booking.")
        if not free:
            _account(mentor)
        d = direct_split(0 if free else package.price_cents, site)
        title = package.title if not plan else f"{plan.title}: call {plan.calls_used + 1} of {plan.calls_total}"
        try:
            b = B.objects.create(
                idempotency_key=idempotency_key, family=family, player=player, booked_by=actor, mentor=mentor, package=package,
                plan=plan, plan_call_used=plan is not None, parent_present_ack=bool(parent_present and package.is_live),
                title=title, category=package.category, format=package.format,
                duration_minutes=length if package.is_live else None,
                turnaround_days=None if package.is_live else package.turnaround_days,
                start=start if package.is_live else None, end=start + timedelta(minutes=length) if package.is_live else None,
                customer_timezone=family.user.timezone, goals=goals.strip(), questions=questions.strip(),
                status=S.PENDING_PAYMENT, payment_expires_at=timezone.now() + PAYMENT_WINDOW,
                price_cents=d["price_cents"], commission_pct=d["commission_pct"], commission_cents=d["commission_cents"],
                mentor_earnings_cents=d["mentor_earnings_cents"], processing_fee_cents=d["processing_fee_cents"],
                platform_fee_cents=d["platform_fee_cents"], application_fee_cents=d["application_fee_cents"],
                processing_from_platform=d["processing_from_platform"],
                payment_status=PS.NOT_REQUIRED if free else PS.UNPAID, payout_status=PO.NONE if free else PO.NOT_DUE,
            )
        except IntegrityError:  # the same form was submitted twice at the same moment
            raise MentorshipError("This booking is already being processed. Check your dashboard in a moment.")
        _event(b, "created", "Booked with " + (f"plan {plan.reference}" if plan else "the free intro" if free else dollars(b.price_cents)), actor)
        if free:
            _start_free(b, mentor, site)
            return b

    athlete = _account(mentor)
    hold = mentor.booking_mode == MentorProfile.BookingMode.REQUEST
    description = f"ConnectMyCoach mentorship {b.reference}"
    gateway = get_gateway()
    used = 0 if hold else _reserve_credit(athlete, b.application_fee_cents)
    try:
        if hold:
            ref = gateway.authorize(b.price_cents, card, description, account=athlete.stripe_account_id,
                                    application_fee_cents=b.application_fee_cents)
        else:
            ref = gateway.charge(b.price_cents, card, description, account=athlete.stripe_account_id,
                                 application_fee_cents=b.application_fee_cents - used)
    except PaymentError as e:
        _restore_credit(athlete, used)
        payment_failed(b, str(e), actor)
        raise MentorshipError(str(e))
    return confirm_payment(b, ref, last4=card.get("last4", ""), brand=card.get("brand", ""), authorized=hold, credit_used=used)


def _start_free(b, mentor, site):
    """Intro calls and plan calls: no payment step. Request-to-book mentors still accept or decline."""
    if mentor.booking_mode == MentorProfile.BookingMode.REQUEST:
        b.status = S.REQUESTED
        expiry = timezone.now() + timedelta(hours=site.mentor_request_expiry_hours)
        if b.start:
            expiry = min(expiry, b.start - timedelta(hours=1))
        b.request_expires_at = expiry
        b.save()
        transaction.on_commit(lambda: _notify_requested(b))
    else:
        _confirm(b)


def payment_failed(b, reason, actor=None):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.PENDING_PAYMENT:
            return b
        b.status, b.payment_status = S.PAYMENT_FAILED, PS.FAILED
        b.save(update_fields=["status", "payment_status", "updated_at"])
        _event(b, "payment_failed", f"Payment failed: {reason}", actor)
    return b


def confirm_payment(b, ref, last4="", brand="", authorized=False, credit_used=0):
    """Record a payment the provider has confirmed. Safe to call more than once (webhook retries)."""
    with transaction.atomic():
        b = _locked(b)
        account = athlete_for(b.mentor.user).stripe_account_id
        if b.payment_status in (PS.PAID, PS.AUTHORIZED, PS.PARTIALLY_REFUNDED, PS.REFUNDED):
            return b
        if b.status != S.PENDING_PAYMENT:
            # The hold ran out before the provider confirmed. Give the money straight back.
            gateway = get_gateway()
            if authorized:
                gateway.void(ref, account=account)
            else:
                gateway.refund(ref, b.price_cents, account=account, application_fee_refund_cents=b.application_fee_cents - credit_used)
            _restore_credit(athlete_for(b.mentor.user), credit_used)
            _event(b, "late_payment_returned", "Payment arrived after the booking expired and was returned in full")
            return b
        b.payment_ref, b.card_last4, b.card_brand = ref, last4, brand
        if authorized:
            site = SiteSettings.get()
            b.payment_status, b.status = PS.AUTHORIZED, S.REQUESTED
            expiry = timezone.now() + timedelta(hours=site.mentor_request_expiry_hours)
            if b.start:
                expiry = min(expiry, b.start - timedelta(hours=1))
            b.request_expires_at = expiry
            b.save()
            _btxn(b, TX.AUTHORIZATION, b.price_cents, ref=ref, last4=last4, note=f"Card hold for {b.reference}")
            _event(b, "authorized", f"Card ending {last4} held for {dollars(b.price_cents)} until the mentor answers")
            transaction.on_commit(lambda: _notify_requested(b))
            return b
        _mark_paid(b, ref, last4, credit_used)
        _confirm(b)
    return b


def _mark_paid(b, ref, last4, credit_used=0):
    """The direct charge succeeded: the mentor's share is already in their Stripe account."""
    b.payment_status, b.paid_at, b.payment_ref = PS.PAID, timezone.now(), ref
    b.application_fee_cents -= credit_used
    b.payout_status, b.paid_out_cents, b.paid_out_at = PO.PAID, b.price_cents - b.application_fee_cents - b.processing_fee_cents, timezone.now()
    _btxn(b, TX.CHARGE, b.price_cents, ref=ref, fee=b.application_fee_cents, processing=b.processing_fee_cents,
          player=b.paid_out_cents, last4=last4,
          note=f"{b.title} ({b.reference}): platform fee {dollars(b.platform_fee_cents)}, processing {dollars(b.processing_fee_cents)}"
               + _credit_note(credit_used))
    _event(b, "paid", f"Payment of {dollars(b.price_cents)} confirmed (card ending {last4 or b.card_last4})")
    nil.after_charge(athlete_for(b.mentor.user), b.family, b.price_cents, f"Mentorship {b.title} {b.reference}")


def _confirm(b):
    b.status, b.confirmed_at = S.CONFIRMED, timezone.now()
    if b.is_live:
        meetings.attach(b)
    b.save()
    _event(b, "confirmed", "Booking confirmed")
    transaction.on_commit(lambda: _notify_confirmed(b))


def _notify_confirmed(b):
    if b.is_paid:
        lines = "\n".join(f"  {label}: {dollars(v)}" for label, v in b.receipt_lines)
        _tell_family(b, "m_payment", f"Payment received: {dollars(b.price_cents)} ({b.reference})",
                     f"Thanks, your payment went through.\n\nAmount: {dollars(b.price_cents)} (all in)\n{lines}\n"
                     f"Card: {b.card_brand} ending {b.card_last4}\nFor: {b.title} with {b.mentor.display_name}\nReference: {b.reference}\n\n"
                     "ConnectMyCoach never stores your card number.")
    if b.is_live:
        _tell_family(b, "m_booked", f"Confirmed: {b.title} with {b.mentor.display_name}",
                     f"You're booked.\n\n{summary(b)}\n\nThe video link is on the booking page, in the parent's account.\n\n{cancel_policy_text(b)}")
        _tell_mentor(b, "m_booked", f"New call: {b.title} with {b.player.first_name}",
                     f"You have a new mentorship call. A parent will be present and able to see the call.\n\n{summary(b, 'mentor')}",
                     sms=f"New mentorship call {mentor_when(b)} with {b.player.first_name}.")
    else:
        _tell_family(b, "m_booked", f"Confirmed: {b.title} with {b.mentor.display_name}",
                     f"You're booked. Next step: upload your footage or share a private link, then press Submit for review.\n\n{summary(b)}")
        _tell_mentor(b, "m_booked", f"New film review: {b.title}",
                     f"{b.family.user.public_name} booked {b.title} for {b.player.first_name}. We'll tell you when the footage arrives.\n\n{summary(b, 'mentor')}")


def _notify_requested(b):
    held = (f"Your card is held for {dollars(b.price_cents)} but not charged. " if b.payment_status == PS.AUTHORIZED else "")
    _tell_family(b, "m_requested", f"Request sent to {b.mentor.display_name}",
                 f"{held}{b.mentor.first_name} has until {when_in(b.request_expires_at, b.family.user.timezone)} to accept."
                 + (" If they don't, the hold is released." if held else " If they don't, the request is released" +
                    (" and the call goes back to your plan." if b.plan_id else ".")) + f"\n\n{summary(b)}")
    _tell_mentor(b, "m_requested", f"New request: {b.title}",
                 f"Please accept or decline by {when_in(b.request_expires_at, b.mentor.timezone)}.\n\n{summary(b, 'mentor')}",
                 sms=f"New mentorship request from {b.family.user.public_name}. Answer by {when_in(b.request_expires_at, b.mentor.timezone)}.")


def accept_request(b, by):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED:
            raise MentorshipError("This request has already been answered.")
        if b.request_expires_at and b.request_expires_at < timezone.now():
            raise MentorshipError("This request has expired.")
        if b.is_live and b.start <= timezone.now():
            raise MentorshipError("This session time has passed.")
        if b.payment_status == PS.AUTHORIZED:
            athlete = athlete_for(b.mentor.user)
            used = _reserve_credit(athlete, b.application_fee_cents)
            try:
                ref = get_gateway().capture(b.payment_ref, b.price_cents, account=athlete.stripe_account_id,
                                            application_fee_cents=b.application_fee_cents - used)
            except PaymentError as e:
                _restore_credit(athlete, used)
                raise MentorshipError(f"The card couldn't be charged: {e}")
            _mark_paid(b, ref, b.card_last4, used)
        _event(b, "accepted", "Mentor accepted the request", by)
        _confirm(b)
    return b


def _release(b, status, by, message, event, subject):
    if b.payment_status == PS.AUTHORIZED:
        get_gateway().void(b.payment_ref, account=athlete_for(b.mentor.user).stripe_account_id)
        _btxn(b, TX.VOID, b.price_cents, ref=b.payment_ref, note=message, by=by)
        b.payment_status = PS.VOIDED
        tail = " The hold on your card has been released."
    else:
        tail = " The call has gone back to your plan." if b.plan_id else ""
    b.plan_call_used = False
    b.status, b.payout_status = status, PO.NONE
    b.save()
    _event(b, status, message, by)
    transaction.on_commit(lambda: _tell_family(b, event, subject, f"{message}{tail}\n\n{summary(b)}"))


def decline_request(b, by, reason=""):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED:
            raise MentorshipError("This request has already been answered.")
        msg = f"{b.mentor.display_name} can't take this booking." + (f" They said: {reason}" if reason else "")
        _release(b, S.DECLINED, by, msg, "m_request_answered", f"Request declined: {b.title}")
    return b


def expire_request(b):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED:
            return b
        _release(b, S.EXPIRED, None, f"{b.mentor.display_name} didn't answer in time.", "m_request_expired", f"Request expired: {b.title}")
        transaction.on_commit(lambda: _tell_mentor(b, "m_request_expired", f"Request expired: {b.title}",
                                                   "A request expired before you answered, so it was released."))
    return b


def expire_unpaid(b):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.PENDING_PAYMENT:
            return b
        b.status, b.payment_status = S.PAYMENT_FAILED, PS.FAILED
        b.save(update_fields=["status", "payment_status", "updated_at"])
        _event(b, "payment_timeout", "Payment was not completed in time; the slot was released")
    return b


# ---------------------------------------------------------------- cancellation

def cancel_policy_text(b):
    hours = free_cancel_hours(b)
    if b.is_intro:
        return "Cancellation: the intro call is free, so there's nothing to refund. You can rebook it any time."
    if not b.is_live:
        return "Cancellation: full refund until your mentor starts the review."
    if b.plan_id:
        return (f"Cancellation: the call goes back to your plan if you cancel at least {hours} hours before. "
                "If your mentor cancels, the call always goes back to your plan.")
    extra = " and a 50% refund up to 24 hours before" if b.mentor.cancellation_policy == MentorProfile.CancellationPolicy.FIRM else ""
    return f"Cancellation: full refund up to {hours} hours before the session{extra}. If your mentor cancels, you always get a full refund."


def cancellation_terms(b, user):
    """What happens if this person cancels now: {'allowed', 'refund_cents', 'returns_call', 'message'}."""
    out = {"allowed": True, "refund_cents": 0, "returns_call": False}
    now = timezone.now()
    if b.status not in B.ACTIVE:
        return {**out, "allowed": False, "message": "This booking can't be cancelled."}
    is_mentor = b.mentor.user_id == user.pk
    if b.is_intro:
        return {**out, "message": "This free intro call will be cancelled. Nothing was charged."}
    if b.plan_id:
        if b.status == S.REQUESTED or is_mentor or family_can_cancel_after_mentor_move(b) or b.start - now >= timedelta(hours=free_cancel_hours(b)):
            return {**out, "returns_call": True, "message": "The call goes back to your plan." if not is_mentor else
                    "The call goes back to the family's plan. Please only cancel if you really have to."}
        if b.start <= now:
            return {**out, "allowed": False, "message": "This call has already started."}
        return {**out, "message": f"It's less than {free_cancel_hours(b)} hours before the call, so it counts as used under your mentor's policy."}
    if b.status == S.REQUESTED:
        return {**out, "message": "Your card hasn't been charged. The hold will be released."}
    full = b.price_cents - b.refunded_cents
    if is_mentor:
        return {**out, "refund_cents": full, "message": "The family gets a full refund from your Stripe balance. Please only cancel if you really have to."}
    if not b.is_live:
        if b.status == S.IN_REVIEW:
            return {**out, "allowed": False,
                    "message": "Your mentor has started the review, so it can't be cancelled. If something is wrong, report a problem."}
        return {**out, "refund_cents": full, "message": "You'll get a full refund."}
    if b.start <= now:
        return {**out, "allowed": False, "message": "This session has already started."}
    hours_left = (b.start - now).total_seconds() / 3600
    if family_can_cancel_after_mentor_move(b):
        return {**out, "refund_cents": full, "message": "Your mentor moved this session, so you can cancel for a full refund."}
    if hours_left >= free_cancel_hours(b):
        return {**out, "refund_cents": full, "message": "You'll get a full refund."}
    if b.mentor.cancellation_policy == MentorProfile.CancellationPolicy.FIRM and hours_left >= 24:
        return {**out, "refund_cents": b.price_cents // 2,
                "message": f"Your mentor's policy refunds 50% this close to the session ({dollars(b.price_cents // 2)})."}
    return {**out, "message": f"It's less than {free_cancel_hours(b)} hours before the session, so your mentor's policy gives no refund."}


def cancel_booking(b, by, reason="", refund_cents=None, return_call=None):
    """Cancel as the family, the mentor or an owner (owners choose the refund, or whether a plan call goes back)."""
    with transaction.atomic():
        b = _locked(b)
        if b.status not in B.ACTIVE:
            raise MentorshipError("This booking can't be cancelled.")
        is_owner = by.is_owner
        is_mentor = b.mentor.user_id == by.pk
        if not is_owner and not is_mentor and b.family.user_id != by.pk:
            raise MentorshipError("You can't cancel this booking.")
        terms = cancellation_terms(b, by)
        if not is_owner and not terms["allowed"]:
            raise MentorshipError(terms["message"])
        kind = B.CancelKind.OWNER if is_owner else B.CancelKind.MENTOR if is_mentor else B.CancelKind.FAMILY
        refunded = 0
        if b.payment_status == PS.AUTHORIZED:
            get_gateway().void(b.payment_ref, account=athlete_for(b.mentor.user).stripe_account_id)
            _btxn(b, TX.VOID, b.price_cents, ref=b.payment_ref, by=by, note=f"Hold released on cancellation ({b.reference})")
            b.payment_status = PS.VOIDED
            money_line = "The card hold has been released."
        elif b.plan_id:
            back = (True if return_call is None else return_call) if is_owner else terms["returns_call"]
            b.plan_call_used = not back
            money_line = "The call has gone back to your plan." if back else "The call counts as used under the cancellation policy."
        elif b.is_paid:
            amount = (b.price_cents - b.refunded_cents if refund_cents is None else refund_cents) if is_owner else terms["refund_cents"]
            refunded = _refund(b, amount, by, f"Cancelled by {kind.label.split(' by ')[-1]}")
            money_line = (f"{dollars(refunded)} is on its way back to the card (5 to 10 business days)." if refunded
                          else "No refund applies under the cancellation policy.")
        else:
            money_line = "Nothing was charged."
        b.status, b.cancelled_at, b.cancelled_by, b.cancel_kind, b.cancel_reason = S.CANCELLED, timezone.now(), by, kind, reason.strip()
        if not b.is_paid and b.payout_status != PO.PAID:
            b.payout_status = PO.NONE
        if b.is_live:
            meetings.cancel(b)
        b.save()
        _event(b, "cancelled", f"{kind.label}" + (f": {reason}" if reason else ""), by)

        def tell():
            _tell_family(b, "m_cancelled", f"Cancelled: {b.title} with {b.mentor.display_name}",
                         f"{kind.label}.{' Reason: ' + reason if reason else ''}\n\n{money_line}\n\n{summary(b)}")
            _tell_mentor(b, "m_cancelled", f"Cancelled: {b.title} with {b.player.first_name}",
                         f"{kind.label}.{' Reason: ' + reason if reason else ''}\n\n{summary(b, 'mentor')}",
                         sms=f"Mentorship booking {b.reference} was cancelled.")
        transaction.on_commit(tell)
    return b, refunded


# ---------------------------------------------------------------- rescheduling

def reschedule(b, by, new_start):
    with transaction.atomic():
        b = _locked(b)
        mentor = MentorProfile.objects.select_for_update().get(pk=b.mentor_id)
        is_mentor = mentor.user_id == by.pk
        if not b.is_live or b.status not in (S.CONFIRMED, S.REQUESTED):
            raise MentorshipError("Only upcoming live sessions can be moved.")
        if b.start <= timezone.now():
            raise MentorshipError("This session has already started.")
        if not is_mentor and not by.is_owner:
            if b.family.user_id != by.pk:
                raise MentorshipError("You can't move this booking.")
            if b.start - timezone.now() < timedelta(hours=free_cancel_hours(b)):
                raise MentorshipError(f"Sessions can only be moved more than {free_cancel_hours(b)} hours ahead. Message your mentor instead.")
        if new_start == b.start:
            raise MentorshipError("That's the current time. Please pick a different one.")
        if not slots.is_available(mentor, new_start, b.duration_minutes, exclude_id=b.pk, ignore_notice=is_mentor or by.is_owner):
            raise MentorshipError("That time isn't available.", alternatives=slots.next_open(mentor, b.duration_minutes, n=3))
        old = b.start
        b.start, b.end, b.reminder_sent = new_start, new_start + timedelta(minutes=b.duration_minutes), False
        if b.status == S.CONFIRMED:
            meetings.move(b)
        b.save()
        _event(b, "rescheduled", f"Moved from {when_in(old, mentor.timezone)} to {when_in(new_start, mentor.timezone)}", by)
        who = mentor.display_name if is_mentor else b.family.user.public_name if not by.is_owner else "ConnectMyCoach"

        def tell():
            _tell_family(b, "m_rescheduled", f"New time: {b.title} with {b.mentor.display_name}",
                         f"{who} moved your session from {when_in(old, b.family.user.timezone)} to {family_when(b)}.\n\n"
                         f"If the new time doesn't work, you can cancel from the booking page for a full refund within the next 24 hours.\n\n{summary(b)}",
                         sms=f"Your mentorship session moved to {family_when(b)}.")
            _tell_mentor(b, "m_rescheduled", f"New time: {b.title} with {b.player.first_name}",
                         f"{who} moved the session from {when_in(old, mentor.timezone)} to {mentor_when(b)}.\n\n{summary(b, 'mentor')}",
                         sms=f"Mentorship session {b.reference} moved to {mentor_when(b)}.")
        transaction.on_commit(tell)
    return b


def family_can_cancel_after_mentor_move(b):
    last = b.events.filter(kind="rescheduled").last()
    return bool(last and last.actor_id == b.mentor.user_id and timezone.now() - last.created_at < timedelta(hours=24))


# ---------------------------------------------------------------- footage, review and feedback

def submit_for_review(b, by):
    with transaction.atomic():
        b = _locked(b)
        if b.family.user_id != by.pk:
            raise MentorshipError("You can't submit footage for this booking.")
        if b.is_live or b.status != S.CONFIRMED:
            raise MentorshipError("This booking isn't waiting for footage.")
        if not b.submissions.exists():
            raise MentorshipError("Please upload a video or add a private link first.")
        now = timezone.now()
        b.status, b.submitted_at, b.due_at = S.SUBMITTED, now, now + timedelta(days=b.turnaround_days)
        b.save()
        _event(b, "submitted", "Footage submitted for review", by)
        transaction.on_commit(lambda: _tell_mentor(
            b, "m_footage", f"Footage ready to review: {b.title}",
            f"{b.family.user.public_name} sent footage for {b.player.first_name}. Please deliver your breakdown by "
            f"{when_in(b.due_at, b.mentor.timezone)}.\n\n{summary(b, 'mentor')}"))
    return b


def start_review(b, by):
    with transaction.atomic():
        b = _locked(b)
        if b.mentor.user_id != by.pk or b.status != S.SUBMITTED:
            raise MentorshipError("This review can't be started.")
        b.status = S.IN_REVIEW
        b.save(update_fields=["status", "updated_at"])
        _event(b, "in_review", "Mentor started the review", by)
        transaction.on_commit(lambda: _tell_family(b, "m_review_started", f"{b.mentor.first_name} is reviewing your footage",
                                                   f"Your review is under way. Expected by {when_in(b.due_at, b.family.user.timezone)}.\n\n{summary(b)}"))
    return b


def can_deliver(b):
    if b.is_live:
        return b.status == S.COMPLETED or (b.status == S.CONFIRMED and b.end <= timezone.now())
    return b.status in (S.SUBMITTED, S.IN_REVIEW, S.COMPLETED)


def save_feedback(b, by, feedback, deliver):
    """Save the mentor's feedback (already validated) and, if asked, deliver it and complete the booking."""
    with transaction.atomic():
        b = _locked(b)
        if b.mentor.user_id != by.pk:
            raise MentorshipError("Only the booked mentor can write this feedback.")
        if not can_deliver(b):
            raise MentorshipError("Feedback can be delivered once the session has taken place or the footage has been submitted.")
        feedback.booking = b
        first_delivery = deliver and not feedback.delivered_at
        if first_delivery:
            feedback.delivered_at = timezone.now()
        feedback.save()
        if deliver:
            if b.status != S.COMPLETED:
                _complete(b, by)
            _event(b, "feedback", "Feedback delivered" if first_delivery else "Feedback updated", by)
            transaction.on_commit(lambda: _tell_family(
                b, "m_feedback", f"Your feedback from {b.mentor.display_name} is ready",
                f"{b.mentor.first_name} delivered your {b.title} breakdown. Read it and save recommendations to your development plan:\n"
                f"{url(b.get_absolute_url())}"))
    return feedback


def mark_complete(b, by):
    with transaction.atomic():
        b = _locked(b)
        if b.mentor.user_id != by.pk and not by.is_owner:
            raise MentorshipError("You can't complete this booking.")
        if not b.is_live or b.status != S.CONFIRMED or b.end > timezone.now():
            raise MentorshipError("Sessions can be marked complete once they have ended.")
        _complete(b, by)
    return b


def _complete(b, by=None, auto=False):
    site = SiteSettings.get()
    now = timezone.now()
    b.status, b.completed_at = S.COMPLETED, now
    b.issue_window_ends_at = now + timedelta(hours=site.issue_window_hours)
    b.save()
    _event(b, "completed", "Completed automatically" if auto else "Completed", by)
    refresh_stats(b.mentor)
    if b.is_intro and site.mentor_intro_pay_cents:
        b.payout_status = PO.NOT_DUE
        b.save(update_fields=["payout_status", "updated_at"])
        transaction.on_commit(lambda: pay_intro_call(b))
    transaction.on_commit(lambda: _tell_family(
        b, "m_completed", f"Completed: {b.title} with {b.mentor.display_name}",
        f"How did it go? Leave a review to help other players find the right mentor:\n{url(b.get_absolute_url())}#review\n\n"
        f"If something went wrong, you can report a problem from the same page within {site.issue_window_hours} hours."))


# ---------------------------------------------------------------- disputes

def can_dispute(b):
    if b.has_open_dispute or b.dispute_status == B.DisputeStatus.RESOLVED or not (b.is_paid or b.plan_id):
        return False
    if b.status == S.COMPLETED:
        return bool(b.issue_window_ends_at and timezone.now() < b.issue_window_ends_at)
    if not b.is_live and b.status in (S.SUBMITTED, S.IN_REVIEW) and b.due_at:
        return timezone.now() > b.due_at  # the review is overdue
    return False


def open_dispute(b, by, reason):
    with transaction.atomic():
        b = _locked(b)
        if b.family.user_id != by.pk:
            raise MentorshipError("You can't report a problem with this booking.")
        if not can_dispute(b):
            raise MentorshipError("A problem can't be reported for this booking right now. Please contact us instead.")
        b.dispute_status, b.dispute_reason, b.dispute_opened_at = B.DisputeStatus.OPEN, reason.strip(), timezone.now()
        b.save()
        _event(b, "dispute_opened", f"Problem reported: {reason[:200]}", by)

        def tell():
            notify_owners("m_dispute", f"Mentorship problem reported: {b.reference}",
                          f"{b.family.user.public_name} reported a problem.\n\n{reason}\n\n{url('/owner/mentorship/bookings/' + b.reference + '/')}")
            _tell_mentor(b, "m_dispute", f"A problem was reported: {b.title}",
                         "The family reported a problem with this booking and we're looking into it. If a refund is due, it comes "
                         "from your Stripe balance, less our share of the platform fee. We'll be in touch.")
        transaction.on_commit(tell)
    return b


def resolve_dispute(b, by, refund_cents, note, return_call=False):
    with transaction.atomic():
        b = _locked(b)
        if not b.has_open_dispute:
            raise MentorshipError("There's no open problem on this booking.")
        refunded = _refund(b, refund_cents, by, "Problem resolved with a refund") if refund_cents and b.is_paid else 0
        call_back = bool(return_call and b.plan_id and b.plan_call_used)
        if call_back:
            b.plan_call_used = False
        b.dispute_status, b.dispute_resolved_at, b.dispute_resolution = B.DisputeStatus.RESOLVED, timezone.now(), note.strip()
        if b.price_cents and b.refunded_cents == b.price_cents:
            b.status = S.REFUNDED
        elif b.status != S.COMPLETED:
            _complete(b, by)
        b.save()
        outcome = (f" (refund {dollars(refunded)})" if refunded else "") + (" (call returned to the plan)" if call_back else "")
        _event(b, "dispute_resolved", f"Resolved: {note[:200]}{outcome}", by)
        fam = (f"{dollars(refunded)} is on its way back to your card." if refunded
               else "The call has gone back to your plan." if call_back else "No refund was issued.")
        transaction.on_commit(lambda: (
            _tell_family(b, "m_refund", f"Update on your problem report ({b.reference})", f"{note}\n\n{fam}"),
            _tell_mentor(b, "m_dispute", f"Problem resolved: {b.title}",
                         f"{note}\n\n" + (f"{dollars(refunded)} was refunded from your Stripe balance; your earnings for this booking are now "
                                          f"{dollars(b.mentor_net_cents)}." if refunded else
                                          "The call went back to the family's plan." if call_back else "No refund was issued.")),
        ))
    return b


def owner_refund(b, by, amount, reason):
    with transaction.atomic():
        b = _locked(b)
        refunded = _refund(b, amount, by, reason or "Refund by ConnectMyCoach")
        if b.refunded_cents == b.price_cents and b.status in (S.COMPLETED,) + tuple(B.ACTIVE):
            b.status = S.REFUNDED
        b.save()
        transaction.on_commit(lambda: (
            _tell_family(b, "m_refund", f"Refund: {dollars(refunded)} ({b.reference})",
                         f"We've refunded {dollars(refunded)} to your card for {b.title}. It takes 5 to 10 business days to appear."
                         + (f"\n\nNote: {reason}" if reason else "")),
            _tell_mentor(b, "m_refund", f"Refund issued: {b.title}",
                         f"ConnectMyCoach refunded {dollars(refunded)} on booking {b.reference} from your Stripe balance. "
                         f"Your earnings for it are now {dollars(b.mentor_net_cents)}."),
        ))
    return refunded


# ---------------------------------------------------------------- platform-paid intro calls (owner setting)

def pay_intro_call(b):
    """If Settings pays mentors for intro calls, the platform transfers it after the call. Marked paid only once
    Stripe confirms the transfer; a failure is retried by the daily job."""
    amount = SiteSettings.get().mentor_intro_pay_cents
    with transaction.atomic():
        b = _locked(b)
        if not b.is_intro or b.status != S.COMPLETED or b.payout_status != PO.NOT_DUE or not amount:
            return False
        athlete = athlete_for(b.mentor.user)
        if not athlete.can_take_payments:
            return False
        try:
            ref = get_gateway().transfer(athlete.stripe_account_id, amount, f"Intro call {b.reference}")
        except PaymentError as e:
            _event(b, "payout_failed", f"Intro call payment failed: {e}")
            return False
        b.payout_status, b.payout_ref, b.paid_out_cents, b.paid_out_at = PO.PAID, ref, amount, timezone.now()
        b.save()
        _btxn(b, TX.PLATFORM_PAYMENT, amount, ref=ref, player=amount, note=f"Intro call paid by ConnectMyCoach ({b.reference})")
        _event(b, "paid_out", f"{dollars(amount)} paid to the mentor for the intro call")
        transaction.on_commit(lambda: _tell_mentor(b, "m_payout", f"Intro call paid: {dollars(amount)}",
                                                   f"ConnectMyCoach sent {dollars(amount)} for your intro call {b.reference} to your Stripe account."))
    return True


def connect_payouts(mentor, by):
    """Payments go to the player's own Stripe account (shared with their coach profile, if they have one)."""
    from compliance.services import connect_stripe
    return connect_stripe(athlete_for(mentor.user), by)


# ---------------------------------------------------------------- reviews

def can_review(b, user):
    site = SiteSettings.get()
    return (
        b.status == S.COMPLETED and b.family.user_id == user.pk and not has_review(b)
        and b.completed_at and timezone.now() <= b.completed_at + timedelta(days=site.review_window_days)
    )


def has_review(b):
    return MentorReview.objects.filter(booking=b).exists()


def leave_review(b, by, rating, text, communication=None, advice_quality=None, value=None):
    with transaction.atomic():
        b = _locked(b)
        if not can_review(b, by):
            raise MentorshipError("You can review a mentor once, after a completed booking.")
        r = MentorReview.objects.create(booking=b, mentor=b.mentor, family=b.family, rating=rating, text=text.strip(),
                                        communication=communication, advice_quality=advice_quality, value=value)
        refresh_stats(b.mentor)
        _event(b, "reviewed", f"Left a {rating}-star review", by)
        transaction.on_commit(lambda: _tell_mentor(b, "m_review", f"New {rating}-star review",
                                                   f"{r.reviewer_label} reviewed {b.title}:\n\n\"{r.text}\"\n\nReply from your dashboard: {url('/mentor/reviews/')}"))
    return r


def reply_to_review(review, by, text):
    if review.mentor.user_id != by.pk:
        raise MentorshipError("You can only reply to your own reviews.")
    review.reply, review.replied_at = text.strip(), timezone.now()
    review.save(update_fields=["reply", "replied_at"])
    return review


def refresh_stats(mentor):
    agg = mentor.reviews.filter(is_hidden=False).aggregate(avg=Avg("rating"), n=Count("id"))
    mentor.rating_avg = round(agg["avg"], 2) if agg["avg"] else None
    mentor.rating_count = agg["n"]
    mentor.sessions_completed = mentor.bookings.filter(status=S.COMPLETED).count()
    mentor.min_price_cents = mentor.packages.filter(is_active=True, price_cents__gt=0).exclude(
        kind__in=[K.LIVE_30, K.LIVE_60]).aggregate(m=Min("price_cents"))["m"]
    MentorProfile.objects.filter(pk=mentor.pk).update(
        rating_avg=mentor.rating_avg, rating_count=mentor.rating_count, sessions_completed=mentor.sessions_completed,
        min_price_cents=mentor.min_price_cents,
    )


# ---------------------------------------------------------------- development plan

def save_recommendation(b, by, text):
    if b.family.user_id != by.pk:
        raise MentorshipError("You can't save this.")
    text = (text or "").strip()
    fb = MentorFeedback.objects.filter(booking=b, delivered_at__isnull=False).first()
    if not fb or text not in fb.recommendation_list:
        raise MentorshipError("That recommendation isn't part of this feedback.")
    item, _ = ActionItem.objects.get_or_create(family=b.family, booking=b, text=text[:300],
                                               defaults=dict(player=b.player, from_mentor=True))
    return item


# ---------------------------------------------------------------- mentor applications

def accept_mentor_agreement(user, ip=None):
    doc = LegalDocument.objects.filter(slug="mentor-agreement").first()
    if doc:
        LegalAcceptance.objects.get_or_create(user=user, document_slug=doc.slug, version=doc.version, defaults={"ip_address": ip})


def application_problems(mentor):
    """What still blocks approval."""
    site = SiteSettings.get()
    out = []
    if not mentor.credentials_verified:
        out.append("Playing credentials not verified yet")
    if site.mentor_requires_background_check and mentor.bg_status != MentorProfile.BackgroundCheck.CLEAR:
        out.append("Background check is not clear yet")
    if not mentor.photo:
        out.append("No profile picture")
    return out


def set_mentor_status(mentor, by, status, reason=""):
    S_ = MentorProfile.Status
    if status == S_.APPROVED and application_problems(mentor):
        raise MentorshipError("Can't approve yet: " + "; ".join(application_problems(mentor)) + ".")
    old = mentor.status
    mentor.status, mentor.status_reason = status, reason.strip()
    mentor.reviewed_at, mentor.reviewed_by = timezone.now(), by
    if status == S_.APPROVED and not mentor.approved_at:
        mentor.approved_at = timezone.now()
    mentor.save()
    cancelled = 0
    if status == S_.APPROVED:
        sync_catalog(mentor)
    if status == S_.SUSPENDED:
        for b in mentor.bookings.filter(status__in=B.ACTIVE):
            cancel_booking(b, by, reason="Mentor unavailable", refund_cents=b.price_cents - b.refunded_cents, return_call=True)
            cancelled += 1
        for plan in mentor.plans.filter(status=MentorPlan.Status.ACTIVE):
            if plan.calls_left:
                refund_plan(plan, by, note="Mentor no longer available")
    activity(mentor.user, f"Mentor status changed from {old} to {status}", actor=by)
    messages = {
        S_.APPROVED: ("You're approved as a ConnectMyCoach mentor",
                      f"Your mentor profile is live. Add your packages and availability if you haven't yet: {url('/mentor/')}"),
        S_.REJECTED: ("Your mentor application", f"Thanks for applying. We can't approve your application right now.\n\n{reason}"),
        S_.SUSPENDED: ("Your mentor profile is paused", f"Your mentor profile has been suspended and hidden.\n\n{reason}"),
        S_.PENDING: ("Your mentor application is back in review", "We'll be in touch soon."),
    }
    subject, body = messages[status]
    notify(mentor.user, "mentor_status", subject, body)
    return cancelled


def record_view(mentor, request):
    if request.user.is_authenticated and request.user.pk == mentor.user_id:
        return
    seen = request.session.get("mentor_views", [])
    if mentor.pk in seen:
        return
    MentorProfile.objects.filter(pk=mentor.pk).update(profile_views=F("profile_views") + 1)
    request.session["mentor_views"] = (seen + [mentor.pk])[-200:]
