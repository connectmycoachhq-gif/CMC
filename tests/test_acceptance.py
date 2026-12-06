"""Acceptance tests for the MVP spec. Run with: python manage.py test"""
from datetime import timedelta
from unittest import mock

import pyotp
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Player, User
from bookings import jobs, services
from bookings.models import Booking, PackagePurchase, PaymentTransaction, Review
from bookings.pricing import single_split
from bookings.services import BookingError
from coaches.models import CoachProfile, PackageOffer
from coaches.search import search
from core.models import AuditLog, LegalDocument, SiteSettings
from messaging.masking import mask
from messaging.models import Message, Thread

from .factories import PASSWORD, book, card, legal_docs, make_coach, make_family, slot_in

S = Booking.Status
T = PaymentTransaction.Kind


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class Base(TestCase):
    def setUp(self):
        legal_docs()
        self.site = SiteSettings.get()
        self.coach = make_coach()
        self.fam = make_family()

    def login(self, user):
        c = Client()
        self.assertTrue(c.login(email=user.email, password=PASSWORD))
        return c


class BookingFlowTests(Base):
    def test_family_books_and_pays_through_the_web_flow(self):
        """F-06: pick a slot, add details, review and pay. Dec 6: one all-in price from the player's rate ($80 rate -> $100),
        paid as a direct charge on the player's own Stripe account; processing comes out of the platform's cut."""
        c = self.login(self.fam.user)
        start = slot_in(3, 10)
        r = c.post(reverse("bookings:details", args=[self.coach.slug]), {
            "start": start.isoformat(), "type": "one_on_one", "length": 60, "player": self.fam.players.first().pk,
            "location": self.coach.fields.first().pk, "option": "single", "note": "Weak foot please"})
        self.assertRedirects(r, reverse("bookings:review", args=[self.coach.slug]), fetch_redirect_response=False)
        r = c.post(reverse("bookings:review", args=[self.coach.slug]), {
            "accept_policy": "1", "card_number": "4242 4242 4242 4242", "card_exp": "12/30", "card_cvc": "123"})
        b = Booking.objects.get()
        self.assertRedirects(r, b.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(b.status, S.CONFIRMED)
        q = single_split(8000, self.site)
        self.assertEqual((b.price_cents, b.fee_cents, b.processing_fee_cents, b.total_cents, b.coach_share_cents), (8000, 1680, 320, 10000, 8000))
        self.assertEqual(q.total_cents, 10000)
        charge = b.transactions.get(kind=T.CHARGE)
        self.assertEqual((charge.amount_cents, charge.player_cents, charge.athlete), (10000, 8000, self.coach.athlete))  # the player gets the full rate
        self.assertEqual(c.get(b.get_absolute_url()).status_code, 200)

    def test_declined_card_shows_plain_error_and_books_nothing(self):
        with self.assertRaisesMessage(BookingError, "declined"):
            book(self.fam, self.coach, slot_in(3), card=card("4000000000000002"))
        self.assertFalse(Booking.objects.exists())

    def test_waivers_required_before_booking(self):
        fam = make_family(sign=False)
        with self.assertRaisesMessage(BookingError, "sign the waivers"):
            book(fam, self.coach, slot_in(3))

    def test_unverified_email_cannot_book(self):
        self.fam.user.email_verified = False
        self.fam.user.save()
        with self.assertRaisesMessage(BookingError, "confirm your email"):
            book(self.fam, self.coach, slot_in(3))


class NoDoubleBookingTests(Base):
    def test_same_slot_twice_is_refused_with_next_three_times(self):
        start = slot_in(3, 10)
        book(self.fam, self.coach, start)
        other = make_family()
        with self.assertRaises(BookingError) as e:
            book(other, self.coach, start)
        self.assertIn("just booked", e.exception.message)
        self.assertEqual(len(e.exception.alternatives), 3)
        self.assertNotIn(start, e.exception.alternatives)

    def test_overlap_and_buffer_are_refused(self):
        start = slot_in(3, 10)
        book(self.fam, self.coach, start)  # 10:00 to 11:00, 30 minute buffer
        other = make_family()
        for s in (start + timedelta(minutes=30), start + timedelta(minutes=60), start - timedelta(minutes=60)):
            with self.assertRaises(BookingError):
                book(other, self.coach, s)
        book(other, self.coach, start + timedelta(minutes=90))  # after the buffer is fine
        self.assertEqual(Booking.objects.filter(status=S.CONFIRMED).count(), 2)

    def test_minimum_notice_is_enforced(self):
        soon = timezone.now() + timedelta(hours=3)
        with self.assertRaises(BookingError):
            book(self.fam, self.coach, soon.replace(minute=0, second=0, microsecond=0))

    def test_blocked_date_and_calendar_busy_hide_slots(self):
        from coaches.models import BlockedDate, CalendarBusy
        start = slot_in(4, 10)
        BlockedDate.objects.create(coach=self.coach, date=timezone.localtime(start).date())
        with self.assertRaises(BookingError):
            book(self.fam, self.coach, start)
        start2 = slot_in(5, 15)
        CalendarBusy.objects.create(coach=self.coach, start=start2 - timedelta(minutes=30), end=start2 + timedelta(minutes=30))
        with self.assertRaises(BookingError):
            book(self.fam, self.coach, start2)


class CancellationTests(Base):
    """F-15 cancellation table."""

    def test_family_cancels_24h_ahead_full_refund_coach_nothing(self):
        b = book(self.fam, self.coach, slot_in(3))
        b, msg = services.cancel_booking(b, self.fam.user)
        self.assertEqual(b.cancel_kind, Booking.CancelKind.FAMILY_EARLY)
        self.assertEqual(b.refunded_cents, 10000)
        self.assertEqual(b.coach_share_cents, 0)
        self.assertTrue(b.transactions.filter(kind=T.REFUND, amount_cents=10000).exists())

    def test_family_cancels_late_no_refund_coach_paid_after_session(self):
        b = book(self.fam, self.coach, slot_in(3))
        Booking.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=5), end=timezone.now() + timedelta(hours=6))
        b.refresh_from_db()
        b, _ = services.cancel_booking(b, self.fam.user)
        self.assertEqual(b.cancel_kind, Booking.CancelKind.FAMILY_LATE)
        self.assertEqual(b.refunded_cents, 0)
        self.assertEqual(b.coach_share_cents, 8000)  # already on the player's Stripe account: nothing moves
        self.assertFalse(b.transactions.exclude(kind=T.CHARGE).exists())

    def test_coach_cancels_full_refund_and_repeats_are_flagged(self):
        User.objects.create_superuser(email="owner@example.com", password=PASSWORD)
        b1 = book(self.fam, self.coach, slot_in(3, 10))
        b2 = book(self.fam, self.coach, slot_in(4, 10))
        services.cancel_booking(b1, self.coach.user)
        with self.captureOnCommitCallbacks(execute=True):
            b2, _ = services.cancel_booking(b2, self.coach.user)
        self.assertEqual(b2.refunded_cents, 10000)
        self.assertEqual(b2.coach_share_cents, 0)
        from core.models import Notification
        self.assertTrue(Notification.objects.filter(event="coach_flagged").exists())

    def test_weather_cancel_by_coach_refunds(self):
        b = book(self.fam, self.coach, slot_in(3))
        b, _ = services.cancel_booking(b, self.coach.user, weather=True)
        self.assertEqual(b.cancel_kind, Booking.CancelKind.WEATHER)
        self.assertEqual(b.refunded_cents, 10000)

    def test_request_to_book_hold_capture_and_expiry(self):
        coach = make_coach(mode="request")
        b = book(self.fam, coach, slot_in(3))
        self.assertEqual(b.status, S.REQUESTED)
        self.assertEqual(b.charged_cents, 0)
        self.assertTrue(b.transactions.filter(kind=T.AUTHORIZATION).exists())
        services.accept_request(b, coach.user)
        b.refresh_from_db()
        self.assertEqual((b.status, b.charged_cents), (S.CONFIRMED, 10000))
        b2 = book(self.fam, coach, slot_in(4))
        jobs.expire_requests(timezone.now() + timedelta(hours=13))
        b2.refresh_from_db()
        self.assertEqual(b2.status, S.EXPIRED)
        self.assertTrue(b2.transactions.filter(kind=T.VOID).exists())


