"""Dec 6: give every mentor the platform-set intro call and the two call plans (services.sync_catalog keeps
them in step with Settings from then on)."""
from django.db import migrations

INTRO = ("A short video call to meet the mentor and see if they're a good fit. Free, once per family per mentor. "
         "A parent is present and can see the call.")
PLAN = ("{n} video calls of {m} minutes with a college player: recruiting, college life, training habits and "
        "reviewing your film together. Book each call when it suits you; calls are valid for {d} days. "
        "A parent is present and can see every call.")
DELIVERABLES = "Recruiting and college-life guidance\nFilm reviewed together on the call\nWritten notes after each call"


def forward(apps, schema_editor):
    MentorProfile = apps.get_model("mentorship", "MentorProfile")
    MentorPackage = apps.get_model("mentorship", "MentorPackage")
    SiteSettings = apps.get_model("core", "SiteSettings")
    site = SiteSettings.objects.first()
    intro_on = site.mentor_intro_enabled if site else True
    intro_m = site.mentor_intro_minutes if site else 20
    call_m = site.mentor_call_minutes if site else 45
    days = site.mentor_plan_expiry_days if site else 120
    sizes = [(site.mentor_plan_small_calls, site.mentor_plan_small_price_cents),
             (site.mentor_plan_large_calls, site.mentor_plan_large_price_cents)] if site else [(4, 19900), (8, 34900)]
    for m in MentorProfile.objects.all():
        if intro_on and not MentorPackage.objects.filter(mentor=m, kind="intro").exists():
            MentorPackage.objects.create(mentor=m, kind="intro", title=f"Free {intro_m}-minute intro call", description=INTRO,
                                         format="live", duration_minutes=intro_m, price_cents=0, order=0)
        for order, (n, price) in enumerate(sizes, start=1):
            if not MentorPackage.objects.filter(mentor=m, kind="plan", calls=n).exists():
                MentorPackage.objects.create(mentor=m, kind="plan", calls=n, title=f"{n}-call plan", description=PLAN.format(n=n, m=call_m, d=days),
                                             deliverables=DELIVERABLES, format="live", duration_minutes=call_m, price_cents=price, order=order)
        mins = MentorPackage.objects.filter(mentor=m, is_active=True, price_cents__gt=0).exclude(kind__in=["live_30", "live_60"])
        m.min_price_cents = min((p.price_cents for p in mins), default=None)
        m.save(update_fields=["min_price_cents"])


class Migration(migrations.Migration):
    dependencies = [("mentorship", "0004_plan_idempotency"), ("core", "0004_dec6_settings")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
