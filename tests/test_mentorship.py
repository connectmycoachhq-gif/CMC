"""Mentorship marketplace and Our Story: the full journey, money, scheduling and authorization.

Run with: python manage.py test tests.test_mentorship
"""
import shutil
import tempfile
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo

import pyotp
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import User
from bookings.models import PaymentTransaction
from coaches.models import private_storage
from core.models import Founder, SiteSettings, StorySection
from mentorship import jobs, pricing, services, slots, uploads
from mentorship.forms import CommissionForm
from mentorship.models import (
    ActionItem, MentorAvailabilityRule, MentorFeedback, MentorPackage, MentorPlan, MentorProfile, MentorReview, MentorshipBooking,
    MentorshipCategory, VideoSubmission,
)
from mentorship.services import MentorshipError
from compliance.demo import screen
from compliance.models import AthleteRecord, NILFlag

from .factories import PASSWORD, accept_all, book as book_coaching, card, legal_docs, make_coach, make_family

B = MentorshipBooking
S = MentorshipBooking.Status
PS = MentorshipBooking.PaymentStatus
PO = MentorshipBooking.PayoutStatus
TX = PaymentTransaction.Kind
_n = iter(range(1, 10_000))


def png_bytes():
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#1f6f4a").save(buf, "PNG")
    return buf.getvalue()


MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


def make_mentor(first="Kayla", tz="America/New_York", mode="instant", review_price=12000, policy="standard", named=True, **extra):
    """An approved mentor whose player record is screened, cleared for mentorship and connected to Stripe (Dec 6),
    with the platform catalog (free intro call, 4- and 8-call plans) and one paid film review."""
    i = next(_n)
    u = User.objects.create_user(email=f"mentor{i}@example.com", password=PASSWORD, role=User.Role.MENTOR, first_name=first,
                                 last_name=f"Mentor{i}", email_verified=True, timezone=tz)
    accept_all(u)
    fields = dict(user=u, status=MentorProfile.Status.APPROVED, college="Georgetown University", division="ncaa_d1", team="Georgetown",
                  position="CM", grad_year=2027, bio="b" * 100, credentials_verified=True, bg_status="clear", timezone=tz,
                  booking_mode=mode, cancellation_policy=policy, meeting_link="https://meet.example.com/room", min_notice_hours=24,
                  buffer_minutes=15)
    fields.update(extra)
    m = MentorProfile.objects.create(**fields)
    m.categories.set(MentorshipCategory.objects.filter(slug__in=["in-game-breakdown", "college-pathway"]))
    MentorPackage.objects.create(mentor=m, kind="specialized", title="Full-Game Film Analysis", description="d", format="async",
                                 turnaround_days=5, accepts_footage=True, price_cents=review_price,
                                 category=MentorshipCategory.objects.get(slug="in-game-breakdown"))
    for wd in range(7):
        MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(8), end_time=time(21))
    screen(u, None, mentorship=True, named=named, school_cleared=named, conference="Big East")
    services.sync_catalog(m)
    return m


def pkg(m, kind):
    """"review" = the paid film review, "intro" = the free intro call, "plan4" / "plan8" = the call plans."""
    if kind == "review":
        return m.packages.get(format="async")
    if kind.startswith("plan"):
        return m.packages.get(kind="plan", calls=int(kind[4:]))
    return m.packages.get(kind=kind)


def mslot(days=3, hour=10, tz="America/New_York"):
    d = timezone.localdate() + timedelta(days=days)
    return datetime.combine(d, time(hour), tzinfo=ZoneInfo(tz))


def buy(fam, m, calls=4, number="4242424242424242", key=None):
    return services.buy_plan(family=fam, player=fam.players.first(), package=pkg(m, f"plan{calls}"), card=card(number),
                             actor=fam.user, idempotency_key=key)


def mbook(fam, package, start=None, number="4242424242424242", key=None, **kw):
    """A paid film review or a free intro call."""
    kw.setdefault("parent_present", package.is_live)
    return services.create_booking(family=fam, player=fam.players.first(), package=package, card=card(number), actor=fam.user,
                                   start=start, idempotency_key=key, **kw)


def call(fam, plan, start, key=None, **kw):
    """Book one call from a plan (live, parent-visible)."""
    kw.setdefault("parent_present", True)
    return services.create_booking(family=fam, player=plan.player, package=plan.package, plan=plan, actor=fam.user, start=start,
                                   idempotency_key=key, **kw)


