"""Dec 6 compliance: screening with the FCRA steps (F-12, F-14, F-21), clearance and anonymous profiles (F-04, F-13, F-30),
and off-platform protection (F-16, F-23, F-32).

Run with: python manage.py test tests.test_compliance
"""
import shutil
import tempfile
from datetime import timedelta

import pyotp
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from coaches.models import CoachProfile, private_storage
from compliance.models import AthleteRecord
from core.models import LegalDocument, SiteSettings
from messaging.masking import flags
from messaging.models import Message, Thread

from .factories import PASSWORD, book, legal_docs, make_coach, make_family, slot_in

PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"


def fresh_record(coach):
    """Undo the factory's screening so a test can walk the player through it."""
    AthleteRecord.objects.filter(user=coach.user).update(
        confirms_18_plus=False, id_status="not_started", id_verified_on=None, bg_status="not_started", bg_completed_on=None,
        bg_disclosure_seen_at=None, bg_consent_at=None, bg_rights_ack_at=None, training_completed_on=None,
        training_submitted_on=None, conduct_signed_at=None, roster_verified_on=None)
    a = AthleteRecord.objects.get(user=coach.user)
    a.references.all().delete()
    a.save()
    return a


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._private = tempfile.mkdtemp()
        cls._old_private = private_storage._location
        private_storage._location = cls._private
        for attr in ("base_location", "location"):
            private_storage.__dict__.pop(attr, None)

    @classmethod
    def tearDownClass(cls):
        private_storage._location = cls._old_private
        for attr in ("base_location", "location"):
            private_storage.__dict__.pop(attr, None)
        shutil.rmtree(cls._private, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        legal_docs()
        for slug in ("code-of-conduct", "fcra-disclosure", "fcra-summary-of-rights"):
            LegalDocument.objects.get_or_create(slug=slug, defaults=dict(title=slug, kind="agreement", audience="coach", body=f"{slug} text"))
        self.site = SiteSettings.get()
        self.coach = make_coach()
        self.fam = make_family()

    def login(self, user):
        c = Client()
        c.force_login(user)
        return c

    def owner_client(self):
        self.owner = User.objects.create_superuser(email="owner@example.com", password=PASSWORD, totp_secret=pyotp.random_base32(),
                                                   totp_confirmed=True)
        c = Client()
        c.post(reverse("accounts:login"), {"email": self.owner.email, "password": PASSWORD})
        c.post(reverse("accounts:login_2fa"), {"code": pyotp.TOTP(self.owner.totp_secret).now()})
        return c


class ScreeningTests(Base):
    def test_player_walks_the_checklist_and_fcra_steps_run_in_order(self):
        a = fresh_record(self.coach)
        self.assertFalse(CoachProfile.objects.get(pk=self.coach.pk).is_public)  # hidden until screening is complete
        c = self.login(self.coach.user)
        url = reverse("compliance:screening")
        c.post(url, {"action": "identity"})
        self.assertEqual(AthleteRecord.objects.get(pk=a.pk).id_status, "not_started")  # 18+ first
        c.post(url, {"action": "age", "confirms_18_plus": "1"})
        c.post(url, {"action": "identity"})
        self.assertEqual(AthleteRecord.objects.get(pk=a.pk).id_status, "verified")

        bg = reverse("compliance:background")
        c.post(url, {"action": "background"})
        c.post(bg, {"step": "consent", "authorize": "1", "signed_name": self.coach.user.get_full_name()})
        self.assertIsNone(AthleteRecord.objects.get(pk=a.pk).bg_consent_at)  # the standalone disclosure comes first
        self.assertContains(c.get(bg), LegalDocument.objects.get(slug="fcra-disclosure").title)
        c.post(bg, {"step": "disclosure"})
        c.post(bg, {"step": "consent", "authorize": "1", "signed_name": "Someone Else"})
        self.assertIsNone(AthleteRecord.objects.get(pk=a.pk).bg_consent_at)
        c.post(bg, {"step": "order"})
        self.assertEqual(AthleteRecord.objects.get(pk=a.pk).bg_status, "not_started")  # can't order before consent and rights
        c.post(bg, {"step": "consent", "authorize": "1", "signed_name": self.coach.user.get_full_name()})
        self.assertContains(c.get(bg), LegalDocument.objects.get(slug="fcra-summary-of-rights").title)
        c.post(bg, {"step": "rights"})
        c.post(bg, {"step": "order"})
        self.assertEqual(AthleteRecord.objects.get(pk=a.pk).bg_status, "pending")

        for n in ("Coach A", "Prof B"):
            c.post(url, {"action": "reference", "ref-name": n, "ref-relationship": "coach", "ref-email": "r@example.com"})
        c.post(url, {"action": "training", "tr-completed_on": str(timezone.localdate()),
                     "tr-certificate": SimpleUploadedFile("cert.pdf", b"MZ fake", "application/pdf")})
        self.assertIsNone(AthleteRecord.objects.get(pk=a.pk).training_submitted_on)  # not a real PDF
        c.post(url, {"action": "training", "tr-completed_on": str(timezone.localdate()),
                     "tr-certificate": SimpleUploadedFile("cert.pdf", PDF, "application/pdf")})
        c.post(url, {"action": "conduct", "signed_name": self.coach.user.get_full_name()})

        oc = self.owner_client()
        owner_url = reverse("owner:athlete", args=[a.pk])
        oc.post(owner_url, {"action": "bg_result", "result": "clear"})
        for ref in a.references.all():
            oc.post(owner_url, {"action": "reference", "ref": ref.pk, "status": "checked"})
        oc.post(owner_url, {"action": "training_ok"})
        self.assertFalse(AthleteRecord.objects.get(pk=a.pk).screening_complete)
        oc.post(owner_url, {"action": "roster", "r-roster_verified_on": str(timezone.localdate())})
        a = AthleteRecord.objects.get(pk=a.pk)
        self.assertTrue(a.screening_complete)
        self.assertEqual(a.screening_valid_until, timezone.localdate() + timedelta(days=365))
        self.assertTrue(CoachProfile.objects.get(pk=self.coach.pk).is_public)

    def test_adverse_action_waits_for_the_dispute_period(self):
        a = AthleteRecord.objects.get(user=self.coach.user)
        AthleteRecord.objects.filter(pk=a.pk).update(bg_status="pending")
        oc = self.owner_client()
        url = reverse("owner:athlete", args=[a.pk])
        oc.post(url, {"action": "bg_result", "result": "consider"})
        self.assertFalse(CoachProfile.objects.get(pk=self.coach.pk).is_public)  # hidden while under review
        oc.post(url, {"action": "pre_adverse", "reason": "Item 2 in the report"})
        a.refresh_from_db()
        self.assertEqual(a.bg_status, "pre_adverse")
        oc.post(url, {"action": "final_adverse"})
        a.refresh_from_db()
        self.assertEqual(a.bg_status, "pre_adverse")  # too early
        AthleteRecord.objects.filter(pk=a.pk).update(bg_pre_adverse_at=timezone.now() - timedelta(days=10))
        oc.post(url, {"action": "final_adverse"})
        a.refresh_from_db()
        self.assertEqual((a.bg_status, a.cleared_training), ("adverse", False))

    def test_yearly_recheck_keeps_the_profile_up_while_it_runs(self):
        a = AthleteRecord.objects.get(user=self.coach.user)
        AthleteRecord.objects.filter(pk=a.pk).update(bg_status="pending")  # a renewal in progress
        self.assertTrue(CoachProfile.objects.get(pk=self.coach.pk).is_public)

    def test_only_the_player_sees_their_screening_and_nil_pages(self):
        for u in (self.fam.user,):
            c = self.login(u)
            self.assertEqual(c.get(reverse("compliance:screening")).status_code, 403)
            self.assertEqual(c.get(reverse("compliance:nil_export")).status_code, 403)
        c = self.login(self.coach.user)
        a = AthleteRecord.objects.get(user=self.coach.user)
        self.assertEqual(c.get(reverse("owner:athlete", args=[a.pk])).status_code, 403)
        self.assertEqual(Client().get(reverse("compliance:screening")).status_code, 302)


class ClearanceTests(Base):
    def test_named_profile_needs_written_school_confirmation(self):
        a = AthleteRecord.objects.get(user=self.coach.user)
        oc = self.owner_client()
        data = {"c-playing_status": "current", "c-school": "GMU", "c-conference": "A-10", "c-school_clearance": "pending",
                "c-named_profile": "on", "c-cleared_training": "on", "c-bg_provider": "checkr", "action": "clearance"}
        oc.post(reverse("owner:athlete", args=[a.pk]), data)
        a.refresh_from_db()
        self.assertEqual(a.school_clearance, "cleared")  # refused: unchanged
        data.pop("c-named_profile")
        oc.post(reverse("owner:athlete", args=[a.pk]), data)
        coach = CoachProfile.objects.get(pk=self.coach.pk)
        self.assertTrue(coach.is_anonymous)
        self.assertEqual(coach.listing_name, "Current D1 midfielder, A-10")

    def test_anonymous_coach_profile_hides_name_until_booking(self):
        AthleteRecord.objects.filter(user=self.coach.user).update(named_profile=False)
        coach = CoachProfile.objects.get(pk=self.coach.pk)
        self.assertEqual(Client().get(reverse("coaches:profile", args=[coach.slug])).status_code, 404)
        page = Client().get(coach.get_absolute_url())
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, coach.user.last_name)
        self.assertNotContains(page, "George Mason")
        b = book(self.fam, coach, slot_in(3))
        self.assertContains(self.login(self.fam.user).get(b.get_absolute_url()), coach.user.last_name)


