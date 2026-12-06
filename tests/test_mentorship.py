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
    ActionItem, MentorAvailabilityRule, MentorFeedback, MentorPackage, MentorProfile, MentorReview, MentorshipBooking,
    MentorshipCategory, VideoSubmission,
)
from mentorship.services import MentorshipError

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


def make_mentor(first="Kayla", tz="America/New_York", mode="instant", p30=4000, p60=7000, review_price=12000, policy="standard", **extra):
    i = next(_n)
    u = User.objects.create_user(email=f"mentor{i}@example.com", password=PASSWORD, role=User.Role.MENTOR, first_name=first,
                                 last_name=f"Mentor{i}", email_verified=True, timezone=tz)
    accept_all(u)
    fields = dict(user=u, status=MentorProfile.Status.APPROVED, college="Georgetown University", division="ncaa_d1", team="Georgetown",
                  position="CM", grad_year=2027, bio="b" * 100, credentials_verified=True, bg_status="clear", timezone=tz,
                  booking_mode=mode, cancellation_policy=policy, meeting_link="https://meet.example.com/room", min_notice_hours=24,
                  buffer_minutes=15, stripe_account_id="acct_test_m", payouts_enabled=True)
    fields.update(extra)
    m = MentorProfile.objects.create(**fields)
    m.categories.set(MentorshipCategory.objects.filter(slug__in=["in-game-breakdown", "college-pathway"]))
    MentorPackage.objects.create(mentor=m, kind="live_30", title="30-Minute Session", description="d", format="live", duration_minutes=30, price_cents=p30)
    MentorPackage.objects.create(mentor=m, kind="live_60", title="60-Minute Session", description="d", format="live", duration_minutes=60, price_cents=p60)
    MentorPackage.objects.create(mentor=m, kind="specialized", title="Full-Game Film Analysis", description="d", format="async",
                                 turnaround_days=5, accepts_footage=True, price_cents=review_price,
                                 category=MentorshipCategory.objects.get(slug="in-game-breakdown"))
    for wd in range(7):
        MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(8), end_time=time(21))
    services.refresh_stats(m)
    return m


def pkg(m, kind):
    if kind == "review":
        return m.packages.get(format="async")
    return m.packages.get(kind=kind)


def mslot(days=3, hour=10, tz="America/New_York"):
    d = timezone.localdate() + timedelta(days=days)
    return datetime.combine(d, time(hour), tzinfo=ZoneInfo(tz))


