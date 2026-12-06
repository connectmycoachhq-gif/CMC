"""Scheduled jobs. Run `python manage.py run_jobs` every 5 to 15 minutes (cron, Render cron job, etc.)."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from coaches import gcal
from coaches.models import CoachProfile
from core.models import SiteSettings
from core.notify import booking_summary, notify, when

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


def sync_calendars():
    if not gcal.is_configured():
        return 0
    return sum(1 for c in CoachProfile.objects.filter(gcal_connected=True) if gcal.sync_busy(c))


def run_all(now=None):
    now = now or timezone.now()
    site = SiteSettings.get()
    from compliance import jobs as compliance_jobs
    from mentorship import jobs as mentorship_jobs

    results = {
        "requests_expired": expire_requests(now),
        "reminders_sent": send_reminders(now),
        "auto_completed": auto_complete(now, site),
        "screening_warnings": compliance_jobs.screening_expiry(),
        "calendars_synced": sync_calendars(),
    }
    results.update(mentorship_jobs.run_all(now, site))
    return results
