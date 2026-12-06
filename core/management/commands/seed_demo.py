"""Fill an empty database with demo content so every page has something to show.

    python manage.py seed_demo           # only on an empty database
    python manage.py seed_demo --reset   # wipe everything first

Every person, review and message here is fictional. The legal texts are placeholders
that a lawyer must replace before launch. Never run this against production data.
"""
import random
from datetime import date, datetime, time, timedelta
from io import BytesIO

import pyotp
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from accounts.models import FamilyProfile, LegalAcceptance, Player, User
from bookings import services
from bookings.models import Booking, PackagePurchase, PaymentTransaction, Review
from bookings.payments import get_gateway
from bookings.pricing import single_split
from compliance import nil
from compliance.demo import screen
from compliance.models import NILFlag
from bookings.slots import next_open
from coaches.models import AvailabilityRule, CoachProfile, Field, PackageOffer
from core.crypto import encrypt
from core.geo import zip_info, zip_point
from core.models import FAQ, ConcernReport, LegalDocument, SiteSettings
from messaging.models import Message, Thread

DEMO_PASSWORD = "demo-pass-2026"
OWNER_TOTP_SECRET = "CMCDEMOOWNERTOTPSECRETKEY234567A"  # demo only: printed so you can add it to an authenticator app
EASTERN = timezone.get_default_timezone()
S = Booking.Status
T = PaymentTransaction.Kind

LAWYER_NOTE = (
    "PLACEHOLDER TEXT FOR THE MVP. A Virginia-licensed attorney must write or review this document "
    "before launch. It is here so the acceptance, versioning and signing flows can be tested.\n\n"
)

LEGAL_DOCS = [
    # slug, title, kind, audience, requires_acceptance, summary, body
    ("terms", "Terms of Service", "policy", "all", True,
     "The rules for using ConnectMyCoach.",
     "ConnectMyCoach is a marketplace. Coaches are independent contractors, not employees.\n\n"
     "Families book and pay through the site. Payments, refunds and coach payouts follow the Cancellation Policy.\n\n"
     "You must be 18 or older to hold an account. Children never get their own login.\n\n"
     "Do not take bookings or payments off the platform. Accounts that do may be closed."),
    ("privacy", "Privacy Policy", "policy", "all", True,
     "What we collect, why, and your choices.",
     "We collect only what we need to run bookings: parent contact details, each player's first name, last name and birth year, "
     "and optional medical notes, which are encrypted.\n\n"
     "We never collect photos of children and never show coaches' or families' contact details publicly.\n\n"
     "Parents can download or delete their family's data from the Account page at any time.\n\n"
     "Analytics on public pages use a cookie-free tool. We do not sell personal data."),
    ("community-guidelines", "Community Guidelines", "policy", "all", True,
     "How families and coaches treat each other.",
     "Coaches never train a child alone out of public view, never message a player directly, and keep all communication with the parent.\n\n"
     "Sessions happen at public fields or at a location the parent chooses.\n\n"
     "Report any concern with the Report a concern link on every page. Safety reports go to the top of our queue."),
    ("cancellation-policy", "Cancellation Policy", "policy", "all", False,
     "Free cancellation up to 24 hours before a session.",
     "Family cancels 24 hours or more before the session: full refund.\n\n"
     "Family cancels less than 24 hours before, or doesn't show up: no refund, and the coach is paid.\n\n"
     "Coach cancels: full refund to the family. Repeated coach cancellations are reviewed.\n\n"
     "Weather or field closure: reschedule or full refund, the family's choice.\n\n"
     "First session not a good fit: contact us within 48 hours for a one-time credit toward a different coach.\n\n"
     "Session packs: an on-time cancellation returns the session to your pack."),
    ("coach-agreement", "Independent Contractor Agreement", "agreement", "coach", True,
     "Your agreement with ConnectMyCoach as an independent coach.",
     "You are an independent contractor. You set your own rates and hours.\n\n"
     "You confirm your school's compliance office has approved your fee-for-lesson work, and that you won't use university "
     "facilities, uniforms or logos in sessions.\n\n"
     "You keep a clear background check and current abuse-prevention training.\n\n"
     "You are paid through Stripe after each completed session, less the platform fee."),
    ("liability-waiver", "Liability Waiver", "waiver", "family", False,
     "Assumption of risk for soccer training.",
     "Soccer involves physical activity and a risk of injury. As the parent or guardian, I accept those risks for my child "
     "and release ConnectMyCoach and the coach from claims except for gross negligence."),
    ("medical-consent", "Medical Consent", "waiver", "family", False,
     "Permission to get emergency care.",
     "If my child is hurt and I can't be reached, I authorize the coach to call emergency services and share the medical notes "
     "and emergency contact on file with responders."),
    ("photo-consent", "Photo and Video Consent", "waiver", "family", False,
     "Your choice about photos and video in sessions.",
     "I choose whether the coach may take photos or video of my child during sessions. The choice is recorded with my signature, "
     "and ConnectMyCoach never stores photos of children."),
]

