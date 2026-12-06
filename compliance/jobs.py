"""Daily checks for player records (F-12 annual re-check)."""
from datetime import timedelta

from django.utils import timezone

from core.notify import notify, notify_owners, url

from .models import AthleteRecord
from .services import refresh_screening


def screening_expiry():
    """Recompute every record, then warn players 30 days before a screening step runs out.
    A lapsed step hides the profile automatically until it is renewed."""
    refresh_screening()
    today = timezone.localdate()
    n = 0
    due = AthleteRecord.objects.filter(screening_valid_until__isnull=False, screening_valid_until__lte=today + timedelta(days=30),
                                       screening_valid_until__gte=today).select_related("user")
    for a in due:
        if a.expiry_warned_for == a.screening_valid_until:
            continue
        steps = ", ".join(s["label"].split(" (")[0].lower() for s in a.screening_steps() if s["soon"]) or "a screening step"
        notify(a.user, "screening_expiring", "Your yearly screening renewal is due",
               f"Your {steps} runs out on {a.screening_valid_until:%B %-d, %Y}. Renew it from {url('/athlete/screening/')} "
               "so your profile stays visible.")
        notify_owners("screening_expiring", f"Screening renewal due: {a}",
                      f"{a}'s screening runs out on {a.screening_valid_until:%B %-d, %Y} ({steps}). {url(a.get_owner_url())}")
        AthleteRecord.objects.filter(pk=a.pk).update(expiry_warned_for=a.screening_valid_until)
        n += 1
    return n