class CompletionAndIssueTests(Base):
    """F-18 (Dec 6): complete or no-show, auto-complete after 48h. No payout hold: refunds for a reported problem come back
    from the player's Stripe balance, and the platform returns its share of the fee."""

    def _past(self, b, hours_ago=1):
        now = timezone.now()
        Booking.objects.filter(pk=b.pk).update(start=now - timedelta(hours=hours_ago + 1), end=now - timedelta(hours=hours_ago))
        b.refresh_from_db()
        return b

    def test_auto_complete_opens_the_issue_window(self):
        b = self._past(book(self.fam, self.coach, slot_in(3)), hours_ago=49)
        jobs.auto_complete(timezone.now(), self.site)
        b.refresh_from_db()
        self.assertEqual(b.status, S.COMPLETED)
        self.assertGreater(b.issue_window_ends_at, timezone.now())
        self.assertFalse(b.transactions.filter(kind=T.TRANSFER).exists())

    def test_reported_issue_refund_comes_from_the_player_less_the_platform_share(self):
        b = self._past(book(self.fam, self.coach, slot_in(3)))
        services.mark_complete(b, self.coach.user)
        services.report_issue(b, self.fam.user, "Coach arrived 30 minutes late.")
        b.refresh_from_db()
        self.assertEqual(b.status, S.ISSUE)
        owner = User.objects.create_superuser(email="o@example.com", password=PASSWORD)
        services.resolve_issue(b, owner, refund_cents=5000, note="Half back for the late start")
        b.refresh_from_db()
        r = b.transactions.get(kind=T.REFUND)
        self.assertEqual((r.amount_cents, r.fee_cents, r.player_cents, b.coach_share_cents), (5000, 1000, -4000, 4000))

    def test_cannot_complete_before_the_session_ends(self):
        b = book(self.fam, self.coach, slot_in(3))
        with self.assertRaises(BookingError):
            services.mark_complete(b, self.coach.user)


