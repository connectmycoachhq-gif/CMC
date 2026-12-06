"""Open-slot calculation (F-05, F-06).

A slot is open when it sits inside a weekly availability window, is not on a
blocked date, respects the coach's minimum notice, and does not overlap any
session (plus the travel buffer) or any Google Calendar busy time.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from coaches.models import CalendarBusy

from .models import Booking

EASTERN = ZoneInfo("America/New_York")
STEP = timedelta(minutes=30)
HORIZON_DAYS = 28


def _holding_bookings(coach_ids, start, end, exclude_id=None):
    now = timezone.now()
    qs = Booking.objects.filter(coach_id__in=coach_ids, status__in=Booking.HOLDS_SLOT, start__lt=end, end__gt=start).exclude(
        Q(status=Booking.Status.REQUESTED) & Q(request_expires_at__lt=now)
    )
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return qs.values_list("coach_id", "start", "end")


def _mentorship_busy(user_id, start, end):
    """Live mentorship sessions of a coach who is also a mentor: the same person can't be in two places."""
    from mentorship.slots import mentorship_busy

    return mentorship_busy(user_id, start, end)


class CoachCalendar:
    """Everything needed to compute a coach's open times, loaded once."""

    def __init__(self, coach, start, end, exclude_booking_id=None, prefetched=None):
        self.coach = coach
        buffer = timedelta(minutes=coach.buffer_minutes)
        self.buffer = buffer
        if prefetched is not None:
            self.rules, self.blocked, self.busy = prefetched
        else:
            self.rules = list(coach.availability_rules.all())
            self.blocked = {b.date for b in coach.blocked_dates.all()}
            busy = [(s, e) for _, s, e in _holding_bookings([coach.pk], start - buffer * 2, end + buffer * 2, exclude_booking_id)]
            busy += list(CalendarBusy.objects.filter(coach=coach, start__lt=end, end__gt=start).values_list("start", "end"))
            busy += _mentorship_busy(coach.user_id, start - buffer * 2, end + buffer * 2)
            self.busy = busy

    def is_free(self, s, e):
        for bs, be in self.busy:
            if s < be + self.buffer and e > bs - self.buffer:
                return False
        return True

    def slots(self, day_from, days, length, now=None):
        now = now or timezone.now()
        earliest = now + timedelta(hours=self.coach.min_notice_hours)
        length_td = timedelta(minutes=length)
        out = {}
        for i in range(days):
            day = day_from + timedelta(days=i)
            out[day] = []
            if day in self.blocked:
                continue
            for rule in self.rules:
                if rule.weekday != day.weekday():
                    continue
                t = datetime.combine(day, rule.start_time, tzinfo=EASTERN)
                window_end = datetime.combine(day, rule.end_time, tzinfo=EASTERN)
                while t + length_td <= window_end:
                    if t >= earliest and self.is_free(t, t + length_td):
                        out[day].append(t)
                    t += STEP
            out[day].sort()
        return out


def open_slots(coach, day_from=None, days=7, length=60):
    day_from = day_from or timezone.localdate()
    start = datetime.combine(day_from, datetime.min.time(), tzinfo=EASTERN)
    end = start + timedelta(days=days + 1)
    return CoachCalendar(coach, start, end).slots(day_from, days, length)


def is_available(coach, start, end, exclude_booking_id=None, ignore_notice=False):
    """Authoritative check used inside the booking transaction."""
    local_start = timezone.localtime(start, EASTERN)
    local_end = timezone.localtime(end, EASTERN)
    if local_start.date() != local_end.date() and local_end.time() != datetime.min.time():
        return False
    if not ignore_notice and start < timezone.now() + timedelta(hours=coach.min_notice_hours):
        return False
    if coach.blocked_dates.filter(date=local_start.date()).exists():
        return False
    in_window = coach.availability_rules.filter(
        weekday=local_start.weekday(), start_time__lte=local_start.time(), end_time__gte=local_end.time()
    ).exists()
    if not in_window:
        return False
    cal = CoachCalendar(coach, start, end, exclude_booking_id=exclude_booking_id)
    return cal.is_free(start, end)


def next_open(coach, after=None, n=3, length=60, exclude=None):
    """The next n open start times, used for "This slot was just booked. Here are the next 3 open times."""
    day_from = timezone.localdate()
    found = []
    cal_slots = open_slots(coach, day_from, HORIZON_DAYS, length)
    for day in sorted(cal_slots):
        for t in cal_slots[day]:
            if after and t <= after:
                continue
            if exclude and t == exclude:
                continue
            found.append(t)
            if len(found) >= n:
                return found
    return found


def bulk_next_slot(coaches, length=60, days=HORIZON_DAYS):
    """Next open slot for many coaches with a handful of queries (search results)."""
    if not coaches:
        return {}
    ids = [c.pk for c in coaches]
    day_from = timezone.localdate()
    start = datetime.combine(day_from, datetime.min.time(), tzinfo=EASTERN)
    end = start + timedelta(days=days + 1)
    busy = {}
    for cid, s, e in _holding_bookings(ids, start - timedelta(hours=3), end):
        busy.setdefault(cid, []).append((s, e))
    for cid, s, e in CalendarBusy.objects.filter(coach_id__in=ids, start__lt=end, end__gt=start).values_list("coach_id", "start", "end"):
        busy.setdefault(cid, []).append((s, e))
    from mentorship.models import MentorshipBooking
    by_user = {c.user_id: c.pk for c in coaches}
    for uid, s, e in MentorshipBooking.objects.filter(
        mentor__user_id__in=list(by_user), format="live", status="confirmed", start__lt=end, end__gt=start
    ).values_list("mentor__user_id", "start", "end"):
        busy.setdefault(by_user[uid], []).append((s, e))
    out = {}
    for c in coaches:
        rules = list(c.availability_rules.all())
        blocked = {b.date for b in c.blocked_dates.all()}
        cal = CoachCalendar(c, start, end, prefetched=(rules, blocked, busy.get(c.pk, [])))
        nxt = None
        # Scan a week at a time so most coaches stop early.
        for week in range(0, days, 7):
            got = cal.slots(day_from + timedelta(days=week), 7, length)
            flat = [t for d in sorted(got) for t in got[d]]
            if flat:
                nxt = flat[0]
                break
        out[c.pk] = nxt
    return out