def to_past(b, hours_ago=2):
    """Move a live session so it ended `hours_ago` hours ago."""
    start = timezone.now() - timedelta(hours=hours_ago) - timedelta(minutes=b.duration_minutes)
    B.objects.filter(pk=b.pk).update(start=start, end=start + timedelta(minutes=b.duration_minutes))
    b.refresh_from_db()
    return b


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp()
        cls._private = tempfile.mkdtemp()
        cls._old_private = private_storage._location
        private_storage._location = cls._private
        for attr in ("base_location", "location"):
            private_storage.__dict__.pop(attr, None)
        cls._media_override = override_settings(MEDIA_ROOT=cls._media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        private_storage._location = cls._old_private
        for attr in ("base_location", "location"):
            private_storage.__dict__.pop(attr, None)
        shutil.rmtree(cls._media, ignore_errors=True)
        shutil.rmtree(cls._private, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        legal_docs()
        self.site = SiteSettings.get()
        self.mentor = make_mentor()
        self.fam = make_family()

    def login(self, user):
        c = Client()
        self.assertTrue(c.login(email=user.email, password=PASSWORD))
        return c

    def owner_client(self):
        owner = User.objects.filter(role=User.Role.OWNER).first() or User.objects.create_superuser(
            email="owner@example.com", password=PASSWORD, totp_secret=pyotp.random_base32(), totp_confirmed=True)
        self.owner = owner
        c = Client()
        c.post(reverse("accounts:login"), {"email": owner.email, "password": PASSWORD})
        r = c.post(reverse("accounts:login_2fa"), {"code": pyotp.TOTP(owner.totp_secret).now()})
        self.assertEqual(r.status_code, 302)
        return c


# ---------------------------------------------------------------------------------------------- the whole journey

class FullJourneyTests(Base):
    def test_apply_approve_screen_intro_plan_calls_feedback_review_and_admin_revenue(self):
        # 1. A former player applies (no account yet)
        c = Client()
        cats = list(MentorshipCategory.objects.filter(slug__in=["college-pathway", "in-game-breakdown"]).values_list("pk", flat=True))
        r = c.post(reverse("mentorship:apply"), {
            "acct-first_name": "Jordan", "acct-last_name": "Applicant", "acct-email": "jordan@example.com", "acct-password": "long-enough-pass",
            "acct-is_adult": "on", "photo": SimpleUploadedFile("me.png", png_bytes(), "image/png"), "headline": "D1 defender",
            "college": "University of Maryland", "division": "ncaa_d1", "playing_status": "former", "team": "Maryland", "position": "CB",
            "grad_year": 2022, "years_playing": 15, "bio": "I played four years as a center back and want to help younger players " * 2,
            "categories": cats, "timezone": "America/New_York", "roster_url": "https://example.com/roster", "agree": "on",
        })
        self.assertRedirects(r, reverse("mentorship:mentor_home"), fetch_redirect_response=False)
        m = MentorProfile.objects.get(user__email="jordan@example.com")
        self.assertEqual((m.status, m.user.role), ("pending", "mentor"))
        self.assertEqual(Client().get(m.get_absolute_url()).status_code, 404)  # not public yet

        # 2. Hours, meeting room and Stripe while waiting. Mentors can't price live calls any more (plans are platform-set).
        mc = Client()
        mc.force_login(m.user)
        for wd in range(7):
            mc.post(reverse("mentorship:mentor_calendar"), {"form": "rule", "weekday": wd, "start_time": "08:00", "end_time": "21:00"})
        mc.post(reverse("mentorship:mentor_calendar"), {"form": "settings", "timezone": "America/New_York", "booking_mode": "instant",
                                                        "min_notice_hours": 24, "buffer_minutes": 15, "cancellation_policy": "standard",
                                                        "meeting_link": "https://meet.example.com/jordan"})
        mc.post(reverse("mentorship:mentor_connect"))
        m.refresh_from_db()
        self.assertEqual((m.availability_rules.count(), m.meeting_link, m.can_be_paid), (7, "https://meet.example.com/jordan", True))

        # 3. Approval alone doesn't publish: screening and clearance on the player record must be done too
        oc = self.owner_client()
        oc.post(reverse("owner:mentor", args=[m.pk]), {"action": "approve"})
        m.refresh_from_db()
        self.assertEqual(m.status, "pending")
        MentorProfile.objects.filter(pk=m.pk).update(credentials_verified=True, bg_status="clear")
        oc.post(reverse("owner:mentor", args=[m.pk]), {"action": "approve"})
        m.refresh_from_db()
        self.assertEqual(m.status, "approved")
        self.assertFalse(m.is_public)
        self.assertNotContains(Client().get(reverse("mentorship:marketplace")), m.display_name)
        screen(m.user, self.owner, mentorship=True)
        m = MentorProfile.objects.get(pk=m.pk)
        self.assertTrue(m.is_public)
        self.assertFalse(m.is_anonymous)  # former players get a named profile
        self.assertContains(Client().get(reverse("mentorship:marketplace")), m.display_name)
        self.assertEqual(sorted(m.packages.filter(is_active=True).values_list("kind", "price_cents")), [("intro", 0), ("plan", 19900), ("plan", 34900)])

        # 4. Free intro call: no card, parent must be present
        fc = self.login(self.fam.user)
        player = self.fam.players.first().pk
        intro = pkg(m, "intro")
        base = {"player": player, "accept_policy": "1", "goals": "Recruiting questions"}
        r = fc.post(reverse("mentorship:book", args=[intro.pk]), {**base, "start": mslot(2, 10).isoformat(), "idem": "i1"})
        self.assertEqual(r.status_code, 200)  # no parent-present box: refused
        self.assertFalse(B.objects.exists())
        fc.post(reverse("mentorship:book", args=[intro.pk]), {**base, "start": mslot(2, 10).isoformat(), "idem": "i2", "parent_present": "1"})
        ib = B.objects.get()
        self.assertEqual((ib.status, ib.price_cents, ib.payment_status, ib.duration_minutes), (S.CONFIRMED, 0, PS.NOT_REQUIRED, 20))
        self.assertTrue(ib.parent_present_ack)
        self.assertFalse(PaymentTransaction.objects.exists())
        self.assertEqual(fc.get(reverse("mentorship:book", args=[intro.pk])).status_code, 302)  # one intro per family

        # 5. Buy the 4-call plan: one direct charge on the mentor's account, 40% application fee; the price comes from the server
        plan_pkg = pkg(m, "plan4")
        form = {"player": player, "accept_policy": "1", "card_number": "4242 4242 4242 4242", "card_exp": "12/30", "card_cvc": "123",
                "idem": "plan-form", "price": "1", "price_cents": "100", "amount": "1"}
        r = fc.post(reverse("mentorship:book", args=[plan_pkg.pk]), form)
        plan = MentorPlan.objects.get()
        self.assertRedirects(r, reverse("mentorship:plan_book", args=[plan.reference]), fetch_redirect_response=False)
        fc.post(reverse("mentorship:book", args=[plan_pkg.pk]), form)  # double submit: one plan, one charge
        self.assertEqual(MentorPlan.objects.count(), 1)
        self.assertEqual((plan.price_cents, plan.calls_total, plan.call_minutes, plan.application_fee_cents, plan.processing_fee_cents),
                         (19900, 4, 45, 7960, 607))
        charge = PaymentTransaction.objects.get(mentor_plan=plan, kind=TX.CHARGE)
        self.assertEqual((charge.amount_cents, charge.fee_cents, charge.player_cents), (19900, 7960, 11333))  # about $28 a call
        self.assertEqual(charge.athlete, m.athlete)

        # 6. Book a call from the plan: free at booking, parent-visible, link only on the family's booking page
        r = fc.post(reverse("mentorship:plan_book", args=[plan.reference]),
                    {"player": player, "accept_policy": "1", "parent_present": "1", "start": mslot(3, 10).isoformat(), "idem": "c1"})
        b = B.objects.get(plan=plan)
        self.assertRedirects(r, b.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual((b.status, b.price_cents, b.payment_status, b.duration_minutes, b.plan_call_used), (S.CONFIRMED, 0, PS.NOT_REQUIRED, 45, True))
        self.assertEqual(plan.calls_left, 3)
        self.assertContains(fc.get(b.get_absolute_url()), "https://meet.example.com/jordan")
        self.assertNotContains(Client().get(m.get_absolute_url()), "meet.example.com")

        # 7. The call happens; feedback, saved recommendations, a review
        to_past(b)
        mc.post(reverse("mentorship:action", args=[b.reference, "complete"]))
        b.refresh_from_db()
        self.assertEqual(b.status, S.COMPLETED)
        self.assertTrue(services.can_dispute(b))  # plan calls can be reported within the issue window
        r = mc.post(reverse("mentorship:feedback_edit", args=[b.reference]), {
            "summary": "Great awareness. Work on your body shape.", "strengths": "Reading the game", "improvements": "Scanning",
            "timestamps": "12:30 Good scan before receiving", "recommendations": "Wall passes 3x a week\nWatch one pro game a week", "deliver": "1"})
        self.assertEqual(r.status_code, 302)
        fb = MentorFeedback.objects.get(booking=b)
        self.assertEqual(fb.timestamp_list, [("12:30", "Good scan before receiving")])
        self.assertContains(fc.get(b.get_absolute_url()), "Great awareness")
        fc.post(reverse("mentorship:action", args=[b.reference, "save"]), {"text": "Wall passes 3x a week"})
        fc.post(reverse("mentorship:action", args=[b.reference, "save"]), {"text": "Anything I like"})
        self.assertEqual(list(ActionItem.objects.filter(family=self.fam).values_list("text", flat=True)), ["Wall passes 3x a week"])
        fc.post(reverse("mentorship:action", args=[b.reference, "review"]), {"rating": 5, "communication": 5, "text": "Clear, kind and very specific advice."})
        m.refresh_from_db()
        self.assertEqual((m.rating_count, m.rating_avg), (1, Decimal("5.00")))

        # 8. No payout step: the money is already on the mentor's account. Dashboards read the ledger.
        self.assertContains(mc.get(reverse("mentorship:mentor_earnings")), "$113.33")
        overview = oc.get(reverse("owner:mentorship"))
        self.assertEqual((overview.context["total"]["gross"], overview.context["total"]["commission"], overview.context["total"]["fees"]),
                         (19900, 7960, 607))
        self.assertEqual(overview.context["total"]["platform_net"], 7960)


# ---------------------------------------------------------------------------------------------- money

class PricingTests(Base):
    def test_split_rounds_half_up_and_always_adds_up(self):
        self.assertEqual(pricing.split(10000, Decimal(30)), (3000, 7000))
        self.assertEqual(pricing.split(999, Decimal(25)), (250, 749))  # 249.75 rounds up
        self.assertEqual(pricing.split(3333, Decimal("27.5")), (917, 2416))
        for price in (1, 99, 1234, 5555, 99999):
            c, e = pricing.split(price, Decimal(40))
            self.assertEqual(c + e, price)

    def test_dec6_plan_numbers(self):
        small, large = pricing.quote(pkg(self.mentor, "plan4")), pricing.quote(pkg(self.mentor, "plan8"))
        self.assertEqual((small["application_fee_cents"], small["processing_fee_cents"], small["mentor_net_cents"]), (7960, 607, 11333))
        self.assertEqual((large["application_fee_cents"], large["processing_fee_cents"], large["mentor_net_cents"]), (13960, 1042, 19898))
        self.assertEqual((small["per_call_cents"] // 100, large["per_call_cents"] // 100), (28, 24))  # ~$28 and ~$25 a call
        # Owner switch: processing out of the platform's 40% instead (the training rule)
        SiteSettings.objects.filter(pk=self.site.pk).update(mentor_processing_from="platform")
        q = pricing.direct_split(19900)
        self.assertEqual((q["application_fee_cents"], q["mentor_net_cents"]), (7960 - 607, 11940))

    def test_commission_bounds_and_applies_only_to_new_purchases(self):
        from django.forms.models import model_to_dict
        data = model_to_dict(self.site, fields=CommissionForm._meta.fields)
        data = {k: v for k, v in data.items() if v is not False and v is not None}
        self.assertTrue(CommissionForm({**data, "mentor_commission_pct": "40"}, instance=self.site).is_valid())
        for bad in ("9.99", "50.01"):
            self.assertFalse(CommissionForm({**data, "mentor_commission_pct": bad}, instance=self.site).is_valid())
        p1 = buy(self.fam, self.mentor)
        SiteSettings.objects.filter(pk=self.site.pk).update(mentor_commission_pct=Decimal(30))
        p2 = buy(self.fam, self.mentor)
        p1.refresh_from_db()
        self.assertEqual((p1.application_fee_cents, p2.application_fee_cents), (7960, 5970))

    def test_mentor_price_must_be_within_owner_bounds(self):
        c = self.login(self.mentor.user)
        for price in ("5", "5000"):
            r = c.post(reverse("mentorship:mentor_package_new"), {"title": "X", "description": "d", "turnaround_days": 5,
                                                                 "price": price, "is_active": "on"})
            self.assertEqual(r.status_code, 200)
        self.assertFalse(self.mentor.packages.filter(title="X").exists())
        c.post(reverse("mentorship:mentor_package_new"), {"title": "Highlight review", "description": "d", "turnaround_days": 5,
                                                          "price": "60", "is_active": "on"})
        p = self.mentor.packages.get(title="Highlight review")
        self.assertEqual((p.kind, p.format, p.price_cents), ("specialized", "async", 6000))  # film reviews only


class PaymentTests(Base):
    def test_declined_card_charges_nothing_and_retry_needs_a_new_key(self):
        with self.assertRaises(MentorshipError):
            mbook(self.fam, pkg(self.mentor, "review"), number="4000000000000002", key="k1")
        b = B.objects.get()
        self.assertEqual((b.status, b.payment_status), (S.PAYMENT_FAILED, PS.FAILED))
        self.assertFalse(PaymentTransaction.objects.filter(kind=TX.CHARGE).exists())
        with self.assertRaises(MentorshipError):  # resubmitting the failed form never returns a "paid" booking
            mbook(self.fam, pkg(self.mentor, "review"), key="k1")
        self.assertEqual(mbook(self.fam, pkg(self.mentor, "review"), key="k2").status, S.CONFIRMED)
        with self.assertRaises(MentorshipError):
            buy(self.fam, self.mentor, number="4000000000000002")
        self.assertFalse(MentorPlan.objects.exists())

    def test_web_flow_shows_decline_and_lets_family_retry(self):
        c = self.login(self.fam.user)
        data = {"player": self.fam.players.first().pk, "accept_policy": "1",
                "card_number": "4000 0000 0000 0002", "card_exp": "12/30", "card_cvc": "123", "idem": "tok-1"}
        r = c.post(reverse("mentorship:book", args=[pkg(self.mentor, "plan4").pk]), data)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(MentorPlan.objects.exists())
        data.update(card_number="4242 4242 4242 4242", idem=r.context["idem"])
        c.post(reverse("mentorship:book", args=[pkg(self.mentor, "plan4").pk]), data)
        self.assertEqual(MentorPlan.objects.count(), 1)

    def test_plan_and_review_payments_are_idempotent(self):
        p = buy(self.fam, self.mentor, key="same")
        self.assertEqual(buy(self.fam, self.mentor, key="same").pk, p.pk)
        self.assertEqual(PaymentTransaction.objects.filter(kind=TX.CHARGE).count(), 1)
        b = mbook(self.fam, pkg(self.mentor, "review"))
        services.confirm_payment(b, b.payment_ref, "4242")
        self.assertEqual(PaymentTransaction.objects.filter(mentorship_booking=b, kind=TX.CHARGE).count(), 1)
        self.assertEqual((b.application_fee_cents, b.processing_fee_cents, b.mentor_net_cents), (4800, 378, 6822))
        late = B.objects.create(family=self.fam, player=self.fam.players.first(), booked_by=self.fam.user, mentor=self.mentor,
                                package=pkg(self.mentor, "review"), title="x", format="async", status=S.EXPIRED, price_cents=12000,
                                commission_pct=40, commission_cents=4800, mentor_earnings_cents=7200)
        services.confirm_payment(late, "ch_late", "4242")
        late.refresh_from_db()
        self.assertEqual((late.status, late.payment_status), (S.EXPIRED, PS.UNPAID))
        self.assertTrue(late.events.filter(kind="late_payment_returned").exists())

    def test_mentor_without_stripe_or_screening_is_hidden_and_unbookable(self):
        a = self.mentor.athlete
        AthleteRecord.objects.filter(pk=a.pk).update(charges_enabled=False)
        m = MentorProfile.objects.get(pk=self.mentor.pk)
        self.assertFalse(m.is_public)
        with self.assertRaises(MentorshipError):
            buy(self.fam, m)
        AthleteRecord.objects.filter(pk=a.pk).update(charges_enabled=True, screening_valid_until=timezone.localdate() - timedelta(days=1))
        self.assertFalse(MentorProfile.objects.get(pk=self.mentor.pk).is_public)  # a lapsed yearly check hides the profile

    def test_unpaid_bookings_expire_and_release_the_slot(self):
        start = mslot(3, 10)
        b = B.objects.create(family=self.fam, player=self.fam.players.first(), booked_by=self.fam.user, mentor=self.mentor,
                             package=pkg(self.mentor, "plan4"), title="x", format="live", duration_minutes=45, start=start,
                             end=start + timedelta(minutes=45), status=S.PENDING_PAYMENT, payment_expires_at=timezone.now() + timedelta(minutes=15),
                             price_cents=7000, commission_pct=40, commission_cents=2800, mentor_earnings_cents=4200)
        self.assertFalse(slots.is_available(self.mentor, start, 45))
        self.assertEqual(jobs.expire_unpaid(timezone.now()), 0)
        self.assertEqual(jobs.expire_unpaid(timezone.now() + timedelta(minutes=16)), 1)
        self.assertTrue(slots.is_available(self.mentor, start, 45))
        b.refresh_from_db()
        self.assertEqual((b.status, b.payment_status), (S.PAYMENT_FAILED, PS.FAILED))


class IntroAndPlanTests(Base):
    def test_one_free_intro_per_family_and_mentor_and_parent_must_be_present(self):
        intro = pkg(self.mentor, "intro")
        with self.assertRaises(MentorshipError):
            mbook(self.fam, intro, mslot(2, 10), parent_present=False)
        b = mbook(self.fam, intro, mslot(2, 10))
        self.assertEqual((b.price_cents, b.payment_status, b.duration_minutes), (0, PS.NOT_REQUIRED, 20))
        with self.assertRaises(MentorshipError):
            mbook(self.fam, intro, mslot(2, 14))
        services.cancel_booking(b, self.fam.user)
        self.assertEqual(mbook(self.fam, intro, mslot(2, 14)).status, S.CONFIRMED)  # a cancelled intro doesn't count
        self.assertEqual(mbook(make_family(), intro, mslot(2, 16)).status, S.CONFIRMED)

    def test_platform_can_pay_intro_calls_only_after_the_transfer(self):
        SiteSettings.objects.filter(pk=self.site.pk).update(mentor_intro_pay_cents=1500)
        b = mbook(self.fam, pkg(self.mentor, "intro"), mslot(2, 10))
        to_past(b)
        with self.captureOnCommitCallbacks(execute=True):
            services.mark_complete(b, self.mentor.user)
        b.refresh_from_db()
        self.assertEqual((b.payout_status, b.paid_out_cents), (PO.PAID, 1500))
        self.assertEqual(PaymentTransaction.objects.get(kind=TX.PLATFORM_PAYMENT).amount_cents, 1500)
        self.assertFalse(services.pay_intro_call(b))  # never twice

    def test_plan_calls_run_out_and_unused_calls_are_refunded_from_the_mentor(self):
        plan = buy(self.fam, self.mentor)
        b1 = call(self.fam, plan, mslot(3, 10))
        for d in (4, 5, 6):
            call(self.fam, plan, mslot(d, 10))
        with self.assertRaises(MentorshipError):
            call(self.fam, plan, mslot(7, 10))
        self.assertEqual(plan.calls_left, 0)
        services.cancel_booking(b1, self.fam.user)  # early: the call goes back
        self.assertEqual(plan.calls_left, 1)
        self.owner_client()
        with self.assertRaises(MentorshipError):  # upcoming calls first
            services.refund_plan(plan, self.owner)
        for bk in plan.bookings.filter(status__in=B.ACTIVE):
            services.cancel_booking(bk, self.owner, return_call=bk.start.date() != mslot(4, 10).date())
        plan.refresh_from_db()
        self.assertEqual(plan.calls_left, 3)  # one call counted as used
        refunded = services.refund_plan(plan, self.owner, "Moving away")
        plan.refresh_from_db()
        self.assertEqual((refunded, plan.status, plan.refunded_calls, plan.calls_left), (3 * 4975, "refunded", 3, 0))
        r = PaymentTransaction.objects.get(mentor_plan=plan, kind=TX.REFUND)
        self.assertEqual((r.amount_cents, r.fee_cents, r.player_cents), (14925, 5970, -8955))  # platform returns its 40%

    def test_nil_flags_running_total_and_single_package(self):
        SiteSettings.objects.filter(pk=self.site.pk).update(nil_threshold_cents=60000)
        with self.captureOnCommitCallbacks(execute=True):
            buy(self.fam, self.mentor, calls=8)
        self.assertFalse(NILFlag.objects.exists())
        with self.captureOnCommitCallbacks(execute=True):
            buy(self.fam, self.mentor, calls=4)
        self.assertFalse(NILFlag.objects.exists())  # $548 so far
        with self.captureOnCommitCallbacks(execute=True):
            buy(self.fam, self.mentor, calls=4)
        flag = NILFlag.objects.get()
        self.assertEqual((flag.reason, flag.total_cents, flag.athlete, flag.family), ("running_total", 34900 + 2 * 19900, self.mentor.athlete, self.fam))
        self.assertGreater(flag.due_on, timezone.localdate())
        with self.captureOnCommitCallbacks(execute=True):
            buy(self.fam, self.mentor, calls=4)
        self.assertEqual(NILFlag.objects.count(), 1)  # once per family-player pair
        SiteSettings.objects.filter(pk=self.site.pk).update(nil_threshold_cents=30000)
        with self.captureOnCommitCallbacks(execute=True):
            buy(make_family(), self.mentor, calls=8)
        self.assertTrue(NILFlag.objects.filter(reason="single_package", total_cents=34900).exists())
        mc = self.login(self.mentor.user)
        self.assertContains(mc.get(reverse("compliance:nil")), "NIL Go report")
        csv = mc.get(reverse("compliance:nil_export"))
        self.assertEqual(csv["Content-Type"], "text/csv")
        self.assertIn(b"349.00", csv.content)
        self.assertEqual(self.login(self.fam.user).get(reverse("compliance:nil")).status_code, 403)


class AnonymityTests(Base):
    def test_uncleared_current_player_is_credential_only_until_booking(self):
        m = make_mentor(first="Quinn", named=False)
        self.assertTrue(m.is_anonymous)
        self.assertEqual(m.listing_name, "Current D1 center midfielder, Big East")
        self.assertEqual(Client().get(reverse("mentorship:profile", args=[m.slug])).status_code, 404)  # the name-based address
        page = Client().get(m.get_absolute_url())
        self.assertEqual(page.status_code, 200)
        for secret in (m.user.last_name, "Georgetown"):
            self.assertNotContains(page, secret)
        self.assertNotContains(Client().get(reverse("mentorship:marketplace")), m.user.last_name)
        self.assertContains(Client().get(reverse("mentorship:marketplace")), "Current D1 center midfielder")
        self.assertContains(self.login(self.fam.user).get(reverse("mentorship:book", args=[pkg(m, "plan4").pk])), m.display_name)


# ---------------------------------------------------------------------------------------------- scheduling

class SchedulingTests(Base):
    def test_double_booking_is_refused_with_three_alternatives(self):
        start = mslot(3, 10)
        call(self.fam, buy(self.fam, self.mentor), start)
        other = make_family()
        with self.assertRaises(MentorshipError) as e:
            mbook(other, pkg(self.mentor, "intro"), start + timedelta(minutes=30))  # overlaps
        self.assertEqual(len(e.exception.alternatives), 3)
        with self.assertRaises(MentorshipError):  # inside the 15-minute buffer
            mbook(other, pkg(self.mentor, "intro"), start + timedelta(minutes=50))
        self.assertEqual(mbook(other, pkg(self.mentor, "intro"), start + timedelta(minutes=60)).status, S.CONFIRMED)

    def test_minimum_notice_blocked_dates_and_hours_are_enforced(self):
        intro = pkg(self.mentor, "intro")
        with self.assertRaises(MentorshipError):
            mbook(self.fam, intro, timezone.now() + timedelta(hours=3))
        with self.assertRaises(MentorshipError):  # outside weekly hours (22:00)
            mbook(self.fam, intro, mslot(3, 22))
        self.mentor.blocked_dates.create(date=mslot(4, 10).date())
        with self.assertRaises(MentorshipError):
            mbook(self.fam, intro, mslot(4, 10))

    def test_time_zones_mentor_in_pacific_family_in_eastern(self):
        west = make_mentor(first="Sofia", tz="America/Los_Angeles")
        west.availability_rules.all().delete()
        for wd in range(7):
            MentorAvailabilityRule.objects.create(mentor=west, weekday=wd, start_time=time(9), end_time=time(10))
        days = slots.slots_by_day(west, 45, "America/New_York", days=7)
        first = next(iter(days.values()))[0]
        self.assertEqual((first.hour, first.minute, str(first.tzinfo)), (12, 0, "America/New_York"))  # 9am PT = 12pm ET
        b = call(self.fam, buy(self.fam, west), first)
        self.assertEqual(b.start.astimezone(ZoneInfo("America/Los_Angeles")).hour, 9)
        self.assertIn("12:00 PM ET", services.family_when(b))
        self.assertIn("9:00 AM PT", services.mentor_when(b))

    def test_coach_who_is_also_a_mentor_has_one_calendar_and_one_stripe_account(self):
        coach = make_coach()
        m = MentorProfile.objects.create(user=coach.user, status="approved", college="GMU", division="ncaa_d1", team="GMU", position="CM",
                                         grad_year=2026, bio="b" * 90, credentials_verified=True, bg_status="clear", min_notice_hours=24)
        for wd in range(7):
            MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(8), end_time=time(21))
        screen(coach.user, None, training=True, mentorship=True, named=True, school_cleared=True)
        services.sync_catalog(m)
        self.assertEqual(m.athlete, coach.athlete)
        start = mslot(3, 10)
        book_coaching(make_family(), coach, start)
        self.assertFalse(slots.is_available(m, start, 45))
        with self.assertRaises(MentorshipError):
            mbook(self.fam, pkg(m, "intro"), start)
        later = mslot(3, 15)
        mbook(self.fam, pkg(m, "intro"), later)
        from bookings.slots import CoachCalendar
        cal = CoachCalendar(coach, later - timedelta(hours=1), later + timedelta(hours=2))
        self.assertFalse(cal.is_free(later, later + timedelta(minutes=20)))

    def test_reschedule_by_family_and_by_mentor(self):
        plan = buy(self.fam, self.mentor)
        b = call(self.fam, plan, mslot(3, 10))
        other = mbook(make_family(), pkg(self.mentor, "intro"), mslot(3, 14))
        with self.assertRaises(MentorshipError):
            services.reschedule(b, self.fam.user, other.start)
        services.reschedule(b, self.fam.user, mslot(4, 11))
        b.refresh_from_db()
        self.assertEqual(b.start, mslot(4, 11))
        self.assertTrue(slots.is_available(self.mentor, mslot(3, 10), 45))
        services.reschedule(b, self.mentor.user, mslot(5, 9))
        B.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=5), end=timezone.now() + timedelta(hours=6))
        b.refresh_from_db()
        self.assertTrue(services.cancellation_terms(b, self.fam.user)["returns_call"])  # mentor moved it: free cancel


# ---------------------------------------------------------------------------------------------- cancellations and refunds

class CancellationAndRefundTests(Base):
    def test_plan_call_cancelled_early_goes_back_late_counts_as_used(self):
        plan = buy(self.fam, self.mentor)
        b = call(self.fam, plan, mslot(3, 10))
        b, refunded = services.cancel_booking(b, self.fam.user)
        self.assertEqual((refunded, b.status, b.plan_call_used, plan.calls_left), (0, S.CANCELLED, False, 4))
        late = call(self.fam, plan, mslot(3, 10))
        B.objects.filter(pk=late.pk).update(start=timezone.now() + timedelta(hours=5), end=timezone.now() + timedelta(hours=6))
        late.refresh_from_db()
        late, _ = services.cancel_booking(late, self.fam.user)
        self.assertEqual((late.plan_call_used, plan.calls_left), (True, 3))
        mentor_cancel = call(self.fam, plan, mslot(4, 10))
        B.objects.filter(pk=mentor_cancel.pk).update(start=timezone.now() + timedelta(hours=2), end=timezone.now() + timedelta(hours=3))
        mentor_cancel.refresh_from_db()
        services.cancel_booking(mentor_cancel, self.mentor.user, reason="Injury")
        self.assertEqual(plan.calls_left, 3)  # the mentor cancelled: always returned

    def test_review_cancelled_before_submission_full_refund_from_the_mentor(self):
        b = mbook(self.fam, pkg(self.mentor, "review"))
        b, refunded = services.cancel_booking(b, self.fam.user)
        self.assertEqual(refunded, 12000)
        self.assertEqual((b.status, b.payment_status), (S.CANCELLED, PS.REFUNDED))
        self.assertEqual((b.commission_refunded_cents, b.mentor_refunded_cents, b.mentor_net_cents), (4800, 7200, 0))
        r = PaymentTransaction.objects.get(mentorship_booking=b, kind=TX.REFUND)
        self.assertEqual((r.fee_cents, r.player_cents, r.athlete), (4800, -7200, self.mentor.athlete))

    def test_owner_partial_refund_comes_from_the_mentor_less_the_platform_share(self):
        b = mbook(self.fam, pkg(self.mentor, "review"))
        self.owner_client()
        services.owner_refund(b, self.owner, 6000, "Goodwill")
        b.refresh_from_db()
        self.assertEqual((b.mentor_refunded_cents, b.commission_refunded_cents), (3600, 2400))
        self.assertEqual((b.payment_status, b.mentor_net_cents), (PS.PARTIALLY_REFUNDED, 12000 - 4800 - 378 - 3600))
        with self.assertRaises(MentorshipError):
            services.owner_refund(b, self.owner, 6001, "Too much")
        kinds = list(PaymentTransaction.objects.filter(mentorship_booking=b).order_by("pk").values_list("kind", "amount_cents"))
        self.assertEqual(kinds, [(TX.CHARGE, 12000), (TX.REFUND, 6000)])  # no payouts or reversals: direct charges

    def test_request_mode_holds_reviews_and_lets_the_mentor_answer_plan_calls(self):
        m = make_mentor(mode="request")
        b = mbook(self.fam, pkg(m, "review"))
        self.assertEqual((b.status, b.payment_status), (S.REQUESTED, PS.AUTHORIZED))
        self.assertFalse(PaymentTransaction.objects.filter(mentorship_booking=b, kind=TX.CHARGE).exists())
        services.accept_request(b, m.user)
        b.refresh_from_db()
        self.assertEqual((b.status, b.payment_status), (S.CONFIRMED, PS.PAID))
        plan = buy(self.fam, m)
        c1 = call(self.fam, plan, mslot(3, 14))
        self.assertEqual((c1.status, c1.payment_status), (S.REQUESTED, PS.NOT_REQUIRED))
        services.decline_request(c1, m.user, "Away that day")
        c1.refresh_from_db()
        self.assertEqual((c1.status, plan.calls_left), (S.DECLINED, 4))
        b3 = mbook(make_family(), pkg(m, "review"))
        B.objects.filter(pk=b3.pk).update(request_expires_at=timezone.now() - timedelta(minutes=1))
        jobs.expire_requests(timezone.now())
        b3.refresh_from_db()
        self.assertEqual((b3.status, b3.payment_status), (S.EXPIRED, PS.VOIDED))

    def test_suspending_a_mentor_cancels_calls_and_refunds_plans(self):
        plan = buy(self.fam, self.mentor)
        b = call(self.fam, plan, mslot(3, 10))
        oc = self.owner_client()
        oc.post(reverse("owner:mentor", args=[self.mentor.pk]), {"action": "suspend", "reason": "Conduct review"})
        b.refresh_from_db()
        plan.refresh_from_db()
        self.assertEqual((b.status, b.plan_call_used), (S.CANCELLED, False))
        self.assertEqual((plan.status, plan.refunded_cents), ("refunded", 19900))
        self.assertNotContains(Client().get(reverse("mentorship:marketplace")), self.mentor.display_name)
        self.assertEqual(Client().get(self.mentor.get_absolute_url()).status_code, 404)


# ---------------------------------------------------------------------------------------------- film reviews

class ReviewFlowTests(Base):
    def test_upload_submit_review_deliver_and_overdue_dispute(self):
        b = mbook(self.fam, pkg(self.mentor, "review"))
        self.assertEqual((b.status, b.start, b.due_at, b.payout_status), (S.CONFIRMED, None, None, PO.PAID))  # paid on the mentor's account at once
        fc = self.login(self.fam.user)
        url = reverse("mentorship:action", args=[b.reference, "upload"])
        fc.post(url, {"kind": "game", "title": "Fake", "file": SimpleUploadedFile("game.mp4", b"not a video at all", "video/mp4")})
        fc.post(url, {"kind": "game", "title": "Insecure", "link_url": "http://example.com/v"})
        self.assertEqual(b.submissions.count(), 0)
        fc.post(url, {"kind": "game", "title": "League game", "file": SimpleUploadedFile("game.mp4", MP4, "video/mp4")})
        fc.post(url, {"kind": "highlight", "title": "Reel", "link_url": "https://example.com/private-reel"})
        self.assertEqual(b.submissions.count(), 2)
        sub = b.submissions.exclude(file="").get()
        self.assertNotIn("game", sub.file.name)  # stored under a random name
        fc.post(reverse("mentorship:action", args=[b.reference, "submit"]))
        b.refresh_from_db()
        self.assertEqual(b.status, S.SUBMITTED)
        self.assertAlmostEqual((b.due_at - b.submitted_at).total_seconds(), 5 * 86400, delta=5)
        services.start_review(b, self.mentor.user)
        b.refresh_from_db()
        self.assertFalse(services.cancellation_terms(b, self.fam.user)["allowed"])  # can't cancel once started
        self.assertFalse(services.can_dispute(b))
        B.objects.filter(pk=b.pk).update(due_at=timezone.now() - timedelta(hours=1))
        b.refresh_from_db()
        self.assertTrue(services.can_dispute(b))  # overdue
        services.save_feedback(b, self.mentor.user, MentorFeedback(summary="Solid game"), deliver=True)
        b.refresh_from_db()
        self.assertEqual(b.status, S.COMPLETED)

    def test_upload_size_and_type_limits(self):
        big = SimpleUploadedFile("big.mp4", MP4, "video/mp4")
        big.size = 300 * 1024 * 1024
        with self.assertRaises(ValidationError):
            uploads.validate_video(big, 250)
        with self.assertRaises(ValidationError):
            uploads.validate_video(SimpleUploadedFile("clip.exe", MP4), 250)
        with self.assertRaises(ValidationError):
            uploads.validate_credential(SimpleUploadedFile("id.pdf", png_bytes()))
        self.assertTrue(uploads.validate_credential(SimpleUploadedFile("id.png", png_bytes())).name.endswith(".png"))

    def test_problem_reports_refund_reviews_or_return_plan_calls(self):
        b = mbook(self.fam, pkg(self.mentor, "review"))
        B.objects.filter(pk=b.pk).update(status=S.COMPLETED, completed_at=timezone.now(), issue_window_ends_at=timezone.now() + timedelta(hours=24))
        b.refresh_from_db()
        services.open_dispute(b, self.fam.user, "The review was two lines long.")
        self.owner_client()
        services.resolve_dispute(b, self.owner, 2000, "Partial refund.")
        b.refresh_from_db()
        self.assertEqual((b.refunded_cents, b.commission_refunded_cents, b.mentor_refunded_cents), (2000, 800, 1200))

        plan = buy(self.fam, self.mentor)
        c = to_past(call(self.fam, plan, mslot(3, 10)))
        services.mark_complete(c, self.mentor.user)
        services.open_dispute(c, self.fam.user, "The mentor joined 30 minutes late.")
        self.assertEqual(plan.calls_left, 3)
        services.resolve_dispute(c, self.owner, 0, "Call returned.", return_call=True)
        self.assertEqual(plan.calls_left, 4)
        self.assertFalse(PaymentTransaction.objects.filter(mentor_plan=plan, kind=TX.REFUND).exists())


# ---------------------------------------------------------------------------------------------- reviews

class MentorReviewTests(Base):
    def test_reviews_only_after_completion_once(self):
        b = call(self.fam, buy(self.fam, self.mentor), mslot(3, 10))
        fc = self.login(self.fam.user)
        fc.post(reverse("mentorship:action", args=[b.reference, "review"]), {"rating": 1, "text": "Trying to review too early here."})
        self.assertFalse(MentorReview.objects.exists())
        to_past(b)
        services.mark_complete(b, self.mentor.user)
        fc.post(reverse("mentorship:action", args=[b.reference, "review"]), {"rating": 4, "text": "Helpful and well organized session."})
        fc.post(reverse("mentorship:action", args=[b.reference, "review"]), {"rating": 1, "text": "Second review should be refused."})
        self.assertEqual(list(MentorReview.objects.values_list("rating", flat=True)), [4])
        other = make_family()
        self.assertFalse(services.can_review(b, other.user))


# ---------------------------------------------------------------------------------------------- authorization

class AuthorizationTests(Base):
    def setUp(self):
        super().setUp()
        self.b = mbook(self.fam, pkg(self.mentor, "review"))
        self.sub = VideoSubmission.objects.create(booking=self.b, uploaded_by=self.fam.user, title="Game",
                                                  file=SimpleUploadedFile("x.mp4", MP4, "video/mp4"))
        self.stranger_family = make_family()
        self.other_mentor = make_mentor(first="Other")

    def test_footage_and_bookings_are_private(self):
        file_url = reverse("mentorship:submission_file", args=[self.sub.pk])
        self.assertEqual(self.login(self.fam.user).get(file_url).status_code, 200)
        self.assertEqual(self.login(self.mentor.user).get(file_url).status_code, 200)
        for u in (self.stranger_family.user, self.other_mentor.user):
            c = self.login(u)
            self.assertEqual(c.get(file_url).status_code, 404)
            self.assertEqual(c.get(self.b.get_absolute_url()).status_code, 404)
            self.assertEqual(c.post(reverse("mentorship:action", args=[self.b.reference, "cancel"])).status_code, 404)
        self.assertEqual(Client().get(file_url).status_code, 302)  # to login
        r = self.login(self.fam.user).get(file_url)
        self.assertEqual(r["Cache-Control"], "private, no-store")
        self.assertIn("sandbox", r["Content-Security-Policy"])

    def test_draft_feedback_is_hidden_from_the_family(self):
        services.submit_for_review(self.b, self.fam.user)
        fb = MentorFeedback(summary="Draft notes only the mentor sees",
                            attachment=SimpleUploadedFile("notes.pdf", b"%PDF-1.4 test", "application/pdf"))
        services.save_feedback(self.b, self.mentor.user, fb, deliver=False)
        fc = self.login(self.fam.user)
        self.assertNotContains(fc.get(self.b.get_absolute_url()), "Draft notes only")
        self.assertEqual(fc.get(reverse("mentorship:feedback_file", args=[fb.pk])).status_code, 404)
        self.assertEqual(self.login(self.mentor.user).get(reverse("mentorship:feedback_file", args=[fb.pk])).status_code, 200)

    def test_roles_cannot_take_each_others_actions(self):
        fc = self.login(self.fam.user)
        self.assertEqual(fc.post(reverse("mentorship:action", args=[self.b.reference, "start-review"])).status_code, 403)
        self.assertEqual(fc.get(reverse("mentorship:mentor_home")).status_code, 403)
        mc = self.login(self.mentor.user)
        self.assertEqual(mc.post(reverse("mentorship:action", args=[self.b.reference, "submit"])).status_code, 403)
        self.assertEqual(mc.get(reverse("mentorship:my")).status_code, 403)
        other_pkg = pkg(self.other_mentor, "review")
        self.assertEqual(mc.get(reverse("mentorship:mentor_package", args=[other_pkg.pk])).status_code, 404)
        self.assertEqual(mc.post(reverse("mentorship:mentor_package_toggle", args=[other_pkg.pk])).status_code, 404)

    def test_mentors_cannot_change_the_commission(self):
        mc = self.login(self.mentor.user)
        r = mc.post(reverse("owner:mentorship"), {"mentor_commission_pct": "1"})
        self.assertIn(r.status_code, (302, 403))
        self.assertEqual(SiteSettings.get().mentor_commission_pct, Decimal("40.00"))
        self.assertEqual(mc.get(reverse("owner:mentorship_bookings")).status_code, 403)

    def test_owner_needs_second_step_for_mentorship_admin_and_bookings(self):
        owner = User.objects.create_superuser(email="o2@example.com", password=PASSWORD, totp_secret=pyotp.random_base32(), totp_confirmed=True)
        c = Client()
        c.post(reverse("accounts:login"), {"email": owner.email, "password": PASSWORD})
        self.assertEqual(c.get(reverse("owner:mentorship")).status_code, 302)
        self.assertEqual(c.get(self.b.get_absolute_url()).status_code, 404)
        self.assertEqual(self.owner_client().get(self.b.get_absolute_url()).status_code, 200)

    def test_pending_mentors_are_not_bookable(self):
        MentorProfile.objects.filter(pk=self.mentor.pk).update(status="pending")
        with self.assertRaises(MentorshipError):
            mbook(self.stranger_family, pkg(self.mentor, "intro"), mslot(3, 10))
        with self.assertRaises(MentorshipError):
            buy(self.stranger_family, self.mentor)
        self.assertEqual(self.login(self.stranger_family.user).get(reverse("mentorship:book", args=[pkg(self.mentor, "plan4").pk])).status_code, 404)

    def test_mentor_messages_stay_masked_until_booked(self):
        c = self.login(self.stranger_family.user)
        r = c.get(reverse("messaging:start_mentor", args=[self.mentor.url_key]))
        self.assertEqual(r.status_code, 302)
        from messaging.models import Thread
        t = Thread.objects.get(family=self.stranger_family, mentor=self.mentor)
        self.assertFalse(t.has_confirmed_booking)
        self.assertEqual(self.login(self.mentor.user).get(reverse("messaging:thread", args=[t.pk])).status_code, 200)
        self.assertIn(self.login(self.other_mentor.user).get(reverse("messaging:thread", args=[t.pk])).status_code, (403, 404))


# ---------------------------------------------------------------------------------------------- jobs

class JobTests(Base):
    def test_reminders_once_auto_complete_and_run_all_hook(self):
        b = call(self.fam, buy(self.fam, self.mentor), mslot(3, 10))
        B.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=10), end=timezone.now() + timedelta(hours=11))
        self.assertEqual(jobs.send_reminders(timezone.now()), 1)
        self.assertEqual(jobs.send_reminders(timezone.now()), 0)
        to_past(b, hours_ago=self.site.auto_complete_hours + 1)
        from bookings.jobs import run_all
        results = run_all(timezone.now())
        self.assertEqual(results["mentorship_auto_completed"], 1)
        b.refresh_from_db()
        self.assertEqual(b.status, S.COMPLETED)