def mbook(fam, package, start=None, number="4242424242424242", key=None, **kw):
    return services.create_booking(family=fam, player=fam.players.first(), package=package, card=card(number), actor=fam.user,
                                   start=start, idempotency_key=key, **kw)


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
    def test_apply_approve_publish_book_pay_meet_feedback_review_payout_and_admin_revenue(self):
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
        self.assertTrue(m.credentials.exists())
        self.assertEqual(Client().get(m.get_absolute_url()).status_code, 404)  # not public yet

        # 2. The mentor sets up packages, hours and their meeting room while waiting
        mc = Client()
        mc.force_login(m.user)
        r = mc.post(reverse("mentorship:mentor_package_new"), {"kind": "live_60", "title": "60-Minute Mentorship Session", "description": "Long call",
                                                                "format": "live", "duration_minutes": 60, "price": "70", "is_active": "on"})
        self.assertRedirects(r, reverse("mentorship:mentor_services"), fetch_redirect_response=False)
        package = m.packages.get(kind="live_60")
        self.assertEqual(package.price_cents, 7000)
        for wd in range(7):
            mc.post(reverse("mentorship:mentor_calendar"), {"form": "rule", "weekday": wd, "start_time": "08:00", "end_time": "21:00"})
        mc.post(reverse("mentorship:mentor_calendar"), {"form": "settings", "timezone": "America/New_York", "booking_mode": "instant",
                                                        "min_notice_hours": 24, "buffer_minutes": 15, "cancellation_policy": "standard",
                                                        "meeting_link": "https://meet.example.com/jordan"})
        mc.post(reverse("mentorship:mentor_connect"))
        m.refresh_from_db()
        self.assertEqual((m.availability_rules.count(), m.meeting_link, m.can_be_paid), (7, "https://meet.example.com/jordan", True))

        # 3. The owner can't approve before verification, then approves
        oc = self.owner_client()
        oc.post(reverse("owner:mentor", args=[m.pk]), {"action": "approve"})
        m.refresh_from_db()
        self.assertEqual(m.status, "pending")
        MentorProfile.objects.filter(pk=m.pk).update(credentials_verified=True, bg_status="clear")
        oc.post(reverse("owner:mentor", args=[m.pk]), {"action": "approve"})
        m.refresh_from_db()
        self.assertEqual(m.status, "approved")
        self.assertContains(Client().get(reverse("mentorship:marketplace")), m.display_name)

        # 4. A family books and pays through the web flow; the price always comes from the server
        fc = self.login(self.fam.user)
        start = mslot(3, 10)
        self.assertEqual(fc.get(reverse("mentorship:book", args=[package.pk])).status_code, 200)
        form = {"start": start.isoformat(), "player": self.fam.players.first().pk, "accept_policy": "1", "card_number": "4242 4242 4242 4242",
                "card_exp": "12/30", "card_cvc": "123", "idem": "same-form-token", "goals": "Defending 1v1",
                "price": "1", "price_cents": "100", "amount": "1"}
        r = fc.post(reverse("mentorship:book", args=[package.pk]), form)
        b = B.objects.get()
        self.assertRedirects(r, b.get_absolute_url(), fetch_redirect_response=False)
        fc.post(reverse("mentorship:book", args=[package.pk]), form)  # double submit: same booking, one charge
        self.assertEqual(B.objects.count(), 1)
        self.assertEqual((b.status, b.payment_status, b.price_cents), (S.CONFIRMED, PS.PAID, 7000))
        self.assertEqual((b.commission_pct, b.commission_cents, b.mentor_earnings_cents), (Decimal("30.00"), 2100, 4900))
        self.assertEqual(b.processing_fee_cents, 233)  # 2.9% + 30c, recorded apart from the commission
        charge = PaymentTransaction.objects.get(mentorship_booking=b, kind=TX.CHARGE)
        self.assertEqual((charge.amount_cents, charge.fee_cents, charge.processing_fee_cents), (7000, 2100, 233))
        self.assertEqual(b.meeting_url, "https://meet.example.com/jordan")
        self.assertContains(fc.get(b.get_absolute_url()), "https://meet.example.com/jordan")
        self.assertNotContains(Client().get(m.get_absolute_url()), "meet.example.com")  # never on the public profile

        # 5. The session happens; the mentor completes it and delivers feedback
        to_past(b)
        mc.post(reverse("mentorship:action", args=[b.reference, "complete"]))
        b.refresh_from_db()
        self.assertEqual((b.status, b.payout_status), (S.COMPLETED, PO.PENDING))
        r = mc.post(reverse("mentorship:feedback_edit", args=[b.reference]), {
            "summary": "Great awareness. Work on your body shape.", "strengths": "Reading the game", "improvements": "Scanning",
            "timestamps": "12:30 Good scan before receiving", "recommendations": "Wall passes 3x a week\nWatch one pro game a week", "deliver": "1"})
        self.assertEqual(r.status_code, 302)
        fb = MentorFeedback.objects.get(booking=b)
        self.assertIsNotNone(fb.delivered_at)
        self.assertEqual(fb.timestamp_list, [("12:30", "Good scan before receiving")])
        page = fc.get(b.get_absolute_url())
        self.assertContains(page, "Great awareness")
        fc.post(reverse("mentorship:action", args=[b.reference, "save"]), {"text": "Wall passes 3x a week"})
        fc.post(reverse("mentorship:action", args=[b.reference, "save"]), {"text": "Anything I like"})
        self.assertEqual(list(ActionItem.objects.filter(family=self.fam).values_list("text", flat=True)), ["Wall passes 3x a week"])

        # 6. Review, payout after the hold, and the numbers in both dashboards
        fc.post(reverse("mentorship:action", args=[b.reference, "review"]), {"rating": 5, "communication": 5, "text": "Clear, kind and very specific advice."})
        m.refresh_from_db()
        self.assertEqual((m.rating_count, m.rating_avg, m.sessions_completed), (1, Decimal("5.00"), 1))
        self.assertEqual(jobs.release_payouts(timezone.now()), 0)  # still inside the hold
        B.objects.filter(pk=b.pk).update(payout_hold_until=timezone.now() - timedelta(minutes=1))
        self.assertEqual(jobs.release_payouts(timezone.now()), 1)
        self.assertEqual(jobs.release_payouts(timezone.now()), 0)  # never twice
        b.refresh_from_db()
        self.assertEqual((b.payout_status, b.paid_out_cents), (PO.PAID, 4900))
        self.assertEqual(PaymentTransaction.objects.filter(mentorship_booking=b, kind=TX.TRANSFER).count(), 1)
        self.assertContains(mc.get(reverse("mentorship:mentor_earnings")), "$49")
        overview = oc.get(reverse("owner:mentorship"))
        self.assertEqual(overview.context["total"]["commission"], 2100)
        self.assertEqual(overview.context["total"]["fees"], 233)
        self.assertEqual(overview.context["total"]["platform_net"], 2100 - 233)
        self.assertEqual(overview.context["total"]["payouts"], 4900)