FAQS = [
    ("family", "Who are the coaches?", "Current NCAA Division I soccer players at colleges in and around the DMV. Every coach passes a background check, completes abuse-prevention training, and has their spot on the official team roster confirmed by us."),
    ("family", "Where do sessions happen?", "At public fields and parks each coach lists, or at your home if the coach offers that. You pick the location when you book."),
    ("family", "How does payment work?", "You pay when you book. The coach is paid after the session is complete. You can cancel for a full refund up to 24 hours before the session."),
    ("family", "Can siblings train together?", "Yes. Many coaches offer sibling sessions for two players from the same family at a set price."),
    ("family", "What if my first session isn't a good fit?", "Tell us within 48 hours and we'll give you a one-time credit to try a different coach."),
    ("family", "Do I need to stay at the session?", "We ask a parent or guardian to stay in view for players under 13, and recommend it for everyone."),
    ("family", "What does the Verified badge mean?", "The coach's background check is clear and up to date (renewed every 12 months) and we've confirmed they're on their team's official roster."),
    ("coach", "Am I allowed to do this as a D1 athlete?", "NCAA rules allow paid private lessons, but your school's compliance office must approve it first. We ask you to confirm that approval during your application."),
    ("coach", "How and when do I get paid?", "Through Stripe. Each session's payment is released to you 48 hours after it's marked complete, unless the family reports a problem."),
    ("coach", "Who sets my rates?", "You do, within the range shown on the rates page. You can also offer 45 and 90 minute sessions and session packs."),
    ("coach", "Can international students coach?", "Students on an F-1 visa generally can't earn money this way, so we can't approve F-1 applicants at this time."),
]

UNIVERSITIES = {
    "Georgetown": "Georgetown University",
    "GMU": "George Mason University",
    "UMD": "University of Maryland",
    "AU": "American University",
    "GW": "George Washington University",
    "Howard": "Howard University",
    "UMBC": "UMBC",
    "UVA": "University of Virginia",
}
CONFERENCES = {"Georgetown": "Big East", "GMU": "A-10", "UMD": "Big Ten", "AU": "Patriot League", "GW": "A-10", "Howard": "NEC",
               "UMBC": "America East", "UVA": "ACC"}

# first, last, gender, uni, team, year, position, zip, radius, specialties, levels, ages, prices(45,60,90), sibling60, mode, featured
COACHES = [
    ("Maya", "Okafor", "woman", "Georgetown", "womens", "Senior", "FWD", "22201", 10, "finishing,dribbling", "travel,academy", (8, 15), (60, 80, 115), 110, "instant", "2025 All-Big East First Team"),
    ("Luis", "Hernandez", "man", "GMU", "mens", "Junior", "MID", "22030", 15, "passing,first_touch", "recreational,travel,high_school", (7, 14), (None, 65, 95), 95, "instant", "A-10 Academic All-Conference"),
    ("Grace", "Whitfield", "woman", "UMD", "womens", "Sophomore", "GK", "20814", 12, "goalkeeping", "travel,high_school,academy", (9, 17), (65, 85, 120), None, "instant", "Big Ten goalkeeper, 9 clean sheets"),
    ("Daniel", "Mensah", "man", "Georgetown", "mens", "Graduate student", "DEF", "20016", 8, "defending,speed", "travel,high_school,academy", (10, 18), (None, 90, 130), None, "request", ""),
    ("Sofia", "Delgado", "woman", "AU", "womens", "Junior", "MID", "20016", 10, "first_touch,passing,dribbling", "recreational,travel", (6, 12), (50, 70, 100), 100, "instant", ""),
    ("Ethan", "Brooks", "man", "UMD", "mens", "Senior", "FWD", "20740", 15, "finishing,speed", "travel,high_school,academy", (10, 18), (70, 90, 130), None, "instant", ""),
    ("Priya", "Raman", "woman", "GW", "womens", "Sophomore", "DEF", "20001", 6, "defending,first_touch", "recreational,travel", (7, 13), (None, 60, None), 90, "instant", ""),
    ("Jamal", "Carter", "man", "Howard", "mens", "Junior", "MID", "20910", 12, "dribbling,passing", "recreational,travel,high_school", (8, 16), (None, 70, 100), 105, "instant", ""),
    ("Hannah", "Kowalski", "woman", "UVA", "womens", "Senior", "FWD", "22101", 12, "finishing,dribbling,speed", "travel,high_school,academy", (10, 17), (75, 95, 135), None, "instant", "ACC Tournament MVP"),
    ("Owen", "Fitzgerald", "man", "GMU", "mens", "Freshman", "GK", "22180", 10, "goalkeeping", "recreational,travel", (8, 14), (None, 60, 90), None, "instant", ""),
]

