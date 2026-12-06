"""Email and text notifications (F-17).

Every message is recorded in the Notification outbox so the owner can see exactly
what was sent. Email goes through Django's email backend (console in development,
SMTP/Postmark/SendGrid in production). Texts go through Twilio when configured and
are only sent to people who opted in at sign-up.
"""
import base64
import logging
import urllib.parse
import urllib.request

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.utils import timezone

from .models import Notification, SiteSettings

log = logging.getLogger(__name__)

# Which channels each role gets per event (the F-17 table).
MATRIX = {
    "booking_confirmed": {"family": ["email"], "coach": ["email", "sms"]},
    "booking_requested": {"family": ["email"], "coach": ["email", "sms"]},
    "request_accepted": {"family": ["email"]},
    "request_declined": {"family": ["email"]},
    "request_expired": {"family": ["email"], "coach": ["email"]},
    "reminder_24h": {"family": ["email", "sms"], "coach": ["email", "sms"]},
    "booking_cancelled": {"family": ["email"], "coach": ["email", "sms"]},
    "booking_rescheduled": {"family": ["email"], "coach": ["email", "sms"]},
    "reschedule_proposed": {"family": ["email"], "coach": ["email", "sms"]},
    "session_completed": {"family": ["email"]},
    "payout_sent": {"coach": ["email"]},
    "new_message": {"family": ["email"], "coach": ["email"]},
    "package_purchased": {"family": ["email"], "coach": ["email"]},
    "coach_status": {"coach": ["email"]},
    "bg_expiring": {"coach": ["email"], "owner": ["email"]},
    "new_application": {"owner": ["email"]},
    "report_filed": {"owner": ["email"]},
    "issue_reported": {"owner": ["email"]},
    "coach_flagged": {"owner": ["email"]},
    "account": {"family": ["email"], "coach": ["email"], "owner": ["email"]},
    # Mentorship marketplace
    "m_booked": {"family": ["email"], "mentor": ["email", "sms"], "coach": ["email", "sms"]},
    "m_payment": {"family": ["email"]},
    "m_requested": {"family": ["email"], "mentor": ["email", "sms"], "coach": ["email", "sms"]},
    "m_request_answered": {"family": ["email"]},
    "m_request_expired": {"family": ["email"], "mentor": ["email"], "coach": ["email"]},
    "m_reminder": {"family": ["email", "sms"], "mentor": ["email", "sms"], "coach": ["email", "sms"]},
    "m_cancelled": {"family": ["email"], "mentor": ["email", "sms"], "coach": ["email", "sms"]},
    "m_rescheduled": {"family": ["email", "sms"], "mentor": ["email", "sms"], "coach": ["email", "sms"]},
    "m_footage": {"mentor": ["email"], "coach": ["email"]},
    "m_review_started": {"family": ["email"]},
    "m_completed": {"family": ["email"]},
    "m_feedback": {"family": ["email"]},
    "m_refund": {"family": ["email"], "mentor": ["email"], "coach": ["email"]},
    "m_payout": {"mentor": ["email"], "coach": ["email"]},
    "m_dispute": {"mentor": ["email"], "coach": ["email"], "owner": ["email"]},
    "m_review": {"mentor": ["email"], "coach": ["email"]},
    "mentor_status": {"mentor": ["email"], "coach": ["email"], "family": ["email"]},
    "mentor_application": {"owner": ["email"]},
}


def url(path):
    return f"{settings.SITE_URL}{path}"


def notify(user, event, subject, body, sms=None):
    """Send one event to one person on the channels the matrix allows."""
    if user is None or user.deleted_at:
        return
    channels = MATRIX.get(event, {}).get(user.role, ["email"])
    if "email" in channels and user.email:
        _email(user, event, subject, body)
    if "sms" in channels and sms and user.sms_opt_in and user.phone:
        _sms(user, event, sms)


def notify_owners(event, subject, body):
    owners = list(get_user_model().objects.filter(role="owner", is_active=True, deleted_at__isnull=True))
    for owner in owners:
        notify(owner, event, subject, body)
    if not owners:  # never lose an alert (safety reports included) because no owner account exists yet
        send_plain_email(SiteSettings.get().contact_email, subject, body, event=event)


def send_plain_email(to, subject, body, event="account", user=None):
    _email(user, event, subject, body, to=to)


def _email(user, event, subject, body, to=None):
    to = to or user.email
    site = SiteSettings.get()
    footer = f"\n\n--\nConnectMyCoach · {settings.SITE_URL}\nQuestions? Reply or write to {site.contact_email}."
    status = Notification.Status.SENT
    try:
        send_mail(subject, body + footer, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
    except Exception:  # never let a mail outage break a booking
        log.exception("Email to %s failed", to)
        status = Notification.Status.FAILED
    Notification.objects.create(user=user, channel="email", to=to, event=event, subject=subject, body=body, status=status)


def _sms(user, event, text):
    text = f"ConnectMyCoach: {text} Reply STOP to opt out."
    status = Notification.Status.SIMULATED
    if settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN and settings.TWILIO_FROM_NUMBER:
        try:
            endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json"
            data = urllib.parse.urlencode({"To": user.phone, "From": settings.TWILIO_FROM_NUMBER, "Body": text}).encode()
            req = urllib.request.Request(endpoint, data=data)
            token = base64.b64encode(f"{settings.TWILIO_ACCOUNT_SID}:{settings.TWILIO_AUTH_TOKEN}".encode()).decode()
            req.add_header("Authorization", f"Basic {token}")
            urllib.request.urlopen(req, timeout=10)
            status = Notification.Status.SENT
        except Exception:
            log.exception("SMS to %s failed", user.phone)
            status = Notification.Status.FAILED
    Notification.objects.create(user=user, channel="sms", to=user.phone, event=event, body=text, status=status)


# ---------- booking message builders ----------

def when(dt):
    return timezone.localtime(dt).strftime("%A, %B %-d at %-I:%M %p ET")


def when_in(dt, tz_name):
    """A time in someone's own time zone, e.g. 'Tuesday, March 3 at 4:00 PM PT'."""
    from core.timezones import safe_zone, short_label

    return f"{dt.astimezone(safe_zone(tz_name)).strftime('%A, %B %-d at %-I:%M %p')} {short_label(tz_name)}"


def policy_text():
    s = SiteSettings.get()
    return (
        f"Cancellation policy: cancel {s.free_cancel_hours}+ hours before for a full refund. "
        f"Later cancellations and no-shows are not refunded. If your coach cancels, you get a full refund. "
        f"Weather cancellations can be rescheduled for free or fully refunded. Full policy: {url('/legal/cancellation-policy/')}"
    )


def booking_summary(b, for_role="family"):
    lines = [
        f"Coach: {b.coach.public_name} ({b.coach.university})",
        f"Player: {b.players_label}",
        f"When: {when(b.start)} ({b.length_minutes} minutes)",
        f"Where: {b.location_label}",
    ]
    if for_role == "family":
        if b.package_id:
            lines.append("Paid with: your session package")
        else:
            lines.append(f"Total: ${b.total_cents / 100:,.2f}")
    else:
        lines.append(f"Your earnings: ${b.coach_share_cents / 100:,.2f} (paid after the session is complete)")
    if b.note and for_role == "coach":
        lines.append(f"Note from the family: {b.note}")
    lines.append(f"Details and messages: {url(b.get_absolute_url())}")
    return "\n".join(lines)