# ---------------------------------------------------------------------------------------------- money

class PricingTests(Base):
    def test_split_rounds_half_up_and_always_adds_up(self):
        self.assertEqual(pricing.split(10000, Decimal(30)), (3000, 7000))
        self.assertEqual(pricing.split(999, Decimal(25)), (250, 749))  # 249.75 rounds up
        self.assertEqual(pricing.split(3333, Decimal("27.5")), (917, 2416))
        for price in (1, 99, 1234, 5555, 99999):
            c, e = pricing.split(price, Decimal(30))
            self.assertEqual(c + e, price)

    def test_commission_limited_to_25_30_and_applies_only_to_new_bookings(self):
        for bad in ("24.99", "30.01"):
            f = CommissionForm({"mentor_commission_pct": bad, "processing_fee_pct": "2.9", "processing_fee_fixed_cents": 30,
                                "mentor_min_price_dollars": 10, "mentor_max_price_dollars": 1000, "mentor_request_expiry_hours": 24,
                                "mentor_upload_max_mb": 250}, instance=self.site)
            self.assertFalse(f.is_valid())
        b1 = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        SiteSettings.objects.filter(pk=self.site.pk).update(mentor_commission_pct=Decimal(25))
        b2 = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 14))
        b1.refresh_from_db()
        self.assertEqual((b1.commission_cents, b2.commission_cents, b2.mentor_earnings_cents), (2100, 1750, 5250))

    def test_mentor_price_must_be_within_owner_bounds(self):
        c = self.login(self.mentor.user)
        for price in ("5", "5000"):
            r = c.post(reverse("mentorship:mentor_package_new"), {"kind": "specialized", "title": "X", "description": "d", "format": "live",
                                                                 "duration_minutes": 45, "price": price, "is_active": "on"})
            self.assertEqual(r.status_code, 200)
        self.assertFalse(self.mentor.packages.filter(title="X").exists())