FIELDS = {
    "22201": [("Quincy Park", "1021 N Quincy St", "Arlington", "VA", "22201"), ("Bluemont Park", "601 N Manchester St", "Arlington", "VA", "22203")],
    "22030": [("Van Dyck Park", "3730 Old Lee Hwy", "Fairfax", "VA", "22030"), ("Providence Park", "3900 Old Lee Hwy", "Fairfax", "VA", "22030")],
    "20814": [("Cabin John Regional Park", "7400 Tuckerman Ln", "Bethesda", "MD", "20817"), ("Bethesda-Chevy Chase HS turf", "4301 East-West Hwy", "Bethesda", "MD", "20814")],
    "20016": [("Turtle Park", "4500 Van Ness St NW", "Washington", "DC", "20016"), ("Fort Reno Park", "4000 Chesapeake St NW", "Washington", "DC", "20016")],
    "20740": [("Duvall Field", "Calvert Rd", "College Park", "MD", "20740")],
    "20001": [("Kennedy Recreation Center", "1401 7th St NW", "Washington", "DC", "20001")],
    "20910": [("Sligo Creek Park", "Sligo Creek Pkwy", "Silver Spring", "MD", "20910"), ("Jessup Blair Park", "Georgia Ave", "Silver Spring", "MD", "20910")],
    "22101": [("Lewinsville Park", "1659 Chain Bridge Rd", "McLean", "VA", "22101"), ("Linway Terrace Park", "6300 Linway Terrace", "McLean", "VA", "22101")],
    "22180": [("Southside Park", "125 Cottage St SW", "Vienna", "VA", "22180")],
}

BIOS = {
    "FWD": "I score goals for a living and I love teaching players how to find space, take a defender on and finish calmly. Sessions are high-rep and game-like, with clear homework so your player keeps improving between sessions.",
    "MID": "As a center midfielder I think about scanning, first touch and passing under pressure. I break skills into simple steps and build up to game speed, so younger players have fun and older players get sharper decisions.",
    "GK": "Goalkeeping is its own sport. I cover footwork, handling, diving technique and distribution, plus the confidence side of the position. Every session ends with live shots so keepers can test what they learned.",
    "DEF": "Good defending is about body shape, timing and communication. I coach 1v1 defending, positioning and playing out from the back, and I keep sessions intense but encouraging so players leave more confident.",
}

REVIEW_TEXTS = [
    "My daughter came home buzzing. Clear plan, lots of touches, and real feedback she could use at practice.",
    "Punctual, organized and great with a shy 9-year-old. We've already booked again.",
    "You can tell this coach plays at a high level, but they explained everything in a way my son understood.",
    "Excellent session on finishing. Our son scored twice that weekend and credits the drills.",
    "Very professional. Sent a short summary afterwards with things to practice.",
    "Fun, demanding and patient. Exactly what we were looking for before tryouts.",
    "Good session overall. Started a few minutes late but stayed to make up the time.",
    "Our keeper's confidence has gone way up after three sessions.",
]

