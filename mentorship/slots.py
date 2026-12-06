"""Open times for live mentorship sessions.

Weekly availability is kept in the mentor's own time zone. Every time is stored in UTC and shown
in the viewer's time zone, so a mentor in Los Angeles and a family in Virginia see the same instant
labelled correctly for each of them (and daylight-saving changes are handled by zoneinfo).

A slot is open when it is inside a weekly window, not on a blocked date, after the mentor's minimum
notice, and clear (with the mentor's break) of every other session that person has: mentorship
bookings, and coaching sessions or Google Calendar busy time if the mentor is also a coach.
"""
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from core.timezones import safe_zone

from .models import MentorshipBooking

STEP = timedelta(minutes=30)
HORIZON_DAYS = 42


def mentorship_busy(user_id, start, end, exclude_id=None):
    """(start, end) of live mentorship sessions holding time for this user as a mentor."""
    now = timezone.now()
    qs = (
        MentorshipBooking.objects.filter(
            mentor__user_id=user_id, format="live", status__in=MentorshipBooking.HOLDS_SLOT, start__lt=end, end__gt=start
        )
        .exclude(Q(status="pending_payment") & Q(payment_expires_at__lt=now))
        .exclude(Q(status="requested") & Q(request_expires_at__lt=now))
    )
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return list(qs.values_list("start", "end"))


def _coaching_busy(user_id, start, end):
    from bookings.models import Booking
    from coaches.models import CalendarBusy

    now = timezone.now()
    busy = list(
        Booking.objects.filter(coach__user_id=user_id, status__in=Booking.HOLDS_SLOT, start__lt=end, end__gt=start)
        .exclude(Q(status=Booking.Status.REQUESTED) & Q(request_expires_at__lt=now))
        .values_list("start", "end")
    )
    busy += list(CalendarBusy.objects.filter(coach__user_id=user_id, start__lt=end, end__gt=start).values_list("start", "end"))
    return busy


class MentorCalendar:
    def __init__(self, mentor, start, end, exclude_id=None):
        self.mentor = mentor
        self.tz = safe_zone(mentor.timezone)
        self.buffer = timedelta(minutes=mentor.buffer_minutes)
        self.rules = list(mentor.availability_rules.all())
        self.blocked = {b.date for b in mentor.blocked_dates.all()}
        pad = self.buffer + timedelta(hours=2)
        self.busy = mentorship_busy(mentor.user_id, start - pad, end + pad, exclude_id) + _coaching_busy(mentor.user_id, start - pad, end + pad)

    def is_free(self, s, e):
        return all(not (s < be + self.buffer and e > bs - self.buffer) for bs, be in self.busy)

    def in_window(self, s, e):
        ls, le = s.astimezone(self.tz), e.astimezone(self.tz)
        if ls.date() in self.blocked:
            return False
        if ls.date() != le.date() and le.time() != datetime.min.time():
            return False
        end_t = le.time() if ls.date() == le.date() else datetime.max.time()
        return any(r.weekday == ls.weekday() and r.start_time <= ls.time() and end_t <= r.end_time for r in self.rules)

    def slots(self, length, days, now=None):
        now = now or timezone.now()
        earliest = now + timedelta(hours=self.mentor.min_notice_hours)
        length_td = timedelta(minutes=length)
        today = now.astimezone(self.tz).date()
        out = []
        for i in range(days):
            day = today + timedelta(days=i)
            if day in self.blocked:
                continue
            for rule in self.rules:
                if rule.weekday != day.weekday():
                    continue
                t = datetime.combine(day, rule.start_time, tzinfo=self.tz)
                window_end = datetime.combine(day, rule.end_time, tzinfo=self.tz)
                while t + length_td <= window_end:
                    if t >= earliest and self.is_free(t, t + length_td):
                        out.append(t)
                    t += STEP
        return sorted(set(out))


def _range(days):
    now = timezone.now()
    return now, now + timedelta(days=days + 1)


def open_slots(mentor, length, days=HORIZON_DAYS, now=None):
    start, end = _range(days)
    return MentorCalendar(mentor, start, end).slots(length, days, now)


def slots_by_day(mentor, length, viewer_tz_name, days=HORIZON_DAYS):
    """{date in the viewer's zone: [aware datetimes in the viewer's zone]}, in order."""
    viewer = safe_zone(viewer_tz_name)
    out = {}
    for t in open_slots(mentor, length, days):
        local = t.astimezone(viewer)
        out.setdefault(local.date(), []).append(local)
    return out


def next_open(mentor, length, n=3, after=None):
    found = []
    for t in open_slots(mentor, length):
        if after and t <= after:
            continue
        found.append(t)
        if len(found) >= n:
            break
    return found


def is_available(mentor, start, length, exclude_id=None, ignore_notice=False):
    """Authoritative check, run inside the booking transaction while the mentor row is locked."""
    end = start + timedelta(minutes=length)
    if start <= timezone.now():
        return False
    if not ignore_notice and start < timezone.now() + timedelta(hours=mentor.min_notice_hours):
        return False
    cal = MentorCalendar(mentor, start, end, exclude_id=exclude_id)
    return cal.in_window(start, end) and cal.is_free(start, end)