class PaymentTests(Base):
    def test_declined_card_books_nothing_and_frees_the_slot(self):
        start = mslot(3, 10)
        with self.assertRaises(MentorshipError):
            mbook(self.fam, pkg(self.mentor, "live_60"), start, number="4000000000000002", key="k1")
        b = B.objects.get()
        self.assertEqual((b.status, b.payment_status), (S.PAYMENT_FAILED, PS.FAILED))
        self.assertFalse(PaymentTransaction.objects.filter(kind=TX.CHARGE).exists())
        with self.assertRaises(MentorshipError):  # resubmitting the failed form never returns a "paid" booking
            mbook(self.fam, pkg(self.mentor, "live_60"), start, key="k1")
        ok = mbook(self.fam, pkg(self.mentor, "live_60"), start, key="k2")
        self.assertEqual(ok.status, S.CONFIRMED)

    def test_web_flow_shows_decline_and_lets_family_retry(self):
        c = self.login(self.fam.user)
        data = {"start": mslot(3, 10).isoformat(), "player": self.fam.players.first().pk, "accept_policy": "1",
                "card_number": "4000 0000 0000 0002", "card_exp": "12/30", "card_cvc": "123", "idem": "tok-1"}
        r = c.post(reverse("mentorship:book", args=[pkg(self.mentor, "live_60").pk]), data)
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(r.context["idem"], "tok-1")  # a fresh key for the retry
        data.update(card_number="4242 4242 4242 4242", idem=r.context["idem"])
        r = c.post(reverse("mentorship:book", args=[pkg(self.mentor, "live_60").pk]), data)
        self.assertEqual(B.objects.filter(status=S.CONFIRMED).count(), 1)

    def test_confirm_payment_is_idempotent_and_late_payments_are_returned(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        services.confirm_payment(b, b.payment_ref, "4242")
        self.assertEqual(PaymentTransaction.objects.filter(mentorship_booking=b, kind=TX.CHARGE).count(), 1)
        late = B.objects.create(family=self.fam, player=self.fam.players.first(), booked_by=self.fam.user, mentor=self.mentor,
                                package=pkg(self.mentor, "live_30"), title="x", format="live", duration_minutes=30, start=mslot(4, 10),
                                end=mslot(4, 10) + timedelta(minutes=30), status=S.EXPIRED, price_cents=4000, commission_pct=30,
                                commission_cents=1200, mentor_earnings_cents=2800)
        services.confirm_payment(late, "ch_late", "4242")
        late.refresh_from_db()
        self.assertEqual((late.status, late.payment_status), (S.EXPIRED, PS.UNPAID))
        self.assertTrue(late.events.filter(kind="late_payment_returned").exists())

    def test_unpaid_bookings_expire_and_release_the_slot(self):
        start = mslot(3, 10)
        b = B.objects.create(family=self.fam, player=self.fam.players.first(), booked_by=self.fam.user, mentor=self.mentor,
                             package=pkg(self.mentor, "live_60"), title="x", format="live", duration_minutes=60, start=start,
                             end=start + timedelta(hours=1), status=S.PENDING_PAYMENT, payment_expires_at=timezone.now() + timedelta(minutes=15),
                             price_cents=7000, commission_pct=30, commission_cents=2100, mentor_earnings_cents=4900)
        self.assertFalse(slots.is_available(self.mentor, start, 60))  # held while the family pays
        self.assertEqual(jobs.expire_unpaid(timezone.now()), 0)
        self.assertEqual(jobs.expire_unpaid(timezone.now() + timedelta(minutes=16)), 1)
        self.assertTrue(slots.is_available(self.mentor, start, 60))
        b.refresh_from_db()
        self.assertEqual((b.status, b.payment_status), (S.PAYMENT_FAILED, PS.FAILED))


# ---------------------------------------------------------------------------------------------- scheduling

class SchedulingTests(Base):
    def test_double_booking_is_refused_with_three_alternatives(self):
        start = mslot(3, 10)
        mbook(self.fam, pkg(self.mentor, "live_60"), start)
        other = make_family()
        with self.assertRaises(MentorshipError) as e:
            mbook(other, pkg(self.mentor, "live_30"), start + timedelta(minutes=30))  # overlaps
        self.assertEqual(len(e.exception.alternatives), 3)
        with self.assertRaises(MentorshipError):  # inside the 15-minute buffer
            mbook(other, pkg(self.mentor, "live_30"), start + timedelta(minutes=65))
        self.assertEqual(mbook(other, pkg(self.mentor, "live_30"), start + timedelta(minutes=75)).status, S.CONFIRMED)

    def test_minimum_notice_blocked_dates_and_hours_are_enforced(self):
        with self.assertRaises(MentorshipError):
            mbook(self.fam, pkg(self.mentor, "live_30"), timezone.now() + timedelta(hours=3))
        with self.assertRaises(MentorshipError):  # outside weekly hours (22:00)
            mbook(self.fam, pkg(self.mentor, "live_30"), mslot(3, 22))
        self.mentor.blocked_dates.create(date=mslot(4, 10).date())
        with self.assertRaises(MentorshipError):
            mbook(self.fam, pkg(self.mentor, "live_30"), mslot(4, 10))

    def test_time_zones_mentor_in_pacific_family_in_eastern(self):
        west = make_mentor(first="Sofia", tz="America/Los_Angeles")
        west.availability_rules.all().delete()
        for wd in range(7):
            MentorAvailabilityRule.objects.create(mentor=west, weekday=wd, start_time=time(9), end_time=time(10))
        days = slots.slots_by_day(west, 60, "America/New_York", days=7)
        first = next(iter(days.values()))[0]
        self.assertEqual((first.hour, first.minute, str(first.tzinfo)), (12, 0, "America/New_York"))  # 9am PT = 12pm ET
        b = mbook(self.fam, pkg(west, "live_60"), first)
        self.assertEqual(b.start.astimezone(ZoneInfo("America/Los_Angeles")).hour, 9)
        self.assertIn("12:00 PM ET", services.family_when(b))
        self.assertIn("9:00 AM PT", services.mentor_when(b))

    def test_coach_who_is_also_a_mentor_has_one_calendar(self):
        coach = make_coach()
        m = MentorProfile.objects.create(user=coach.user, status="approved", college="GMU", division="ncaa_d1", team="GMU", position="CM",
                                         grad_year=2026, bio="b" * 90, credentials_verified=True, bg_status="clear", min_notice_hours=24)
        MentorPackage.objects.create(mentor=m, kind="live_60", title="60", description="d", format="live", duration_minutes=60, price_cents=5000)
        for wd in range(7):
            MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(8), end_time=time(21))
        start = mslot(3, 10)
        book_coaching(make_family(), coach, start)
        self.assertFalse(slots.is_available(m, start, 60))
        with self.assertRaises(MentorshipError):
            mbook(self.fam, m.packages.get(), start)
        later = mslot(3, 15)
        mbook(self.fam, m.packages.get(), later)
        from bookings.slots import CoachCalendar
        cal = CoachCalendar(coach, later - timedelta(hours=1), later + timedelta(hours=2))
        self.assertFalse(cal.is_free(later, later + timedelta(hours=1)))

    def test_reschedule_by_family_and_by_mentor(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        other = mbook(make_family(), pkg(self.mentor, "live_60"), mslot(3, 14))
        with self.assertRaises(MentorshipError):
            services.reschedule(b, self.fam.user, other.start)
        services.reschedule(b, self.fam.user, mslot(4, 11))
        b.refresh_from_db()
        self.assertEqual(b.start, mslot(4, 11))
        self.assertTrue(slots.is_available(self.mentor, mslot(3, 10), 60))
        services.reschedule(b, self.mentor.user, mslot(5, 9))
        terms = services.cancellation_terms(b, self.fam.user)
        self.assertEqual(terms["refund_cents"], 7000)  # mentor moved it: full refund within 24 hours


# ---------------------------------------------------------------------------------------------- cancellations and refunds

class CancellationAndRefundTests(Base):
    def test_family_cancels_early_full_refund_split_back(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        b, refunded = services.cancel_booking(b, self.fam.user)
        self.assertEqual(refunded, 7000)
        self.assertEqual((b.status, b.payment_status, b.payout_status), (S.CANCELLED, PS.REFUNDED, PO.NONE))
        self.assertEqual((b.commission_refunded_cents, b.mentor_refunded_cents, b.mentor_net_cents), (2100, 4900, 0))

    def test_family_cancels_late_no_refund_and_mentor_keeps_earnings(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        B.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=5), end=timezone.now() + timedelta(hours=6))
        b.refresh_from_db()
        b, refunded = services.cancel_booking(b, self.fam.user)
        self.assertEqual((refunded, b.payout_status, b.mentor_net_cents), (0, PO.PENDING, 4900))

    def test_firm_policy_refunds_half_between_24_and_48_hours(self):
        m = make_mentor(policy="firm")
        b = mbook(self.fam, pkg(m, "live_60"), mslot(3, 10))
        B.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=30), end=timezone.now() + timedelta(hours=31))
        b.refresh_from_db()
        _, refunded = services.cancel_booking(b, self.fam.user)
        self.assertEqual(refunded, 3500)

    def test_mentor_cancels_family_always_refunded(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        B.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=2), end=timezone.now() + timedelta(hours=3))
        b.refresh_from_db()
        _, refunded = services.cancel_booking(b, self.mentor.user, reason="Injury")
        self.assertEqual(refunded, 7000)

    def test_partial_refund_after_payout_reverses_the_mentor_share(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        to_past(b)
        services.mark_complete(b, self.mentor.user)
        B.objects.filter(pk=b.pk).update(payout_hold_until=timezone.now() - timedelta(minutes=1))
        self.assertTrue(services.pay_mentor(b))
        self.owner_client()
        b.refresh_from_db()
        services.owner_refund(b, self.owner, 4000, "Goodwill")
        b.refresh_from_db()
        self.assertEqual((b.mentor_refunded_cents, b.commission_refunded_cents, b.payout_reversed_cents), (2800, 1200, 2800))
        self.assertEqual((b.payment_status, b.mentor_net_cents), (PS.PARTIALLY_REFUNDED, 2100))
        with self.assertRaises(MentorshipError):
            services.owner_refund(b, self.owner, 3001, "Too much")
        kinds = list(PaymentTransaction.objects.filter(mentorship_booking=b).order_by("pk").values_list("kind", "amount_cents"))
        self.assertEqual(kinds, [(TX.CHARGE, 7000), (TX.TRANSFER, 4900), (TX.REFUND, 4000), (TX.TRANSFER_REVERSAL, 2800)])

    def test_request_mode_hold_accept_decline_and_expiry(self):
        m = make_mentor(mode="request")
        b = mbook(self.fam, pkg(m, "live_60"), mslot(3, 10))
        self.assertEqual((b.status, b.payment_status), (S.REQUESTED, PS.AUTHORIZED))
        self.assertFalse(PaymentTransaction.objects.filter(mentorship_booking=b, kind=TX.CHARGE).exists())
        services.accept_request(b, m.user)
        b.refresh_from_db()
        self.assertEqual((b.status, b.payment_status), (S.CONFIRMED, PS.PAID))
        b2 = mbook(self.fam, pkg(m, "live_60"), mslot(3, 14))
        services.decline_request(b2, m.user, "Away that day")
        b2.refresh_from_db()
        self.assertEqual((b2.status, b2.payment_status), (S.DECLINED, PS.VOIDED))
        b3 = mbook(self.fam, pkg(m, "live_60"), mslot(4, 14))
        B.objects.filter(pk=b3.pk).update(request_expires_at=timezone.now() - timedelta(minutes=1))
        jobs.expire_requests(timezone.now())
        b3.refresh_from_db()
        self.assertEqual((b3.status, b3.payment_status), (S.EXPIRED, PS.VOIDED))

    def test_suspending_a_mentor_refunds_active_bookings_and_hides_them(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        oc = self.owner_client()
        oc.post(reverse("owner:mentor", args=[self.mentor.pk]), {"action": "suspend", "reason": "Conduct review"})
        b.refresh_from_db()
        self.assertEqual((b.status, b.refunded_cents), (S.CANCELLED, 7000))
        self.assertNotContains(Client().get(reverse("mentorship:marketplace")), self.mentor.display_name)
        self.assertEqual(Client().get(self.mentor.get_absolute_url()).status_code, 404)


# ---------------------------------------------------------------------------------------------- film reviews

class ReviewFlowTests(Base):
    def test_upload_submit_review_deliver_and_overdue_dispute(self):
        b = mbook(self.fam, pkg(self.mentor, "review"))
        self.assertEqual((b.status, b.start, b.due_at), (S.CONFIRMED, None, None))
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
        self.assertEqual((b.status, b.payout_status), (S.COMPLETED, PO.PENDING))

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

    def test_dispute_pauses_payout_until_resolved(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
        to_past(b)
        services.mark_complete(b, self.mentor.user)
        services.open_dispute(b, self.fam.user, "The mentor joined 30 minutes late.")
        b.refresh_from_db()
        self.assertEqual(b.payout_status, PO.ON_HOLD)
        B.objects.filter(pk=b.pk).update(payout_hold_until=timezone.now() - timedelta(minutes=1))
        self.assertEqual(jobs.release_payouts(timezone.now()), 0)
        self.owner_client()
        services.resolve_dispute(b, self.owner, 2000, "Partial refund for the late start.")
        self.assertEqual(jobs.release_payouts(timezone.now()), 1)
        b.refresh_from_db()
        self.assertEqual((b.paid_out_cents, b.refunded_cents), (4900 - 1400, 2000))


# ---------------------------------------------------------------------------------------------- reviews

class MentorReviewTests(Base):
    def test_reviews_only_after_completion_once(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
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
        other_pkg = pkg(self.other_mentor, "live_30")
        self.assertEqual(mc.get(reverse("mentorship:mentor_package", args=[other_pkg.pk])).status_code, 404)
        self.assertEqual(mc.post(reverse("mentorship:mentor_package_toggle", args=[other_pkg.pk])).status_code, 404)

    def test_mentors_cannot_change_the_commission(self):
        mc = self.login(self.mentor.user)
        r = mc.post(reverse("owner:mentorship"), {"mentor_commission_pct": "1"})
        self.assertIn(r.status_code, (302, 403))
        self.assertEqual(SiteSettings.get().mentor_commission_pct, Decimal("30.00"))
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
            mbook(self.stranger_family, pkg(self.mentor, "live_60"), mslot(3, 10))
        self.assertEqual(self.login(self.stranger_family.user).get(reverse("mentorship:book", args=[pkg(self.mentor, "live_60").pk])).status_code, 404)

    def test_mentor_messages_stay_masked_until_booked(self):
        c = self.login(self.stranger_family.user)
        r = c.get(reverse("messaging:start_mentor", args=[self.mentor.slug]))
        self.assertEqual(r.status_code, 302)
        from messaging.models import Thread
        t = Thread.objects.get(family=self.stranger_family, mentor=self.mentor)
        self.assertFalse(t.has_confirmed_booking)
        self.assertEqual(self.login(self.mentor.user).get(reverse("messaging:thread", args=[t.pk])).status_code, 200)
        self.assertIn(self.login(self.other_mentor.user).get(reverse("messaging:thread", args=[t.pk])).status_code, (403, 404))


# ---------------------------------------------------------------------------------------------- jobs

class JobTests(Base):
    def test_reminders_once_auto_complete_and_run_all_hook(self):
        b = mbook(self.fam, pkg(self.mentor, "live_60"), mslot(3, 10))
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
        p = MentorPackage.objects.create(mentor=self.mentor, kind="specialized", title="Recruiting Consult", description="d", format="live",
                                         duration_minutes=60, price_cents=9000, category=pathway)
        self.assertContains(Client().get(self.mentor.get_absolute_url()), pathway.disclaimer[:40])
        self.assertContains(self.login(self.fam.user).get(reverse("mentorship:book", args=[p.pk])), pathway.disclaimer[:40])

    def test_public_pages_render(self):
        for name in ("mentorship:landing", "mentorship:marketplace", "mentorship:apply", "core:our_story", "core:home"):
            self.assertEqual(Client().get(reverse(name)).status_code, 200, name)
        r = Client().get(reverse("mentorship:marketplace") + "?division=ncaa_d1&max_price=40&sort=price_low")
        self.assertContains(r, self.mentor.display_name)
        r = Client().get(reverse("mentorship:marketplace") + "?division=ncaa_d3")
        self.assertNotContains(r, self.mentor.display_name)
