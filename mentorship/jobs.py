"""Scheduled mentorship jobs, run with the rest by `python manage.py run_jobs` (every 5 minutes)."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from core.notify import notify

from . import services
from .models import MentorshipBooking

B = MentorshipBooking
S = MentorshipBooking.Status


def expire_unpaid(now):
    n = 0
    for b in B.objects.filter(status=S.PENDING_PAYMENT, payment_expires_at__lt=now):
        services.expire_unpaid(b)
        n += 1
    return n


def expire_requests(now):
    n = 0
    for b in B.objects.filter(status=S.REQUESTED, request_expires_at__lt=now):
        services.expire_request(b)
        n += 1
    return n


def send_reminders(now):
    n = 0
    due = B.objects.filter(status=S.CONFIRMED, format="live", reminder_sent=False, start__gt=now, start__lte=now + timedelta(hours=24))
    for b in due.select_related("mentor__user", "family__user", "player"):
        updated = B.objects.filter(pk=b.pk, reminder_sent=False).update(reminder_sent=True)  # claim it: never send twice
        if not updated:
            continue
        notify(b.family.user, "m_reminder", f"Coming up: {b.title} with {b.mentor.display_name}",
               f"A reminder about your mentorship session.\n\n{services.summary(b)}",
               sms=f"Reminder: mentorship with {b.mentor.display_name} {services.family_when(b)}. Join from your dashboard.")
        notify(b.mentor.user, "m_reminder", f"Coming up: {b.title} with {b.player.first_name}",
               f"A reminder about your mentorship session.\n\n{services.summary(b, 'mentor')}",
               sms=f"Reminder: mentorship with {b.player.first_name} {services.mentor_when(b)}.")
        n += 1
    return n


def auto_complete(now, site):
    """Live sessions the mentor didn't mark complete finish automatically after the usual window."""
    n = 0
    cutoff = now - timedelta(hours=site.auto_complete_hours)
    for b in B.objects.filter(status=S.CONFIRMED, format="live", end__lte=cutoff):
        with transaction.atomic():
            b = services._locked(b)
            if b.status == S.CONFIRMED and b.end <= cutoff:
                services._complete(b, auto=True)
                n += 1
    return n


def pay_intro_calls(now):
    """Retry platform-paid intro calls whose transfer hasn't gone through yet (only when Settings pays for intros)."""
    n = 0
    due = B.objects.filter(status=S.COMPLETED, package__kind="intro", payout_status=B.PayoutStatus.NOT_DUE)
    for b in due:
        if services.pay_intro_call(b):
            n += 1
    return n


def run_all(now, site):
    return {
        "mentorship_unpaid_expired": expire_unpaid(now),
        "mentorship_requests_expired": expire_requests(now),
        "mentorship_reminders_sent": send_reminders(now),
        "mentorship_auto_completed": auto_complete(now, site),
        "mentorship_intro_calls_paid": pay_intro_calls(now),
        "mentorship_plans_closed": services.close_expired_plans(),
    }
