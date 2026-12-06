"""Mentorship booking lifecycle. Every state change and every money movement goes through here.

Live session:   pending_payment -> (requested ->) confirmed -> completed -> mentor paid after the hold
Review package: pending_payment -> (requested ->) confirmed -> submitted -> in_review -> completed -> mentor paid
Side exits:     payment_failed, declined, expired, cancelled (refund per policy), refunded (owner)

Rules that keep money safe:
  * Prices come from the mentor's package and the commission in force, computed here, never from the browser.
  * A booking is only treated as paid once the payment provider confirms it (`confirm_payment`).
  * Each booking form carries an idempotency key, and every money step locks the booking row and
    re-checks its state first, so a double click, a retried webhook or two job runs can't charge,
    refund or pay out twice.
  * Mentors are paid only after completion and the issue window, never while a dispute is open, and
    only once the provider confirms the transfer.
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Min
from django.utils import timezone

from accounts.models import LegalAcceptance
from bookings.models import PaymentTransaction
from bookings.payments import PaymentError, get_gateway
from core.audit import activity
from core.models import LegalDocument, SiteSettings
from core.notify import notify, notify_owners, url, when_in

from . import meetings, slots
from .models import (
    ActionItem, BookingEvent, MentorFeedback, MentorPackage, MentorProfile, MentorReview, MentorshipBooking,
)
from .pricing import dollars, quote, refund_split

B = MentorshipBooking
S = MentorshipBooking.Status
PS = MentorshipBooking.PaymentStatus
PO = MentorshipBooking.PayoutStatus
TX = PaymentTransaction.Kind
PAYMENT_WINDOW = timedelta(minutes=20)


class MentorshipError(Exception):
    def __init__(self, message, alternatives=None):
        super().__init__(message)
        self.message = message
        self.alternatives = alternatives or []


# ---------------------------------------------------------------- helpers

def _event(b, kind, message, actor=None):
    BookingEvent.objects.create(booking=b, kind=kind, message=message[:300], actor=actor if getattr(actor, "is_authenticated", False) else None)


def _txn(b, kind, amount, ref="", fee=0, processing=0, note="", by=None, last4=""):
    return PaymentTransaction.objects.create(
        kind=kind, mentorship_booking=b, mentor=b.mentor, family=b.family, amount_cents=amount, fee_cents=fee,
        processing_fee_cents=processing, processor_ref=ref, card_last4=last4, note=note[:255],
        created_by=by if getattr(by, "is_authenticated", False) else None,
    )


def _locked(b):
    return B.objects.select_for_update().select_related("mentor__user", "family__user", "player", "package").get(pk=b.pk)


def family_when(b):
    return when_in(b.start, b.family.user.timezone) if b.start else ""


def mentor_when(b):
    return when_in(b.start, b.mentor.timezone) if b.start else ""


def summary(b, for_role="family"):
    lines = [f"Booking: {b.reference}", f"Package: {b.title}"]
    if for_role == "family":
        lines.append(f"Mentor: {b.mentor.display_name} ({b.mentor.college})")
    else:
        lines.append(f"Player: {b.player.first_name} (booked by {b.family.user.public_name})")
    if b.is_live:
        lines.append(f"When: {family_when(b) if for_role == 'family' else mentor_when(b)} ({b.duration_minutes} minutes, video call)")
    else:
        lines.append(f"Format: review delivered to your dashboard, {b.turnaround_days}-day turnaround once footage is submitted")
    if for_role == "family":
        lines.append(f"Paid: {dollars(b.price_cents)}")
    else:
        lines.append(f"Your earnings: {dollars(b.mentor_earnings_cents)} (price {dollars(b.price_cents)} less "
                     f"{b.commission_pct.normalize()}% platform commission), paid after the session is complete")
    lines.append(f"Details{', meeting link' if b.is_live else ''} and messages: {url(b.get_absolute_url())}")
    return "\n".join(lines)


def _tell_family(b, event, subject, body, sms=None):
    notify(b.family.user, event, subject, body, sms=sms)


def _tell_mentor(b, event, subject, body, sms=None):
    notify(b.mentor.user, event, subject, body, sms=sms)


def free_cancel_hours(b):
    return b.mentor.free_cancel_hours


# ---------------------------------------------------------------- booking and payment

def create_booking(*, family, player, package, card, actor, start=None, goals="", questions="", idempotency_key=None):
    """Hold the slot, take payment, confirm. Returns the booking (an existing one for a repeated key)."""
    if idempotency_key:
        existing = B.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if existing.family_id != family.pk:
                raise MentorshipError("This booking form has expired. Please start again.")
            if existing.status == S.PAYMENT_FAILED:
                raise MentorshipError("That payment didn't go through. Please check your card and try again.")
            return existing
    if not card:
        raise MentorshipError("Please add a card to pay for this booking.")

    with transaction.atomic():
        mentor = MentorProfile.objects.select_for_update().select_related("user").get(pk=package.mentor_id)
        package = MentorPackage.objects.get(pk=package.pk)
        if not mentor.is_public or not package.is_active:
            raise MentorshipError("This package is no longer available.")
        if mentor.user_id == family.user_id:
            raise MentorshipError("You can't book yourself.")
        if player.family_id != family.pk:
            raise MentorshipError("Please choose one of your players.")
        if package.is_live:
            if not start:
                raise MentorshipError("Please choose a time.")
            if not slots.is_available(mentor, start, package.duration_minutes):
                raise MentorshipError(
                    "Sorry, that time was just taken or is no longer available.",
                    alternatives=slots.next_open(mentor, package.duration_minutes, n=3),
                )
        q = quote(package)
        try:
            b = B.objects.create(
                idempotency_key=idempotency_key, family=family, player=player, booked_by=actor, mentor=mentor, package=package,
                title=package.title, category=package.category, format=package.format,
                duration_minutes=package.duration_minutes if package.is_live else None,
                turnaround_days=None if package.is_live else package.turnaround_days,
                start=start if package.is_live else None,
                end=start + timedelta(minutes=package.duration_minutes) if package.is_live else None,
                customer_timezone=family.user.timezone, goals=goals.strip(), questions=questions.strip(),
                status=S.PENDING_PAYMENT, payment_expires_at=timezone.now() + PAYMENT_WINDOW,
                price_cents=q["price_cents"], commission_pct=q["commission_pct"], commission_cents=q["commission_cents"],
                mentor_earnings_cents=q["mentor_earnings_cents"], processing_fee_cents=0,
            )
        except IntegrityError:  # the same form was submitted twice at the same moment
            raise MentorshipError("This booking is already being processed. Check your dashboard in a moment.")
        _event(b, "created", f"Booking started for {dollars(b.price_cents)}", actor)

    gateway = get_gateway()
    hold = mentor.booking_mode == MentorProfile.BookingMode.REQUEST
    description = f"ConnectMyCoach mentorship {b.reference}"
    try:
        ref = gateway.authorize(b.price_cents, card, description) if hold else gateway.charge(b.price_cents, card, description)
    except PaymentError as e:
        payment_failed(b, str(e), actor)
        raise MentorshipError(str(e))
    return confirm_payment(b, ref, last4=card.get("last4", ""), brand=card.get("brand", ""), authorized=hold)


def payment_failed(b, reason, actor=None):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.PENDING_PAYMENT:
            return b
        b.status, b.payment_status = S.PAYMENT_FAILED, PS.FAILED
        b.save(update_fields=["status", "payment_status", "updated_at"])
        _event(b, "payment_failed", f"Payment failed: {reason}", actor)
    return b


def confirm_payment(b, ref, last4="", brand="", authorized=False):
    """Record a payment the provider has confirmed. Safe to call more than once (webhook retries)."""
    with transaction.atomic():
        b = _locked(b)
        if b.payment_status in (PS.PAID, PS.AUTHORIZED, PS.PARTIALLY_REFUNDED, PS.REFUNDED):
            return b
        if b.status != S.PENDING_PAYMENT:
            # The hold ran out before the provider confirmed. Give the money straight back.
            gateway = get_gateway()
            if authorized:
                gateway.void(ref)
            else:
                gateway.refund(ref, b.price_cents)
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
            _txn(b, TX.AUTHORIZATION, b.price_cents, ref=ref, last4=last4, note=f"Card hold for {b.reference}")
            _event(b, "authorized", f"Card ending {last4} held for {dollars(b.price_cents)} until the mentor answers")
            transaction.on_commit(lambda: _notify_requested(b))
            return b
        _mark_paid(b, ref, last4)
        _confirm(b)
    return b


def _mark_paid(b, ref, last4):
    from .pricing import processing_fee

    b.payment_status, b.paid_at, b.payment_ref = PS.PAID, timezone.now(), ref
    b.processing_fee_cents = processing_fee(b.price_cents)
    _txn(b, TX.CHARGE, b.price_cents, ref=ref, fee=b.commission_cents, processing=b.processing_fee_cents, last4=last4,
         note=f"{b.title} ({b.reference}): {b.commission_pct.normalize()}% commission {dollars(b.commission_cents)}, "
              f"mentor {dollars(b.mentor_earnings_cents)}")
    _event(b, "paid", f"Payment of {dollars(b.price_cents)} confirmed (card ending {last4 or b.card_last4})")


def _confirm(b):
    b.status, b.confirmed_at = S.CONFIRMED, timezone.now()
    if b.is_live:
        meetings.attach(b)
    b.save()
    _event(b, "confirmed", "Booking confirmed")
    transaction.on_commit(lambda: _notify_confirmed(b))


def _notify_confirmed(b):
    _tell_family(b, "m_payment", f"Payment received: {dollars(b.price_cents)} ({b.reference})",
                 f"Thanks, your payment went through.\n\nAmount: {dollars(b.price_cents)}\nCard: {b.card_brand} ending {b.card_last4}\n"
                 f"For: {b.title} with {b.mentor.display_name}\nReference: {b.reference}\n\n"
                 "ConnectMyCoach never stores your card number.")
    if b.is_live:
        _tell_family(b, "m_booked", f"Confirmed: {b.title} with {b.mentor.display_name}",
                     f"You're booked.\n\n{summary(b)}\n\nThe video link is on the booking page.\n\n{cancel_policy_text(b)}")
        _tell_mentor(b, "m_booked", f"New booking: {b.title} with {b.player.first_name}",
                     f"You have a new mentorship session.\n\n{summary(b, 'mentor')}",
                     sms=f"New mentorship session {mentor_when(b)} with {b.player.first_name}.")
    else:
        _tell_family(b, "m_booked", f"Confirmed: {b.title} with {b.mentor.display_name}",
                     f"You're booked. Next step: upload your footage or share a private link, then press Submit for review.\n\n{summary(b)}")
        _tell_mentor(b, "m_booked", f"New review package: {b.title}",
                     f"{b.family.user.public_name} booked {b.title} for {b.player.first_name}. We'll tell you when the footage arrives.\n\n{summary(b, 'mentor')}")


def _notify_requested(b):
    _tell_family(b, "m_requested", f"Request sent to {b.mentor.display_name}",
                 f"Your card is held for {dollars(b.price_cents)} but not charged. {b.mentor.first_name} has until "
                 f"{when_in(b.request_expires_at, b.family.user.timezone)} to accept. If they don't, the hold is released.\n\n{summary(b)}")
    _tell_mentor(b, "m_requested", f"New request: {b.title}",
                 f"Please accept or decline by {when_in(b.request_expires_at, b.mentor.timezone)}.\n\n{summary(b, 'mentor')}",
                 sms=f"New mentorship request from {b.family.user.public_name}. Answer by {when_in(b.request_expires_at, b.mentor.timezone)}.")


def accept_request(b, by):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED or b.payment_status != PS.AUTHORIZED:
            raise MentorshipError("This request has already been answered.")
        if b.request_expires_at and b.request_expires_at < timezone.now():
            raise MentorshipError("This request has expired.")
        if b.is_live and b.start <= timezone.now():
            raise MentorshipError("This session time has passed.")
        try:
            ref = get_gateway().capture(b.payment_ref, b.price_cents)
        except PaymentError as e:
            raise MentorshipError(f"The card couldn't be charged: {e}")
        _mark_paid(b, ref, b.card_last4)
        _event(b, "accepted", "Mentor accepted the request", by)
        _confirm(b)
    return b


def _release_hold(b, status, by, message, event, subject):
    get_gateway().void(b.payment_ref)
    _txn(b, TX.VOID, b.price_cents, ref=b.payment_ref, note=message, by=by)
    b.status, b.payment_status, b.payout_status = status, PS.VOIDED, PO.NONE
    b.save()
    _event(b, status, message, by)
    transaction.on_commit(lambda: _tell_family(b, event, subject, f"{message} The hold on your card has been released.\n\n{summary(b)}"))


def decline_request(b, by, reason=""):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED:
            raise MentorshipError("This request has already been answered.")
        msg = f"{b.mentor.display_name} can't take this booking." + (f" They said: {reason}" if reason else "")
        _release_hold(b, S.DECLINED, by, msg, "m_request_answered", f"Request declined: {b.title}")
    return b


def expire_request(b):
    with transaction.atomic():
        b = _locked(b)
        if b.status != S.REQUESTED:
            return b
        _release_hold(b, S.EXPIRED, None, f"{b.mentor.display_name} didn't answer in time.", "m_request_expired", f"Request expired: {b.title}")
        transaction.on_commit(lambda: _tell_mentor(b, "m_request_expired", f"Request expired: {b.title}",
                                                   "A request expired before you answered, so the family's card hold was released."))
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


# ---------------------------------------------------------------- refunds (the only place money goes back)

def _refund(b, amount, by, note):
    """Refund `amount` to the card and take it proportionally from the mentor's earnings and the commission.

    Must run inside a transaction on a locked booking. If the mentor was already paid, their part is
    reversed from the payout.
    """
    if amount <= 0:
        return 0
    if b.payment_status not in B.PAID_STATES:
        raise MentorshipError("Only paid bookings can be refunded.")
    if amount > b.price_cents - b.refunded_cents:
        raise MentorshipError(f"You can refund at most {dollars(b.price_cents - b.refunded_cents)}.")
    mentor_part, commission_part = refund_split(b, amount)
    gateway = get_gateway()
    try:
        ref = gateway.refund(b.payment_ref, amount)
    except PaymentError as e:
        raise MentorshipError(f"The refund failed at the payment provider: {e}")
    b.refunded_cents += amount
    b.mentor_refunded_cents += mentor_part
    b.commission_refunded_cents += commission_part
    b.payment_status = PS.REFUNDED if b.refunded_cents == b.price_cents else PS.PARTIALLY_REFUNDED
    _txn(b, TX.REFUND, amount, ref=ref, fee=commission_part, by=by,
         note=f"{note} ({b.reference}): mentor share {dollars(mentor_part)}, commission {dollars(commission_part)}")
    _event(b, "refund", f"Refunded {dollars(amount)}: {note}", by)
    if b.payout_status == PO.PAID and mentor_part:
        reversible = min(mentor_part, b.paid_out_cents - b.payout_reversed_cents)
        if reversible > 0:
            rref = gateway.reverse_transfer(b.payout_ref, reversible)
            b.payout_reversed_cents += reversible
            _txn(b, TX.TRANSFER_REVERSAL, reversible, ref=rref, by=by, note=f"Payout reversed after refund ({b.reference})")
            _event(b, "payout_reversed", f"{dollars(reversible)} taken back from the mentor's payout", by)
    return amount


# ---------------------------------------------------------------- cancellation

def cancel_policy_text(b):
    hours = free_cancel_hours(b)
    if not b.is_live:
        return "Cancellation: full refund until your mentor starts the review."
    extra = " and a 50% refund up to 24 hours before" if b.mentor.cancellation_policy == MentorProfile.CancellationPolicy.FIRM else ""
    return f"Cancellation: full refund up to {hours} hours before the session{extra}. If your mentor cancels, you always get a full refund."


def cancellation_terms(b, user):
    """What happens if this person cancels now: {'allowed', 'refund_cents', 'message'}."""
    now = timezone.now()
    if b.status not in B.ACTIVE:
        return {"allowed": False, "refund_cents": 0, "message": "This booking can't be cancelled."}
    is_mentor = b.mentor.user_id == user.pk
    if b.status == S.REQUESTED:
        return {"allowed": True, "refund_cents": 0, "message": "Your card hasn't been charged. The hold will be released."}
    if is_mentor:
        return {"allowed": True, "refund_cents": b.price_cents - b.refunded_cents,
                "message": "The family gets a full refund. Please only cancel if you really have to."}
    if not b.is_live:
        if b.status == S.IN_REVIEW:
            return {"allowed": False, "refund_cents": 0,
                    "message": "Your mentor has started the review, so it can't be cancelled. If something is wrong, report a problem."}
        return {"allowed": True, "refund_cents": b.price_cents - b.refunded_cents, "message": "You'll get a full refund."}
    if b.start <= now:
        return {"allowed": False, "refund_cents": 0, "message": "This session has already started."}
    hours_left = (b.start - now).total_seconds() / 3600
    full = b.price_cents - b.refunded_cents
    if family_can_cancel_after_mentor_move(b):
        return {"allowed": True, "refund_cents": full, "message": "Your mentor moved this session, so you can cancel for a full refund."}
    if hours_left >= free_cancel_hours(b):
        return {"allowed": True, "refund_cents": full, "message": "You'll get a full refund."}
    if b.mentor.cancellation_policy == MentorProfile.CancellationPolicy.FIRM and hours_left >= 24:
        return {"allowed": True, "refund_cents": b.price_cents // 2,
                "message": f"Your mentor's policy refunds 50% this close to the session ({dollars(b.price_cents // 2)})."}
    return {"allowed": True, "refund_cents": 0,
            "message": f"It's less than {free_cancel_hours(b)} hours before the session, so your mentor's policy gives no refund."}


def cancel_booking(b, by, reason="", refund_cents=None):
    """Cancel as the family, the mentor or an owner (owners choose the refund)."""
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
        if b.status == S.REQUESTED:
            get_gateway().void(b.payment_ref)
            _txn(b, TX.VOID, b.price_cents, ref=b.payment_ref, by=by, note=f"Hold released on cancellation ({b.reference})")
            b.payment_status, refunded = PS.VOIDED, 0
        else:
            if is_owner:
                amount = b.price_cents - b.refunded_cents if refund_cents is None else refund_cents
            else:
                amount = terms["refund_cents"]
            refunded = _refund(b, amount, by, f"Cancelled by {kind.label.split(' by ')[-1]}")
        b.status, b.cancelled_at, b.cancelled_by, b.cancel_kind, b.cancel_reason = S.CANCELLED, timezone.now(), by, kind, reason.strip()
        if b.mentor_net_cents > 0 and b.is_paid:
            b.payout_status = PO.PENDING  # late cancellation: the mentor keeps their share of what wasn't refunded
            b.payout_hold_until = max(timezone.now(), b.start or timezone.now())
        else:
            b.payout_status = PO.NONE
        if b.is_live:
            meetings.cancel(b)
        b.save()
        _event(b, "cancelled", f"{kind.label}" + (f": {reason}" if reason else ""), by)
        refund_line = f"{dollars(refunded)} is on its way back to the card (5 to 10 business days)." if refunded else (
            "The card hold has been released." if b.payment_status == PS.VOIDED else "No refund applies under the cancellation policy.")

        def tell():
            _tell_family(b, "m_cancelled", f"Cancelled: {b.title} with {b.mentor.display_name}",
                         f"{kind.label}.{' Reason: ' + reason if reason else ''}\n\n{refund_line}\n\n{summary(b)}")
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
        _event(b, "submitted", f"Footage submitted; due {when_in(b.due_at, b.mentor.timezone)}", by)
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
    b.payout_status, b.payout_hold_until = PO.PENDING, now + timedelta(hours=site.issue_window_hours)
    b.save()
    _event(b, "completed", "Completed automatically" if auto else "Completed", by)
    refresh_stats(b.mentor)
    transaction.on_commit(lambda: _tell_family(
        b, "m_completed", f"Completed: {b.title} with {b.mentor.display_name}",
        f"How did it go? Leave a review to help other players find the right mentor:\n{url(b.get_absolute_url())}#review\n\n"
        f"If something went wrong, you can report a problem from the same page within {site.issue_window_hours} hours."))


# ---------------------------------------------------------------- disputes

def can_dispute(b):
    if b.has_open_dispute or b.dispute_status == B.DisputeStatus.RESOLVED or not b.is_paid:
        return False
    if b.status == S.COMPLETED:
        return b.payout_status in (PO.PENDING,) and b.payout_hold_until and timezone.now() < b.payout_hold_until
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
        if b.payout_status == PO.PENDING:
            b.payout_status = PO.ON_HOLD
        b.save()
        _event(b, "dispute_opened", f"Problem reported: {reason[:200]}", by)

        def tell():
            notify_owners("m_dispute", f"Mentorship problem reported: {b.reference}",
                          f"{b.family.user.public_name} reported a problem.\n\n{reason}\n\n{url('/owner/mentorship/bookings/' + b.reference + '/')}")
            _tell_mentor(b, "m_dispute", f"A problem was reported: {b.title}",
                         "The family reported a problem with this booking. Your payout is on hold while we look into it. We'll be in touch.")
        transaction.on_commit(tell)
    return b


def resolve_dispute(b, by, refund_cents, note):
    with transaction.atomic():
        b = _locked(b)
        if not b.has_open_dispute:
            raise MentorshipError("There's no open problem on this booking.")
        refunded = _refund(b, refund_cents, by, "Problem resolved with a refund") if refund_cents else 0
        b.dispute_status, b.dispute_resolved_at, b.dispute_resolution = B.DisputeStatus.RESOLVED, timezone.now(), note.strip()
        if b.refunded_cents == b.price_cents:
            b.status = S.REFUNDED
            if b.payout_status != PO.PAID:
                b.payout_status = PO.NONE
        elif b.status != S.COMPLETED:
            _complete(b, by)
            b.payout_hold_until = timezone.now()
        elif b.payout_status == PO.ON_HOLD:
            b.payout_status, b.payout_hold_until = PO.PENDING, timezone.now()
        b.save()
        _event(b, "dispute_resolved", f"Resolved: {note[:200]}" + (f" (refund {dollars(refunded)})" if refunded else ""), by)
        msg = f"{note}\n\n" + (f"{dollars(refunded)} is on its way back to your card." if refunded else "No refund was issued.")
        transaction.on_commit(lambda: (
            _tell_family(b, "m_refund", f"Update on your problem report ({b.reference})", msg),
            _tell_mentor(b, "m_dispute", f"Problem resolved: {b.title}",
                         f"{note}\n\n" + (f"{dollars(refunded)} was refunded; your earnings for this booking are now {dollars(b.mentor_net_cents)}."
                                          if refunded else "No refund was issued; your payout will go out as normal.")),
        ))
    return b


def owner_refund(b, by, amount, reason):
    with transaction.atomic():
        b = _locked(b)
        refunded = _refund(b, amount, by, reason or "Refund by ConnectMyCoach")
        if b.refunded_cents == b.price_cents and b.status in (S.COMPLETED,) + tuple(B.ACTIVE):
            b.status = S.REFUNDED
            if b.payout_status in (PO.PENDING, PO.ON_HOLD, PO.NOT_DUE):
                b.payout_status = PO.NONE
        b.save()
        transaction.on_commit(lambda: (
            _tell_family(b, "m_refund", f"Refund: {dollars(refunded)} ({b.reference})",
                         f"We've refunded {dollars(refunded)} to your card for {b.title}. It takes 5 to 10 business days to appear."
                         + (f"\n\nNote: {reason}" if reason else "")),
            _tell_mentor(b, "m_refund", f"Refund issued: {b.title}",
                         f"ConnectMyCoach refunded {dollars(refunded)} on booking {b.reference}. Your earnings for it are now {dollars(b.mentor_net_cents)}."),
        ))
    return refunded


# ---------------------------------------------------------------- payouts (Stripe Connect transfers)

def pay_mentor(b):
    """Send the mentor's share. Only after completion and the hold, never during a dispute, never twice."""
    with transaction.atomic():
        b = _locked(b)
        if b.payout_status != PO.PENDING or b.has_open_dispute:
            return False
        if b.status not in (S.COMPLETED, S.CANCELLED) or not b.is_paid:
            return False
        if b.payout_hold_until and b.payout_hold_until > timezone.now():
            return False
        amount = b.mentor_net_cents
        if amount <= 0:
            b.payout_status = PO.NONE
            b.save(update_fields=["payout_status", "updated_at"])
            return False
        if not b.mentor.can_be_paid:
            return False  # stays pending until the mentor connects a payout account
        try:
            ref = get_gateway().transfer(b.mentor.stripe_account_id, amount, f"Mentorship {b.reference}")
        except PaymentError as e:
            _event(b, "payout_failed", f"Payout failed: {e}")
            return False
        # The provider confirmed the transfer: only now is the mentor marked as paid.
        b.payout_status, b.payout_ref, b.paid_out_cents, b.paid_out_at = PO.PAID, ref, amount, timezone.now()
        b.save()
        _txn(b, TX.TRANSFER, amount, ref=ref, note=f"Mentor payout for {b.reference}")
        _event(b, "paid_out", f"{dollars(amount)} paid out to the mentor")
        transaction.on_commit(lambda: _tell_mentor(b, "m_payout", f"Payout sent: {dollars(amount)}",
                                                   f"We've sent {dollars(amount)} for {b.title} ({b.reference}) to your payout account."))
    return True


def connect_payouts(mentor, by):
    """Create the mentor's connected payout account. In production this returns Stripe's onboarding link."""
    if not mentor.stripe_account_id:
        mentor.stripe_account_id = get_gateway().create_connected_account(mentor)
    mentor.payouts_enabled = True
    mentor.save(update_fields=["stripe_account_id", "payouts_enabled", "updated_at"])
    activity(mentor.user, "Connected a payout account for mentorship", actor=by)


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
    mentor.min_price_cents = mentor.packages.filter(is_active=True).aggregate(m=Min("price_cents"))["m"]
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
    if status == S_.SUSPENDED:
        for b in mentor.bookings.filter(status__in=B.ACTIVE):
            cancel_booking(b, by, reason="Mentor unavailable", refund_cents=b.price_cents - b.refunded_cents if b.is_paid else 0)
            cancelled += 1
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