class PackageTests(Base):
    """F-19 packages: sessions left, returned on time, refund unused."""

    def setUp(self):
        super().setUp()
        self.offer = self.coach.package_offers.get(kind="small")  # Dec 6 formula: 5 x $100 less 12% -> $439

    def test_package_counts_returns_and_refunds(self):
        b1 = book(self.fam, self.coach, slot_in(3), option="buy_package", offer=self.offer, package_any_player=True)
        pack = PackagePurchase.objects.get()
        self.assertEqual((self.offer.sessions, self.offer.player_share_cents, pack.family_paid_cents), (5, 30000, 43900))
        self.assertEqual((pack.sessions_used, pack.sessions_left), (1, 4))
        b2 = book(self.fam, self.coach, slot_in(4), option="package", package=pack, card=None)
        self.assertEqual(b2.charged_cents, 0)
        self.assertEqual(pack.sessions_left, 3)
        services.cancel_booking(b2, self.fam.user)  # on time: session goes back
        self.assertEqual(pack.sessions_left, 4)
        owner = User.objects.create_superuser(email="o@example.com", password=PASSWORD)
        amount = services.refund_unused_sessions(pack, owner)
        pack.refresh_from_db()
        self.assertEqual(amount, 4 * pack.per_session_value_cents)
        self.assertEqual(pack.sessions_left, 0)
        self.assertEqual(pack.status, PackagePurchase.Status.REFUNDED)

    def test_single_player_pack_cannot_be_used_for_sibling(self):
        book(self.fam, self.coach, slot_in(3), option="buy_package", offer=self.offer)
        pack = PackagePurchase.objects.get()
        sib = Player.objects.create(family=self.fam, first_name="Jo", last_name="Kid", birth_year=timezone.localdate().year - 8,
                                    emergency_contact_name="Pat", emergency_contact_phone="5715550000")
        services.sign_waivers(sib, self.fam.user, "Pat Parent", True, None)
        with self.assertRaisesMessage(BookingError, "different player"):
            services.create_booking(family=self.fam, coach=self.coach, player=sib, start=slot_in(5), length=60,
                                    field=self.coach.fields.first(), option="package", package=pack)