class OffPlatformTests(Base):
    def test_detection(self):
        self.assertEqual(flags("Venmo me @coachk"), ["payment app"])
        self.assertIn("phone number", flags("text 703-555-1234"))
        self.assertEqual(flags("Can we pay you directly in cash?"), ["off-platform arrangement"])
        self.assertEqual(flags("See you Saturday at the field"), [])

    def test_flags_after_booking_too_and_owner_can_remove_the_account(self):
        book(self.fam, self.coach, slot_in(3))
        t = Thread.objects.create(family=self.fam, coach=self.coach)
        fc = self.login(self.fam.user)
        with self.captureOnCommitCallbacks(execute=True):
            fc.post(reverse("messaging:post", args=[t.pk]), {"body": "Can we just pay you on Venmo next time?"})
        m = Message.objects.get()
        self.assertEqual((m.review, m.flag_reasons), ("open", "payment app"))
        self.assertContains(self.login(self.coach.user).get(t.get_absolute_url()), "Venmo")  # booked: not masked, still flagged
        oc = self.owner_client()
        self.assertContains(oc.get(reverse("owner:flagged_messages")), "Venmo")
        oc.post(reverse("owner:flagged_messages"), {"message": m.pk, "action": "remove", "reason": ""})
        m.refresh_from_db()
        self.assertEqual(m.review, "open")  # a reason is required
        oc.post(reverse("owner:flagged_messages"), {"message": m.pk, "action": "remove", "reason": "Arranged payment off the platform"})
        m.refresh_from_db()
        self.fam.user.refresh_from_db()
        self.assertEqual((m.review, self.fam.user.is_suspended), ("removed", True))

    def test_coach_removal_hides_profile_and_refunds_families(self):
        b = book(self.fam, self.coach, slot_in(3))
        t = Thread.objects.create(family=self.fam, coach=self.coach)
        m = Message.objects.create(thread=t, sender=self.coach.user, body="Cash App me at $CoachC", flag_reasons="payment app", review="open")
        oc = self.owner_client()
        oc.post(reverse("owner:flagged_messages"), {"message": m.pk, "action": "remove", "reason": "Off-platform payments"})
        b.refresh_from_db()
        coach = CoachProfile.objects.get(pk=self.coach.pk)
        self.assertEqual((coach.status, coach.is_public, b.status, b.refunded_cents), ("suspended", False, "cancelled", b.charged_cents))

    def test_terms_and_agreements_get_the_platform_payment_clause(self):
        import importlib

        from django.apps import apps
        LegalDocument.objects.get_or_create(slug="mentor-agreement", defaults=dict(title="Mentor", kind="agreement", audience="mentor", body="M."))
        before = {d.slug: (d.version, "PAYMENTS ON THE PLATFORM" in d.body)
                  for d in LegalDocument.objects.filter(slug__in=["terms", "coach-agreement", "mentor-agreement"])}
        mig = importlib.import_module("messaging.migrations.0004_flag_history_and_terms")
        mig.forward(apps, None)
        mig.forward(apps, None)  # safe to run twice
        for slug, (version, had_it) in before.items():
            doc = LegalDocument.objects.get(slug=slug)
            self.assertIn("PAYMENTS ON THE PLATFORM", doc.body, slug)
            self.assertIn("[AMOUNT TO BE SET BY COUNSEL]", doc.body, slug)
            self.assertEqual(doc.version, version if had_it else version + 1)  # everyone accepts the new text once
            self.assertEqual(doc.body.count("PAYMENTS ON THE PLATFORM"), 1)
