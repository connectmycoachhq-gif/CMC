"""Small builders for tests: a bookable coach and a family with a player who has signed waivers."""
from datetime import time, timedelta
from itertools import count

from django.utils import timezone

from accounts.models import FamilyProfile, Player, User
from bookings import services
from bookings.payments import get_gateway
from coaches.models import AvailabilityRule, CoachProfile, Field
from core.models import LegalDocument

PASSWORD = "test-pass-123"
_n = count(1)


def legal_docs():
    for slug, kind, audience, req in [
        ("terms", "policy", "all", True), ("privacy", "policy", "all", True), ("coach-agreement", "agreement", "coach", True),
        ("liability-waiver", "waiver", "family", False), ("medical-consent", "waiver", "family", False), ("photo-consent", "waiver", "family", False),
    ]:
        LegalDocument.objects.get_or_create(slug=slug, defaults=dict(title=slug.title(), kind=kind, audience=audience, requires_acceptance=req, body="Test."))


def accept_all(user):
    from accounts.models import LegalAcceptance
    for d in LegalDocument.objects.filter(requires_acceptance=True).exclude(kind="waiver"):
        if d.audience in ("all", user.role):
            LegalAcceptance.objects.get_or_create(user=user, document_slug=d.slug, version=d.version)


def make_coach(first="Casey", price=8000, mode="instant", zip_code="22201", **extra):
    i = next(_n)
    u = User.objects.create_user(email=f"coach{i}@example.com", password=PASSWORD, role=User.Role.COACH,
                                 first_name=first, last_name=f"Coach{i}", email_verified=True)
    accept_all(u)
    today = timezone.localdate()
    fields = dict(
        user=u, status=CoachProfile.Status.APPROVED, university="George Mason University", team="mens", class_year="Junior",
        position="MID", roster_url="https://example.com/roster", bio="x" * 80, levels="travel", specialties="passing",
        age_min=6, age_max=18, price_60=price, price_90=int(price * 1.4), booking_mode=mode, home_zip=zip_code,
        home_lat=38.8871, home_lng=-77.0932, confirms_18_plus=True, school_approval_attested=True, on_f1_visa=False,
        no_facilities_attested=True, bg_status="clear", bg_completed_on=today - timedelta(days=30),
        bg_expires_on=today + timedelta(days=300), roster_verified=True, id_verified=True,
        safesport_completed_on=today, payouts_enabled=True, stripe_account_id="acct_test", min_notice_hours=24, buffer_minutes=30,
    )
    fields.update(extra)
    c = CoachProfile.objects.create(**fields)
    Field.objects.create(coach=c, name="Quincy Park", city="Arlington", state="VA", zip_code="22201", lat=38.8871, lng=-77.0932)
    for wd in range(7):
        AvailabilityRule.objects.create(coach=c, weekday=wd, start_time=time(8), end_time=time(21))
    # Dec 6: screening, clearance and Stripe live on the player record; packs come from the rate formula
    from compliance.demo import screen
    screen(u, None, training=True, named=True, school_cleared=True)
    c.sync_packs()
    return c


def make_family(first="Pat", zip_code="22207", sign=True):
    i = next(_n)
    u = User.objects.create_user(email=f"parent{i}@example.com", password=PASSWORD, role=User.Role.FAMILY,
                                 first_name=first, last_name=f"Parent{i}", email_verified=True)
    accept_all(u)
    fam = FamilyProfile.objects.create(user=u, zip_code=zip_code)
    p = Player.objects.create(family=fam, first_name="Sam", last_name="Kid", birth_year=timezone.localdate().year - 10,
                              emergency_contact_name="Pat", emergency_contact_phone="5715550000")
    if sign:
        services.sign_waivers(p, u, "Pat Parent", True, "127.0.0.1")
    return fam


def card(number="4242424242424242"):
    return get_gateway().tokenize(number, "12/30", "123")


def slot_in(days=3, hour=10):
    """A start time `days` from today at `hour` Eastern: inside every test coach's availability."""
    from datetime import datetime
    d = timezone.localdate() + timedelta(days=days)
    return datetime.combine(d, time(hour), tzinfo=timezone.get_default_timezone())


def book(fam, coach, start, length=60, **kw):
    kw.setdefault("card", card())
    return services.create_booking(family=fam, coach=coach, player=fam.players.first(), start=start, length=length,
                                   field=coach.fields.first(), actor=fam.user, **kw)
