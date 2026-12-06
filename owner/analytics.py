"""F-22 basic analytics: the numbers the financial model depends on, per week and per month."""
from datetime import datetime, timedelta

from django.db.models import Avg, Count, Sum
from django.utils import timezone

from accounts.models import FamilyProfile
from bookings.models import Booking, PaymentTransaction
from coaches.models import CoachProfile

T = PaymentTransaction.Kind
S = Booking.Status


def _periods(kind, n):
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    out = []
    if kind == "week":
        start = today - timedelta(days=today.weekday())
        for i in range(n):
            s = start - timedelta(weeks=i)
            out.append((f"Week of {s:%b %-d}", datetime.combine(s, datetime.min.time(), tz), datetime.combine(s + timedelta(days=7), datetime.min.time(), tz)))
    else:
        y, m = today.year, today.month
        for _ in range(n):
            s = datetime(y, m, 1, tzinfo=tz)
            ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
            out.append((f"{s:%B %Y}", s, datetime(ny, nm, 1, tzinfo=tz)))
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def period_stats(start, end):
    tx = PaymentTransaction.objects.filter(created_at__gte=start, created_at__lt=end, mentorship_booking__isnull=True)
    charges = tx.filter(kind=T.CHARGE).aggregate(s=Sum("amount_cents"), f=Sum("fee_cents"))
    credit_used = tx.filter(kind=T.CREDIT_USED).aggregate(s=Sum("amount_cents"))["s"] or 0
    refunds = tx.filter(kind=T.REFUND).aggregate(s=Sum("amount_cents"))["s"] or 0
    confirmed = Booking.objects.filter(confirmed_at__gte=start, confirmed_at__lt=end)
    agg = confirmed.aggregate(n=Count("id"), avg=Avg("total_cents"))
    completed = Booking.objects.filter(completed_at__gte=start, completed_at__lt=end, status__in=[S.COMPLETED, S.PAID_OUT, S.ISSUE, S.REFUNDED])
    fams = {}
    for fam_id, done in completed.values_list("family_id", "completed_at"):
        fams.setdefault(fam_id, done)
    rebooked = sum(
        1 for fam_id, done in fams.items()
        if Booking.objects.filter(family_id=fam_id, created_at__gt=done, created_at__lte=done + timedelta(days=30)).exclude(status__in=[S.DECLINED, S.EXPIRED]).exists()
    )
    return {
        "new_families": FamilyProfile.objects.filter(created_at__gte=start, created_at__lt=end).count(),
        "new_coaches": CoachProfile.objects.filter(created_at__gte=start, created_at__lt=end).count(),
        "bookings": agg["n"],
        "completed": completed.count(),
        "cancellations": Booking.objects.filter(cancelled_at__gte=start, cancelled_at__lt=end, status=S.CANCELLED).count(),
        "gbv": (charges["s"] or 0) + credit_used,
        "fees": charges["f"] or 0,
        "refunds": refunds,
        "avg_booking": int(agg["avg"] or 0),
        "rebook_rate": round(100 * rebooked / len(fams)) if fams else None,
    }


def table(kind="week", n=8):
    return [{"label": label, **period_stats(s, e)} for label, s, e in _periods(kind, n)]
