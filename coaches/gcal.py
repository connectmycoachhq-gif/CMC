"""Google Calendar sync (F-05).

Read: free/busy only (event titles are never fetched or stored) -> CalendarBusy rows.
Write: each confirmed booking becomes an event on the coach's calendar; cancellations remove it.

Runs only when GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are set. Every call is wrapped so
a Google outage can never block a booking. Written against Google's documented REST
endpoints; it needs a Google Cloud project with the Calendar API enabled to exercise.
"""
import json
import logging
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core.crypto import decrypt, encrypt

log = logging.getLogger(__name__)
SCOPES = "https://www.googleapis.com/auth/calendar.freebusy https://www.googleapis.com/auth/calendar.events"
API = "https://www.googleapis.com/calendar/v3"


def is_configured():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def connect_url(redirect_uri, state):
    q = urllib.parse.urlencode({
        "client_id": settings.GOOGLE_CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPES, "access_type": "offline", "prompt": "consent", "state": state,
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{q}"


def _post(endpoint, data, token=None, method="POST", as_json=False):
    body = json.dumps(data).encode() if as_json else urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(endpoint, data=body if method != "DELETE" else None, method=method)
    req.add_header("Content-Type", "application/json" if as_json else "application/x-www-form-urlencoded")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def exchange_code(coach, code, redirect_uri):
    tok = _post("https://oauth2.googleapis.com/token", {
        "code": code, "client_id": settings.GOOGLE_CLIENT_ID, "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })
    coach.gcal_token_encrypted = encrypt(tok["refresh_token"])
    coach.gcal_connected = True
    coach.save(update_fields=["gcal_token_encrypted", "gcal_connected"])
    sync_busy(coach)


def _access_token(coach):
    tok = _post("https://oauth2.googleapis.com/token", {
        "refresh_token": decrypt(coach.gcal_token_encrypted), "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET, "grant_type": "refresh_token",
    })
    return tok["access_token"]


def sync_busy(coach, days=28):
    """Replace the coach's busy blocks with Google's free/busy data for the booking horizon."""
    from .models import CalendarBusy

    if not (is_configured() and coach.gcal_connected):
        return False
    try:
        now = timezone.now()
        ids = [c.strip() for c in (coach.gcal_calendar_ids or "primary").split(",") if c.strip()]
        data = _post(f"{API}/freeBusy", {
            "timeMin": now.isoformat(), "timeMax": (now + timedelta(days=days)).isoformat(),
            "items": [{"id": i} for i in ids],
        }, token=_access_token(coach), as_json=True)
        blocks = []
        for cal in data.get("calendars", {}).values():
            for b in cal.get("busy", []):
                blocks.append(CalendarBusy(coach=coach, start=b["start"], end=b["end"]))
        CalendarBusy.objects.filter(coach=coach, source="google").delete()
        CalendarBusy.objects.bulk_create(blocks)
        coach.gcal_last_sync = now
        coach.save(update_fields=["gcal_last_sync"])
        return True
    except Exception:
        log.exception("Google free/busy sync failed for coach %s", coach.pk)
        return False


def push_booking(booking):
    coach = booking.coach
    if not (is_configured() and coach.gcal_connected) or booking.status != "confirmed":
        return
    try:
        event = {
            "summary": f"ConnectMyCoach: {booking.players_label}",
            "location": booking.location_label,
            "description": f"Messages and details: {settings.SITE_URL}{booking.get_absolute_url()}",
            "start": {"dateTime": booking.start.isoformat()},
            "end": {"dateTime": booking.end.isoformat()},
        }
        token = _access_token(coach)
        if booking.gcal_event_id:
            _post(f"{API}/calendars/primary/events/{booking.gcal_event_id}", event, token=token, method="PATCH", as_json=True)
        else:
            created = _post(f"{API}/calendars/primary/events", event, token=token, as_json=True)
            booking.gcal_event_id = created.get("id", "")
            booking.save(update_fields=["gcal_event_id"])
    except Exception:
        log.exception("Google event write failed for booking %s", booking.pk)


def remove_booking(booking):
    coach = booking.coach
    if not (is_configured() and coach.gcal_connected and booking.gcal_event_id):
        return
    try:
        _post(f"{API}/calendars/primary/events/{booking.gcal_event_id}", {}, token=_access_token(coach), method="DELETE")
    except Exception:
        log.exception("Google event delete failed for booking %s", booking.pk)