PARENTS = [
    # first, last, email, zip, players[(first, birth_year, gender, level, position)]
    ("Rachel", "Bennett", "parent@example.com", "22207", [("Ava", 2015, "girl", "travel", "FWD"), ("Leo", 2017, "boy", "recreational", "ANY")]),
    ("Marcus", "Johnson", "marcus.j@example.com", "20815", [("Eli", 2013, "boy", "academy", "MID")]),
    ("Christine", "Nguyen", "christine.n@example.com", "22101", [("Mia", 2014, "girl", "travel", "GK")]),
    ("David", "Alvarez", "david.a@example.com", "20016", [("Mateo", 2012, "boy", "high_school", "DEF"), ("Lucia", 2016, "girl", "recreational", "MID")]),
    ("Jennifer", "Walsh", "jen.w@example.com", "22030", [("Noah", 2015, "boy", "travel", "FWD")]),
]


def initials_photo(first, last, color):
    """A plain placeholder headshot: initials on a solid color. Real coaches upload a photo."""
    img = Image.new("RGB", (400, 400), color)
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=150)
    except TypeError:  # very old Pillow
        font = ImageFont.load_default()
    text = (first[:1] + last[:1]).upper()
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(((400 - (box[2] - box[0])) / 2 - box[0], (400 - (box[3] - box[1])) / 2 - box[1]), text, fill="white", font=font)
    buf = BytesIO()
    img.save(buf, "PNG")
    return ContentFile(buf.getvalue(), name=f"{first.lower()}-{last[:1].lower()}.png")


def local(d, hour, minute=0):
    return datetime.combine(d, time(hour, minute), tzinfo=EASTERN)