class MessagingTests(Base):
    def test_mask_hides_contact_details_and_payment_links(self):
        text, masked = mask("Call 571-555-1234 or (703) 555 9876, email me at a.b@example.com, or Venmo me / paypal.me/xyz")
        self.assertTrue(masked)
        for leaked in ("571-555-1234", "555 9876", "a.b@example.com", "paypal.me"):
            self.assertNotIn(leaked, text)
        self.assertEqual(mask("See you at 5:30 at field 3 for U12"), ("See you at 5:30 at field 3 for U12", False))

    def test_contact_details_unlock_after_first_confirmed_booking(self):
        t = Thread.objects.create(family=self.fam, coach=self.coach)
        Message.objects.create(thread=t, sender=self.fam.user, body="Text me at 571-555-1234")
        coach_client = self.login(self.coach.user)
        page = coach_client.get(reverse("messaging:thread", args=[t.pk])).content.decode()
        self.assertNotIn("571-555-1234", page)
        book(self.fam, self.coach, slot_in(3))
        page = coach_client.get(reverse("messaging:thread", args=[t.pk])).content.decode()
        self.assertIn("571-555-1234", page)

    def test_other_coach_cannot_read_thread(self):
        t = Thread.objects.create(family=self.fam, coach=self.coach)
        other = make_coach(first="Other")
        r = self.login(other.user).get(reverse("messaging:thread", args=[t.pk]))
        self.assertIn(r.status_code, (403, 404))


class ReviewTests(Base):
    def _completed(self, days_ago=1):
        b = book(self.fam, self.coach, slot_in(3))
        now = timezone.now()
        Booking.objects.filter(pk=b.pk).update(status=S.COMPLETED, start=now - timedelta(days=days_ago, hours=2),
                                               end=now - timedelta(days=days_ago, hours=1), completed_at=now - timedelta(days=days_ago))
        b.refresh_from_db()
        return b

    def test_only_after_completion_once_and_within_14_days(self):
        upcoming = book(self.fam, self.coach, slot_in(5))
        with self.assertRaises(BookingError):
            services.leave_review(upcoming, self.fam.user, 5, "Great")
        b = self._completed()
        services.leave_review(b, self.fam.user, 5, "Great")
        with self.assertRaises(BookingError):
            services.leave_review(b, self.fam.user, 4, "Again")
        old = self._completed(days_ago=15)
        with self.assertRaises(BookingError):
            services.leave_review(old, self.fam.user, 5, "Late")

    def test_hidden_reviews_drop_out_of_the_average(self):
        r1 = services.leave_review(self._completed(), self.fam.user, 5, "")
        services.leave_review(self._completed(), self.fam.user, 1, "")
        self.coach.refresh_from_db()
        self.assertEqual((self.coach.rating_avg, self.coach.rating_count), (3.0, 2))
        Review.objects.filter(stars=1).update(is_hidden=True, hidden_reason="Not about the coach")
        services.recompute_rating(self.coach)
        self.assertEqual((self.coach.rating_avg, self.coach.rating_count), (5.0, 1))
        self.assertIn("parent of a", r1.author_label)
        self.assertNotIn("Sam", r1.author_label)  # never the child's name


