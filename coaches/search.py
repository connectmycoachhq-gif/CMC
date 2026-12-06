"""F-08: find coaches by location and rating. Only approved, verified coaches appear."""
from django.db.models import Prefetch
from django.utils import timezone

from compliance.models import listable_q

from bookings.slots import bulk_next_slot
from core.geo import miles_between

from .models import CoachProfile, Field

PRIOR_RATING = 4.5  # new coaches are scored as average, so they are not ranked last for having no reviews
PRIOR_WEIGHT = 3


def bayes_rating(c):
    return (PRIOR_RATING * PRIOR_WEIGHT + c.rating_avg * c.rating_count) / (PRIOR_WEIGHT + c.rating_count)


def public_coaches():
    today = timezone.localdate()
    return (
        CoachProfile.objects.filter(
            listable_q("user__athlete__", "training"),
            status=CoachProfile.Status.APPROVED, user__is_active=True, user__is_suspended=False,
        )
        .select_related("user")
        .prefetch_related(Prefetch("fields", queryset=Field.objects.all()), "availability_rules", "blocked_dates")
    )


def search(point=None, distance=None, price_min=None, price_max=None, age=None, specialty=None, gender=None,
           university=None, weekday=None, min_rating=None, sort="best"):
    results = []
    for c in public_coaches():
        nearest_field, nearest_miles = None, None
        if point:
            for f in c.fields.all():
                d = miles_between(point, f.point)
                if d is not None and (nearest_miles is None or d < nearest_miles):
                    nearest_field, nearest_miles = f, d
            radius = distance or 25
            covers = nearest_miles is not None and nearest_miles <= radius
            home_d = miles_between(point, (c.home_lat, c.home_lng))
            if not covers and c.allows_family_location and home_d is not None and home_d <= min(c.travel_radius_miles, radius):
                covers = True
                nearest_miles = nearest_miles if nearest_miles is not None else home_d
            if not covers:
                continue
        else:
            fields = list(c.fields.all())
            nearest_field = fields[0] if fields else None
        price = c.price_from
        if price is None:
            continue
        if price_min and price < price_min * 100:
            continue
        if price_max and price > price_max * 100:
            continue
        if age and not (c.age_min <= age <= c.age_max):
            continue
        if specialty and specialty not in c.specialty_list and specialty != c.position:
            continue
        if gender and c.gender != gender:
            continue
        if university and c.university != university:
            continue
        if weekday is not None and not any(r.weekday == weekday for r in c.availability_rules.all()):
            continue
        if min_rating and (not c.rating_count or c.rating_avg < min_rating):
            continue
        results.append({"coach": c, "field": nearest_field, "miles": nearest_miles, "price": price})

    nexts = bulk_next_slot([r["coach"] for r in results])
    far_future = timezone.now() + timezone.timedelta(days=365)
    for r in results:
        r["next_slot"] = nexts.get(r["coach"].pk)
        r["score"] = (
            bayes_rating(r["coach"]) * 2
            - (r["miles"] or 0) * 0.08
            + (1.0 if r["next_slot"] and (r["next_slot"] - timezone.now()).days < 7 else 0)
        )
    keys = {
        "best": lambda r: -r["score"],
        "rating": lambda r: (-bayes_rating(r["coach"]), r["miles"] or 0),
        "nearest": lambda r: (r["miles"] if r["miles"] is not None else 999),
        "price": lambda r: (r["price"], r["miles"] or 0),
        "soonest": lambda r: (r["next_slot"] or far_future),
    }
    results.sort(key=keys.get(sort, keys["best"]))
    return results