class Command(BaseCommand):
    help = "Load fictional demo coaches, families, bookings, reviews and placeholder legal text."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete ALL data first.")
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off (never on real data).")

    def handle(self, *args, **opts):
        if not settings.DEBUG and not opts["force"]:
            raise CommandError("seed_demo creates demo logins with a known password. Run it only in development (DEBUG=True) or pass --force.")
        if opts["reset"]:
            call_command("flush", interactive=False, verbosity=0)
        elif User.objects.exists():
            raise CommandError("The database already has users. Use --reset to wipe it and load the demo.")
        random.seed(7)
        self.now = timezone.now()
        self.today = timezone.localdate()
        # Keep demo emails out of the terminal; they are still recorded in the outbox.
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.site = SiteSettings.get()
            self.legal()
            self.content()
            self.owner = self.make_owner()
            self.coaches = [self.make_coach(i, row) for i, row in enumerate(COACHES)]
            self.applicants()
            self.families = [self.make_family(i, row) for i, row in enumerate(PARENTS)]
            self.history()
            self.upcoming()
            self.extras()
            from mentorship.demo import load as load_mentorship
            load_mentorship(self.families, self.owner, initials_photo, self.accept_all, DEMO_PASSWORD)
        self.report()

    # ------------------------------------------------------------------ content
    def legal(self):
        for slug, title, kind, audience, req, summary, body in LEGAL_DOCS:
            LegalDocument.objects.update_or_create(slug=slug, defaults=dict(
                title=title, kind=kind, audience=audience, requires_acceptance=req, summary=summary, body=LAWYER_NOTE + body))

    def content(self):
        # Mentorship categories, the Our Story and Mentorship page copy, placeholder founder cards and the
        # Mentor Agreement. Founders stay as clearly marked placeholders until the real details are entered.
        from django.apps import apps

        from mentorship.content import ensure_default_content
        ensure_default_content(apps.get_model)
        for i, (aud, q, a) in enumerate(FAQS):
            FAQ.objects.create(audience=aud, question=q, answer=a, order=i)

    def accept_all(self, user):
        for d in LegalDocument.objects.filter(requires_acceptance=True).exclude(kind="waiver"):
            if d.audience in ("all", user.role):
                LegalAcceptance.objects.create(user=user, document_slug=d.slug, version=d.version, ip_address="127.0.0.1")

    def make_owner(self):
        u = User.objects.create_superuser(email="owner@example.com", password=DEMO_PASSWORD, first_name="Sam", last_name="Owner",
                                          totp_secret=OWNER_TOTP_SECRET, totp_confirmed=True)
        return u

    # ------------------------------------------------------------------ coaches
    def make_coach(self, i, row):
        (first, last, gender, uni, team, year, pos, zip_code, radius, specs, levels, ages, prices, sib60, mode, featured) = row
        joined = self.now - timedelta(days=120 - i * 9)
        u = User.objects.create_user(email=f"{first.lower()}.{last.lower()}@example.com", password=DEMO_PASSWORD, role=User.Role.COACH,
                                     first_name=first, last_name=last, email_verified=True, phone=f"+1703555{1000 + i:04d}")
        self.accept_all(u)
        lat, lng = zip_point(zip_code)
        p45, p60, p90 = prices
        c = CoachProfile(
            user=u, status=CoachProfile.Status.APPROVED, submitted_at=joined, approved_at=joined + timedelta(days=4),
            gender=gender, university=UNIVERSITIES[uni], team=team, class_year=year, position=pos,
            roster_url=f"https://example.com/rosters/{uni.lower()}-{team}-soccer#{first.lower()}-{last.lower()}",
            bio=BIOS[pos], highlights="\n".join(filter(None, [featured, f"{year} at {UNIVERSITIES[uni]}", "Former ECNL / MLS NEXT club player"])),
            age_min=ages[0], age_max=ages[1], levels=levels, specialties=specs,
            offers_sibling=bool(sib60), price_45=p45 and p45 * 100, price_60=p60 * 100, price_90=p90 and p90 * 100,
            sibling_price_60=sib60 and sib60 * 100, booking_mode=mode,
            home_zip=zip_code, home_lat=lat, home_lng=lng, travel_radius_miles=radius, allows_family_location=i % 3 == 0,
            confirms_18_plus=True, school_approval_attested=True, on_f1_visa=False, no_facilities_attested=True,
            bg_status=CoachProfile.BGStatus.CLEAR, bg_completed_on=self.today - timedelta(days=100 - i),
            bg_expires_on=self.today + timedelta(days=265 + i),
            roster_verified=True, id_verified=True, safesport_completed_on=self.today - timedelta(days=110),
            stripe_account_id=f"acct_sim_{1000 + i}", payouts_enabled=True,
            is_featured=bool(featured), featured_highlight=featured, featured_order=i,
        )
        c.photo.save(f"{first.lower()}.png", initials_photo(first, last, ["#0d6b47", "#1f4e79", "#7a3e9d", "#a14a1f", "#2d6a75"][i % 5]), save=False)
        c.save()
        CoachProfile.objects.filter(pk=c.pk).update(created_at=joined)
        User.objects.filter(pk=u.pk).update(date_joined=joined)
        for name, addr, city, state, fz in FIELDS[zip_code]:
            info = zip_info(fz) or {}
            Field.objects.create(coach=c, name=name, address=addr, city=city, state=state, zip_code=fz,
                                 county=info.get("county", ""), lat=info.get("lat"), lng=info.get("lng"))
        # Weekday evenings plus weekend mornings, varied per coach.
        days = [(0, 2, 4), (1, 3), (0, 1, 3), (2, 4), (1, 2, 3)][i % 5]
        for wd in days:
            AvailabilityRule.objects.create(coach=c, weekday=wd, start_time=time(16, 0), end_time=time(20, 0))
        AvailabilityRule.objects.create(coach=c, weekday=5 if i % 2 == 0 else 6, start_time=time(8, 0), end_time=time(13, 0))
        if i % 2 == 0:
            AvailabilityRule.objects.create(coach=c, weekday=6 if i % 2 == 0 else 5, start_time=time(14, 0), end_time=time(17, 0))
        # Training clearance and screening (Dec 6): every demo coach is cleared and fully screened; most are current
        # players shown anonymously, a few have school confirmation for a named NIL profile, one is a former player.
        screen(u, self.owner, days_ago=100 - i, conference=CONFERENCES.get(uni, ""), training=True,
               named=i in (0, 4, 8), school_cleared=i in (0, 4, 8), playing_status="former" if i == 9 else None)
        c.sync_packs()
        return c

    def applicants(self):
        """One application waiting for owner review, one still in progress."""
        u = User.objects.create_user(email="coach@example.com", password=DEMO_PASSWORD, role=User.Role.COACH,
                                     first_name="Tyler", last_name="Nguyen", email_verified=True, phone="+17035552200")
        self.accept_all(u)
        lat, lng = zip_point("22314")
        c = CoachProfile.objects.create(
            user=u, status=CoachProfile.Status.SUBMITTED, submitted_at=self.now - timedelta(days=2), gender="man",
            university=UNIVERSITIES["GW"], team="mens", class_year="Junior", position="MID",
            roster_url="https://example.com/rosters/gw-mens-soccer#tyler-nguyen", bio=BIOS["MID"], levels="recreational,travel",
            specialties="passing,first_touch", age_min=7, age_max=14, price_60=7000, home_zip="22314", home_lat=lat, home_lng=lng,
            confirms_18_plus=True, school_approval_attested=True, on_f1_visa=False, no_facilities_attested=True,
            safesport_completed_on=self.today - timedelta(days=20), stripe_account_id="acct_sim_2200", payouts_enabled=True,
            bg_status=CoachProfile.BGStatus.PENDING,
        )
        c.photo.save("tyler.png", initials_photo("Tyler", "Nguyen", "#5b6770"))
        Field.objects.create(coach=c, name="Simpson Stadium Park", address="426 E Monroe Ave", city="Alexandria", state="VA", zip_code="22301", lat=38.82, lng=-77.05)
        AvailabilityRule.objects.create(coach=c, weekday=1, start_time=time(16), end_time=time(19))
        AvailabilityRule.objects.create(coach=c, weekday=5, start_time=time(9), end_time=time(12))

        u2 = User.objects.create_user(email="new.coach@example.com", password=DEMO_PASSWORD, role=User.Role.COACH,
                                      first_name="Brianna", last_name="Lewis", email_verified=True)
        self.accept_all(u2)
        CoachProfile.objects.create(user=u2, university=UNIVERSITIES["UMBC"], team="womens", position="DEF")

    # ------------------------------------------------------------------ families
    def make_family(self, i, row):
        first, last, email, zip_code, kids = row
        joined = self.now - timedelta(days=75 - i * 12)
        u = User.objects.create_user(email=email, password=DEMO_PASSWORD, role=User.Role.FAMILY, first_name=first, last_name=last,
                                     email_verified=True, phone=f"+1571555{3000 + i:04d}", sms_opt_in=i == 0)
        User.objects.filter(pk=u.pk).update(date_joined=joined)
        self.accept_all(u)
        fam = FamilyProfile.objects.create(user=u, zip_code=zip_code, saved_card_brand="Visa", saved_card_last4="4242")
        FamilyProfile.objects.filter(pk=fam.pk).update(created_at=joined)
        for kid_first, by, g, level, pos in kids:
            p = Player.objects.create(family=fam, first_name=kid_first, last_name=last, birth_year=by, gender=g, level=level, position=pos,
                                      club="Arlington Soccer Association" if i == 0 else "", goals="Get more confident on the ball and make the travel team.",
                                      emergency_contact_name=f"{first} {last}", emergency_contact_phone=f"+1571555{3000 + i:04d}")
            if kid_first == "Ava":
                p.medical_notes = "Mild asthma. Inhaler in the blue bag."
                p.save()
            services.sign_waivers(p, u, f"{first} {last}", photo_consent=i % 2 == 0, ip="127.0.0.1")
        return fam

    # ------------------------------------------------------------------ past sessions with money and reviews
    def past_booking(self, fam, coach, player, start, status=S.COMPLETED, review=None, reply="", length=60):
        """A session that already happened, paid by direct charge on the coach's own Stripe account."""
        price = coach.price_for("one_on_one", length)
        sp = single_split(price, self.site)
        field = coach.fields.first()
        b = Booking.objects.create(
            coach=coach, family=fam, player=player, start=start, end=start + timedelta(minutes=length), length_minutes=length,
            field=field, location_label=f"{field.name}, {field.city} {field.state}", status=status,
            price_cents=price, fee_cents=sp.fee_cents, processing_fee_cents=sp.processing_cents, application_fee_cents=sp.application_fee_cents,
            total_cents=sp.total_cents, coach_share_cents=price, charged_cents=sp.total_cents,
            payment_ref=f"ch_sim_{random.randint(10**8, 10**9)}", confirmed_at=start - timedelta(days=3),
        )
        booked = start - timedelta(days=3)
        Booking.objects.filter(pk=b.pk).update(created_at=booked)
        tx = services._txn(T.CHARGE, sp.total_cents, booking=b, ref=b.payment_ref, fee=sp.application_fee_cents, processing=sp.processing_cents,
                           player=sp.player_receives_cents, last4="4242", note="Training session")
        PaymentTransaction.objects.filter(pk=tx.pk).update(created_at=booked)
        if status == S.COMPLETED:
            b.completed_at = start + timedelta(minutes=length + 20)
            b.issue_window_ends_at = b.completed_at + timedelta(hours=self.site.issue_window_hours)
            b.save()
        if review:
            r = Review.objects.create(booking=b, coach=coach, family=fam, stars=review[0], text=review[1],
                                      coach_reply=reply, coach_replied_at=b.completed_at + timedelta(days=1) if reply else None)
            Review.objects.filter(pk=r.pk).update(created_at=b.completed_at + timedelta(hours=20))
        return b

    def history(self):
        fams = self.families
        plan = {  # coach index -> list of (family index, player index, weeks ago, stars)
            0: [(0, 0, 9, 5), (1, 0, 7, 5), (0, 0, 5, 5), (4, 0, 3, 4)],
            1: [(4, 0, 8, 5), (3, 1, 4, 5)],
            2: [(2, 0, 6, 5), (2, 0, 4, 5), (2, 0, 2, 5)],
            3: [(3, 0, 5, 4), (1, 0, 3, 5)],
            4: [(0, 1, 6, 5), (3, 1, 2, 4)],
            5: [(1, 0, 9, 4), (1, 0, 6, 5), (4, 0, 1, 5)],
            7: [(3, 0, 7, 5)],
            8: [(0, 0, 8, 5), (2, 0, 5, 4), (1, 0, 2, 5)],
            # coaches 6 and 9 have no reviews yet: they show "New" in search
        }
        n = 0
        for ci, rows in plan.items():
            coach = self.coaches[ci]
            for fi, pi, weeks, stars in rows:
                fam = fams[fi]
                player = list(fam.players.order_by("id"))[pi]
                day = self.today - timedelta(weeks=weeks, days=(ci + fi) % 5)
                text = REVIEW_TEXTS[n % len(REVIEW_TEXTS)]
                reply = "Thank you! It was a great session. See you next time." if n % 3 == 0 else ""
                self.past_booking(fam, coach, player, local(day, 17), review=(stars, text), reply=reply)
                n += 1
        # A completed session from last week that hasn't been reviewed yet (the parent can still review it).
        b = self.past_booking(fams[0], self.coaches[0], fams[0].players.get(first_name="Ava"), local(self.today - timedelta(days=4), 17))
        # A session still inside its issue window (the family can report a problem).
        self.past_booking(fams[1], self.coaches[5], fams[1].players.first(), local(self.today - timedelta(days=1), 17), status=S.COMPLETED)
        # A family cancellation more than 24 hours ahead: full refund.
        c = self.past_booking(fams[4], self.coaches[1], fams[4].players.first(), local(self.today - timedelta(days=10), 18), status=S.CANCELLED)
        Booking.objects.filter(pk=c.pk).update(cancelled_at=c.start - timedelta(days=2), cancelled_by=fams[4].user,
                                               cancel_kind=Booking.CancelKind.FAMILY_EARLY, cancel_reason="Tournament moved to that weekend",
                                               status=S.CANCELLED)
        c.refresh_from_db()
        services._refund_direct(c, c.total_cents, by=fams[4].user, note="Family cancelled in time: full refund")
        c.coach_share_cents = 0
        c.save()
        PaymentTransaction.objects.filter(booking=c, kind__in=[T.REFUND, T.PROCESSING_CREDIT]).update(created_at=c.start - timedelta(days=2))
        # NIL (F-31): flags for families whose payments to one player reached $600 earlier; the older ones are already reported
        for f in nil.backfill():
            if f.due_on < self.today:
                NILFlag.objects.filter(pk=f.pk).update(status=NILFlag.Status.REPORTED, reported_on=f.due_on - timedelta(days=2),
                                                       report_ref=f"NILGO-DEMO-{f.pk:04d}", resolved_by=self.owner)
        for coach in self.coaches:
            services.recompute_rating(coach)

    # ------------------------------------------------------------------ upcoming sessions through the real booking service
    def book(self, fam, coach, player, nth=0, length=60, **kw):
        slots = next_open(coach, n=nth + 1, length=length)
        if len(slots) <= nth:
            return None
        card = get_gateway().tokenize("4242424242424242", "12/30", "123")
        with transaction.atomic():
            return services.create_booking(family=fam, coach=coach, player=player, start=slots[nth], length=length,
                                           field=coach.fields.first(), card=card, actor=fam.user, **kw)

    def upcoming(self):
        rachel = self.families[0]
        ava, leo = rachel.players.order_by("id")
        self.book(rachel, self.coaches[0], ava, nth=1, note="Ava wants to work on her weak foot.")
        # A pack of 4 with Sofia: one session already booked from the pack.
        offer = self.coaches[4].package_offers.get(kind="small")
        self.book(rachel, self.coaches[4], leo, nth=2, option="buy_package", offer=offer, package_any_player=True)
        # A request waiting for the coach (Daniel uses request-to-book).
        self.book(self.families[3], self.coaches[3], self.families[3].players.order_by("id").first(), nth=0, note="Center back, trying out for varsity.")
        self.book(self.families[1], self.coaches[5], self.families[1].players.first(), nth=3)
        self.book(self.families[2], self.coaches[2], self.families[2].players.first(), nth=1)

    # ------------------------------------------------------------------ messages, queues and flags
    def extras(self):
        rachel = self.families[0]
        t = Thread.objects.create(family=rachel, coach=self.coaches[8])
        msgs = [
            (rachel.user, "Hi Hannah! Ava (U11, travel) is trying out for a higher team in the spring. Do you work on 1v1 attacking?", False),
            (self.coaches[8].user, "Hi Rachel! Yes, that's my favorite thing to coach. I usually start with ball mastery and then go live 1v1s.", False),
            (rachel.user, "Great. Easier to text me at 571-555-3000 if that works", True),
            (self.coaches[8].user, "Happy to chat here for now. Once you book, we'll be able to share numbers. Saturday mornings work best for me.", False),
        ]
        from messaging.masking import flags as msg_flags

        msgs.append((rachel.user, "Also, could we just pay you on Venmo for the next ones? Saves the fees.", True))
        for k, (sender, body, masked) in enumerate(msgs):
            reasons = msg_flags(body)
            m = Message.objects.create(thread=t, sender=sender, body=body, contained_contact_info=masked,
                                       read_at=self.now if k < 3 else None, flag_reasons=", ".join(reasons),
                                       review=(Message.Review.OK if k == 2 else Message.Review.OPEN) if reasons else "")
            Message.objects.filter(pk=m.pk).update(created_at=self.now - timedelta(hours=30 - k * 3))
        t.last_message_at = self.now - timedelta(hours=18)
        t.save()

        ConcernReport.objects.create(name="Jennifer Walsh", email="jen.w@example.com", reporter=self.families[4].user,
                                     category=ConcernReport.Category.BOOKING, about_coach=self.coaches[1],
                                     description="The field we booked at was locked when we arrived. Coach Luis moved us to another park nearby, "
                                                 "but please make sure the field listing is up to date.")
        flagged = self.coaches[7]
        flagged.edits_flagged = True
        flagged.edits_flagged_fields = "bio"
        flagged.save(update_fields=["edits_flagged", "edits_flagged_fields"])
        # One coach's annual screening runs out soon, to show the renewal warning (F-12: re-checked every year).
        screen(self.coaches[6].user, self.owner, days_ago=344, conference=CONFERENCES.get("GMU", ""), training=True)
        self.families[2].credit_cents = 2500
        self.families[2].save(update_fields=["credit_cents"])

    def report(self):
        code = pyotp.TOTP(OWNER_TOTP_SECRET).now()
        w = self.stdout.write
        w(self.style.SUCCESS("Demo data loaded. Everyone here is fictional."))
        w(f"\nPassword for every demo login: {DEMO_PASSWORD}\n")
        w("  Parent:            parent@example.com")
        w("  Coach (approved):  maya.okafor@example.com")
        w("  Coach (applying):  coach@example.com")
        w("  Mentor:            kayla.brooks@example.com")
        w("  Mentor (applying): mentor.applicant@example.com")
        w("  Owner:             owner@example.com")
        w(f"\nOwner two-step code: add this key to an authenticator app: {OWNER_TOTP_SECRET}")
        w(f"(the code right now is {code}; it changes every 30 seconds)")
        w("\nTest cards: 4242 4242 4242 4242 succeeds, 4000 0000 0000 0002 is declined. Any future expiry and any CVC.")