class SearchTests(Base):
    def test_only_approved_verified_coaches_appear(self):
        """Dec 6: listed only when approved, cleared for training, every screening step current and Stripe connected."""
        from compliance.models import AthleteRecord
        expired = make_coach(first="Expired")
        AthleteRecord.objects.filter(user=expired.user).update(screening_valid_until=timezone.localdate() - timedelta(days=1))
        pending = make_coach(first="Pending", status=CoachProfile.Status.SUBMITTED)
        uncleared = make_coach(first="Uncleared")
        AthleteRecord.objects.filter(user=uncleared.user).update(cleared_training=False)
        no_stripe = make_coach(first="Nostripe")
        AthleteRecord.objects.filter(user=no_stripe.user).update(charges_enabled=False)
        review = make_coach(first="Review")
        AthleteRecord.objects.filter(user=review.user).update(bg_status="consider")
        ids = {r["coach"].pk for r in search()}
        self.assertIn(self.coach.pk, ids)
        self.assertFalse(ids & {expired.pk, pending.pk, uncleared.pk, no_stripe.pk, review.pk})

    def test_new_coach_shows_new_and_is_not_ranked_last(self):
        reviewed = make_coach(first="Reviewed")
        reviewed.rating_avg, reviewed.rating_count = 3.0, 4
        reviewed.save()
        order = [r["coach"].pk for r in search(sort="rating")]
        self.assertLess(order.index(self.coach.pk), order.index(reviewed.pk))
        page = Client().get(reverse("coaches:search")).content.decode()
        self.assertIn("New", page)

    def test_distance_filter(self):
        far = make_coach(first="Far", zip_code="20740")
        from coaches.models import Field
        far.fields.all().delete()
        Field.objects.create(coach=far, name="Far Field", city="Baltimore", state="MD", zip_code="21201", lat=39.29, lng=-76.61)
        from core.geo import zip_point
        ids = {r["coach"].pk for r in search(point=zip_point("22201"), distance=10)}
        self.assertIn(self.coach.pk, ids)
        self.assertNotIn(far.pk, ids)

    def test_profile_never_shows_contact_details(self):
        self.coach.user.phone = "+17035559999"
        self.coach.user.save()
        page = Client().get(self.coach.get_absolute_url()).content.decode()
        self.assertNotIn(self.coach.user.email, page)
        self.assertNotIn("5559999", page)
        self.assertNotIn(self.coach.user.last_name, page)  # first name + last initial only


class OwnerAccessTests(Base):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser(email="owner@example.com", password=PASSWORD, totp_secret=pyotp.random_base32(), totp_confirmed=True)

    def owner_client(self):
        c = Client()
        c.post(reverse("accounts:login"), {"email": self.owner.email, "password": PASSWORD})
        r = c.post(reverse("accounts:login_2fa"), {"code": pyotp.TOTP(self.owner.totp_secret).now()})
        self.assertEqual(r.status_code, 302)
        return c

    def test_families_and_coaches_cannot_open_owner_area(self):
        for u in (self.fam.user, self.coach.user):
            r = self.login(u).get(reverse("owner:dashboard"))
            self.assertIn(r.status_code, (302, 403))

    def test_owner_needs_second_step(self):
        c = Client()
        r = c.post(reverse("accounts:login"), {"email": self.owner.email, "password": PASSWORD})
        self.assertRedirects(r, reverse("accounts:login_2fa"), fetch_redirect_response=False)
        r = c.get(reverse("owner:dashboard"))
        self.assertEqual(r.status_code, 302)
        r = c.post(reverse("accounts:login_2fa"), {"code": "000000"})
        self.assertEqual(r.status_code, 200)  # wrong code: stays on the page
        self.assertEqual(self.owner_client().get(reverse("owner:dashboard")).status_code, 200)

    def test_owner_actions_are_audited_and_view_as_is_read_only(self):
        c = self.owner_client()
        c.get(reverse("owner:families") + "?export=csv")
        self.assertTrue(AuditLog.objects.filter(action__icontains="export").exists())
        c.post(reverse("owner:view_as", args=[self.fam.user.pk]))
        self.assertTrue(AuditLog.objects.filter(action__icontains="view").exists())
        r = c.get(reverse("core:dashboard"))
        self.assertContains(r, self.fam.user.first_name)
        before = Player.objects.count()
        c.post(reverse("accounts:player_add"), {"first_name": "X", "last_name": "Y", "birth_year": 2015,
                                                "emergency_contact_name": "A", "emergency_contact_phone": "5715550000"})
        self.assertEqual(Player.objects.count(), before)

    def test_signup_cannot_create_owner(self):
        r = Client().post(reverse("accounts:signup"), {"role": "owner", "first_name": "E", "last_name": "V", "email": "evil@example.com",
                                                      "password": "long-enough-pass", "is_adult": "on", "accept_terms": "on", "zip_code": "22201"})
        self.assertFalse(User.objects.filter(email="evil@example.com", role="owner").exists())


