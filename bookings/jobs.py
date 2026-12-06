"""Scheduled jobs. Run `python manage.py run_jobs` every 5 to 15 minutes (cron, Render cron job, etc.)."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from coaches import gcal
from coaches.models import CoachProfile
from core.models import SiteSettings
from core.notify import booking_summary, notify, notify_owners, url, when

from . import services
from .models import Booking

S = Booking.Status


def expire_requests(now):
    n = 0
    for b in Booking.objects.filter(status=S.REQUESTED, request_expires_at__lt=now):
        with transaction.atomic():
            services.expire_request(b)
        n += 1
    return n


def send_reminders(now):
    n = 0
    for b in Booking.objects.filter(status=S.CONFIRMED, reminder_sent=False, start__gt=now, start__lte=now + timedelta(hours=24)):
        notify(b.family.user, "reminder_24h", f"Tomorrow: training with {b.coach.public_name}",
               f"A reminder about your session.\n\n{booking_summary(b)}",
               sms=f"Reminder: {b.players_label} trains with {b.coach.public_name} {when(b.start)} at {b.location_label[:60]}.")
        notify(b.coach.user, "reminder_24h", f"Tomorrow: session with {b.player.first_name}",
               f"A reminder about your session.\n\n{booking_summary(b, 'coach')}",
               sms=f"Reminder: session with {b.player.first_name} {when(b.start)} at {b.location_label[:60]}.")
        b.reminder_sent = True
        b.save(update_fields=["reminder_sent"])
        n += 1
    return n


def auto_complete(now, site):
    """F-18: if the coach does nothing, the session completes 48 hours after it ends."""
    n = 0
    for b in Booking.objects.filter(status=S.CONFIRMED, end__lte=now - timedelta(hours=site.auto_complete_hours)):
        with transaction.atomic():
            services._complete(b, auto=True)
        n += 1
    return n


def release_payouts(now):
    """Pay coaches whose hold has ended with no issue reported (and late family cancellations)."""
    n = 0
    due = Booking.objects.filter(
        paid_out_at__isnull=True, coach_share_cents__gt=0, payout_hold_until__lte=now,
        status__in=[S.COMPLETED, S.NO_SHOW, S.CANCELLED],
    ).select_related("coach__user")
    for b in due:
        if b.status == S.CANCELLED and b.cancel_kind != Booking.CancelKind.FAMILY_LATE:
            continue
        with transaction.atomic():
            if services.pay_coach(b):
                n += 1
    return n


def background_check_expiry(now):
    """F-12: warn 30 days before a check expires. Expired checks drop out of search automatically."""
    today = timezone.localdate()
    n = 0
    for c in CoachProfile.objects.filter(bg_status="clear", bg_expiry_warned=False, bg_expires_on__lte=today + timedelta(days=30)):
        notify(c.user, "bg_expiring", "Your background check is about to expire",
               f"Your background check expires on {c.bg_expires_on:%B %-d, %Y}. We'll email you a link to renew it. "
               "If it lapses, your profile is hidden from search until the new check clears.")
        notify_owners("bg_expiring", f"Background check expiring: {c.public_name}",
                      f"{c.user.get_full_name()}'s check expires {c.bg_expires_on:%B %-d, %Y}. Order a re-check: {url(f'/owner/coaches/{c.pk}/')}")
        c.bg_expiry_warned = True
        c.save(update_fields=["bg_expiry_warned"])
        n += 1
    return n


def sync_calendars():
    if not gcal.is_configured():
        return 0
    return sum(1 for c in CoachProfile.objects.filter(gcal_connected=True) if gcal.sync_busy(c))


def run_all(now=None):
    now = now or timezone.now()
    site = SiteSettings.get()
    from mentorship import jobs as mentorship_jobs

    results = {
        "requests_expired": expire_requests(now),
        "reminders_sent": send_reminders(now),
        "auto_completed": auto_complete(now, site),
        "payouts_sent": release_payouts(now),
        "background_check_warnings": background_check_expiry(now),
        "calendars_synced": sync_calendars(),
    }
    results.update(mentorship_jobs.run_all(now, site))
    return results
