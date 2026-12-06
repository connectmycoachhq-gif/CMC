"""Video meetings for live mentorship sessions.

Providers share one small interface so a real integration can be switched on with settings alone:

  mentor_link  (default) each mentor's own Zoom / Google Meet room, entered on their dashboard.
  zoom         one Zoom meeting per booking via a Server-to-Server OAuth app
               (settings ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET; scope meeting:write:admin).

Google Meet per booking needs each mentor to connect Google Calendar (OAuth) and create an event with
conferenceData; until then mentors paste their Meet link as their personal room.

Links are stored on the booking and only shown on the signed-in booking page to the family, the mentor
and owners. Emails link to that page, never to the meeting itself.
"""
import base64
import json
import logging
import urllib.parse
import urllib.request

from django.conf import settings

log = logging.getLogger(__name__)


class MeetingError(Exception):
    pass


class MentorLinkProvider:
    name = "mentor_link"
    label = "Mentor's video room"

    def create(self, booking):
        link = booking.mentor.meeting_link
        return (link, "") if link else ("", "")

    def update(self, booking):
        return self.create(booking)

    def cancel(self, booking):
        return None


class ZoomProvider:
    name = "zoom"
    label = "Zoom"
    API = "https://api.zoom.us/v2"

    def __init__(self):
        if not (settings.ZOOM_ACCOUNT_ID and settings.ZOOM_CLIENT_ID and settings.ZOOM_CLIENT_SECRET):
            raise MeetingError("Zoom is not configured: set ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID and ZOOM_CLIENT_SECRET.")

    def _token(self):
        query = urllib.parse.urlencode({"grant_type": "account_credentials", "account_id": settings.ZOOM_ACCOUNT_ID})
        req = urllib.request.Request(f"https://zoom.us/oauth/token?{query}", method="POST")
        basic = base64.b64encode(f"{settings.ZOOM_CLIENT_ID}:{settings.ZOOM_CLIENT_SECRET}".encode()).decode()
        req.add_header("Authorization", f"Basic {basic}")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)["access_token"]

    def _call(self, method, path, body=None):
        req = urllib.request.Request(f"{self.API}{path}", method=method, data=json.dumps(body).encode() if body else None)
        req.add_header("Authorization", f"Bearer {self._token()}")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}

    def _body(self, b):
        return {
            "topic": f"ConnectMyCoach mentorship: {b.title}", "type": 2, "duration": b.duration_minutes,
            "start_time": b.start.strftime("%Y-%m-%dT%H:%M:%SZ"), "timezone": "UTC",
            "settings": {"waiting_room": True, "join_before_host": False},
        }

    def create(self, booking):
        data = self._call("POST", "/users/me/meetings", self._body(booking))
        return data["join_url"], str(data["id"])

    def update(self, booking):
        if not booking.meeting_ref:
            return self.create(booking)
        self._call("PATCH", f"/meetings/{booking.meeting_ref}", self._body(booking))
        return booking.meeting_url, booking.meeting_ref

    def cancel(self, booking):
        if booking.meeting_ref:
            self._call("DELETE", f"/meetings/{booking.meeting_ref}")


PROVIDERS = {"mentor_link": MentorLinkProvider, "zoom": ZoomProvider}


def provider():
    return PROVIDERS.get(settings.MEETING_PROVIDER, MentorLinkProvider)()


def _apply(booking, action):
    """Create or move the meeting. Falls back to the mentor's own room if the provider fails."""
    try:
        p = provider()
        url, ref = getattr(p, action)(booking)
        name = p.name
    except Exception:
        log.exception("Meeting provider failed for booking %s; using the mentor's own room", booking.pk)
        url, ref = MentorLinkProvider().create(booking)
        name = "mentor_link"
    booking.meeting_url, booking.meeting_ref, booking.meeting_provider = url, ref, name if url else ""


def attach(booking):
    _apply(booking, "create")


def move(booking):
    _apply(booking, "update")


def cancel(booking):
    try:
        if booking.meeting_provider and booking.meeting_provider != "mentor_link":
            provider().cancel(booking)
    except Exception:
        log.exception("Could not cancel meeting for booking %s", booking.pk)