class ComplianceAndDataTests(Base):
    def test_f1_visa_blocks_approval(self):
        self.coach.on_f1_visa = True
        self.assertFalse(self.coach.can_be_approved)

    def test_medical_notes_are_encrypted_at_rest(self):
        p = self.fam.players.first()
        p.medical_notes = "Peanut allergy, EpiPen in bag"
        p.save()
        raw = Player.objects.filter(pk=p.pk).values_list("medical_notes_encrypted", flat=True).get()
        self.assertNotIn("Peanut", raw)
        self.assertEqual(Player.objects.get(pk=p.pk).medical_notes, "Peanut allergy, EpiPen in bag")

    def test_coach_sees_medical_notes_only_around_confirmed_session(self):
        from bookings.views import coach_can_see_player_details
        b = book(self.fam, self.coach, slot_in(10))
        self.assertFalse(coach_can_see_player_details(b))
        Booking.objects.filter(pk=b.pk).update(start=timezone.now() + timedelta(hours=30), end=timezone.now() + timedelta(hours=31))
        b.refresh_from_db()
        self.assertTrue(coach_can_see_player_details(b))

    def test_signup_requires_adult_and_service_area_zip(self):
        data = {"role": "family", "first_name": "A", "last_name": "B", "email": "new@example.com", "password": "long-enough-pass",
                "is_adult": "on", "accept_terms": "on", "zip_code": "10001"}
        Client().post(reverse("accounts:signup"), data)
        self.assertFalse(User.objects.filter(email="new@example.com").exists())  # New York ZIP is outside the DMV
        data["zip_code"] = "22201"
        del data["is_adult"]
        Client().post(reverse("accounts:signup"), data)
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        data["is_adult"] = "on"
        Client().post(reverse("accounts:signup"), data)
        self.assertTrue(User.objects.filter(email="new@example.com", role="family", email_verified=False).exists())

    def test_new_legal_version_forces_reacceptance(self):
        c = self.login(self.fam.user)
        self.assertEqual(c.get(reverse("core:dashboard")).status_code, 200)
        LegalDocument.objects.filter(slug="terms").update(version=2)
        r = c.get(reverse("core:dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("core:legal_updates"), r["Location"])

    def test_parent_can_export_and_delete_data(self):
        c = self.login(self.fam.user)
        r = c.get(reverse("accounts:export"))
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Sam", r.content)
        c.post(reverse("accounts:delete"), {"confirm": "DELETE", "password": PASSWORD})
        u = User.objects.get(pk=self.fam.user.pk)
        self.assertFalse(u.is_active)
        self.assertNotEqual(u.email, self.fam.user.email)