# ---------------------------------------------------------------------------------------------- Our Story and pages

class OurStoryTests(Base):
    def test_page_comes_from_the_database_with_the_exact_copy(self):
        r = Client().get(reverse("core:our_story"))
        self.assertContains(r, "CREATING OPPORTUNITIES. DEVELOPING PLAYERS. CHANGING THE GAME.")
        self.assertContains(r, "Our mission is to bridge that gap.")
        self.assertContains(r, "We do not promise or guarantee")
        self.assertContains(r, "[Founder name]")  # placeholders, never invented people
        self.assertEqual(Client().get("/about/").status_code, 301)

    def test_owner_edits_sections_and_manages_founders(self):
        oc = self.owner_client()
        s = StorySection.objects.get(page="story", key="mission")
        data = {"nav_label": s.nav_label, "eyebrow": s.eyebrow, "headline": "A NEW HEADLINE", "subheadline": "", "body": s.body,
                "note": "", "is_published": "on", "order": s.order, "items-TOTAL_FORMS": 0, "items-INITIAL_FORMS": 0,
                "items-MIN_NUM_FORMS": 0, "items-MAX_NUM_FORMS": 1000}
        self.assertEqual(oc.post(reverse("owner:story_section", args=[s.pk]), data).status_code, 302)
        self.assertContains(Client().get(reverse("core:our_story")), "A NEW HEADLINE")

        r = oc.post(reverse("owner:founder_new"), {"name": "Real Founder", "role_title": "Co-founder", "bio": "Real bio.", "order": 3, "is_published": "on"})
        self.assertEqual(r.status_code, 302)
        real = Founder.objects.get(name="Real Founder")
        self.assertContains(Client().get(reverse("core:home")), "Real Founder")  # published, not a placeholder
        self.assertNotContains(Client().get(reverse("core:home")), "[Founder name]")
        oc.post(reverse("owner:story"), {"action": "founder-up", "pk": real.pk})
        self.assertEqual(list(Founder.objects.values_list("name", flat=True))[1], "Real Founder")
        oc.post(reverse("owner:story"), {"action": "founder-publish", "pk": real.pk})
        self.assertNotContains(Client().get(reverse("core:our_story")), "Real Founder")
        oc.post(reverse("owner:founder", args=[real.pk]), {"action": "delete"})
        self.assertFalse(Founder.objects.filter(pk=real.pk).exists())

    def test_pathway_disclaimer_shows_wherever_pathway_advice_is_sold(self):
        pathway = MentorshipCategory.objects.get(slug="college-pathway")
        self.assertIn("not a guarantee of recruitment", pathway.disclaimer.lower())
        p = MentorPackage.objects.create(mentor=self.mentor, kind="specialized", title="Recruiting Film Review", description="d", format="async",
                                         turnaround_days=5, price_cents=9000, category=pathway)
        self.assertContains(Client().get(self.mentor.get_absolute_url()), pathway.disclaimer[:40])
        self.assertContains(self.login(self.fam.user).get(reverse("mentorship:book", args=[p.pk])), pathway.disclaimer[:40])

    def test_public_pages_render(self):
        for name in ("mentorship:landing", "mentorship:marketplace", "mentorship:apply", "core:our_story", "core:home"):
            self.assertEqual(Client().get(reverse(name)).status_code, 200, name)
        r = Client().get(reverse("mentorship:marketplace") + "?division=ncaa_d1&max_price=150&sort=price_low")
        self.assertContains(r, self.mentor.display_name)
        r = Client().get(reverse("mentorship:marketplace") + "?division=ncaa_d3")
        self.assertNotContains(r, self.mentor.display_name)
