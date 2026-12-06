"""Demo data for the mentorship marketplace, loaded by `manage.py seed_demo`.

Every mentor, family and review here is fictional. Money moves through the simulated gateway and the
same services the site uses, so the ledger, commission split, payouts and refunds are all real records.
"""
import uuid
from datetime import time, timedelta

from django.db.models import F
from django.utils import timezone

from accounts.models import User
from bookings.models import PaymentTransaction
from messaging.models import Message, Thread

from . import services, slots
from .mentor_views import TEMPLATES
from .models import (
    ActionItem, BookingEvent, DevelopmentGoal, FavoriteMentor, MentorAvailabilityRule, MentorCredential, MentorFeedback,
    MentorPackage, MentorProfile, MentorReview, MentorshipBooking, MentorshipCategory, VideoSubmission,
)

B = MentorshipBooking
CARD = {"token": "saved", "last4": "4242", "brand": "Visa"}
STAMPS = ["start", "end", "due_at", "created_at", "confirmed_at", "paid_at", "submitted_at", "completed_at", "payout_hold_until",
          "paid_out_at", "request_expires_at", "payment_expires_at", "cancelled_at", "dispute_opened_at", "dispute_resolved_at"]

# first, last, tz, college, division, status, team, position, grad_year, years, color, headline, categories, mode, prices(30, 60), specials
MENTORS = [
    ("Kayla", "Brooks", "America/New_York", "Georgetown University", "ncaa_d1", "current", "Georgetown Women's Soccer", "CM", 2027, 15, "#1f6f4a",
     "D1 central midfielder · film breakdowns and the college jump", ["in-game-breakdown", "college-lifestyle", "training-development"],
     "instant", (40, 70), [("full_game", 120), ("qa", 40)]),
    ("Darius", "Hill", "America/New_York", "University of Maryland", "ncaa_d1", "former", "Maryland Men's Soccer", "CB", 2022, 18, "#7a3b2e",
     "Former D1 center back · recruiting and defending", ["college-pathway", "career-advice", "training-development"],
     "request", (45, 80), [("recruiting", 95)]),
    ("Sofia", "Ramirez", "America/Los_Angeles", "University of California, Los Angeles", "ncaa_d1", "current", "UCLA Women's Soccer", "ST", 2026, 16, "#2f4f8f",
     "D1 striker · highlight film that gets noticed", ["highlight-film", "in-game-breakdown"],
     "instant", (45, 75), [("highlight", 80), ("full_game", 130)]),
    ("Ethan", "Park", "America/Chicago", "Grand Valley State University", "ncaa_d2", "former", "Grand Valley Men's Soccer", "GK", 2021, 17, "#5b4a8a",
     "Former D2 goalkeeper · keeper training and finding the right fit", ["training-development", "college-pathway"],
     "instant", (35, 60), [("development", 65)]),
    ("Jada", "Thompson", "America/New_York", "Virginia Tech", "ncaa_d1", "former", "Virginia Tech Women's Soccer", "W", 2020, 19, "#8a5a1f",
     "Former D1 winger · confidence, 1v1s and life after college soccer", ["career-advice", "college-lifestyle", "training-development"],
     "instant", (40, 70), [("evaluation", 150)]),
    ("Liam", "O'Connor", "America/New_York", "Johns Hopkins University", "ncaa_d3", "current", "Johns Hopkins Men's Soccer", "AM", 2027, 14, "#2e6b6b",
     "D3 attacking midfielder · balancing academics and a college roster", ["college-lifestyle", "college-pathway"],
     "instant", (30, 55), [("qa", 30)]),
]

BIOS = {
    "Kayla": "I started at a small rec club in Fairfax and worked my way to an ECNL team and then a D1 roster. I love breaking down film with "
             "younger players: where to stand, when to scan, and how to make the simple pass look easy. I'll be honest about what college soccer "
             "really asks of you, on and off the field.",
    "Darius": "Four years as a starting center back taught me how much happens before a ball is ever kicked: organizing a back line, reading "
              "the game, and handling pressure. I also went through recruiting without much guidance, so I help families understand timelines, "
              "divisions and how to reach out to coaches the right way.",
    "Sofia": "Strikers live and die by what's on film. I help players build highlight reels that show decision-making, not just goals, and I "
             "break down finishing, movement in the box and pressing from the front. I'm on the West Coast, so evening sessions in the East work well.",
    "Ethan": "Goalkeeping is its own sport. I coach footwork, handling, distribution and the mental side of making mistakes in front of everyone. "
             "I also talk honestly about D2 as a great option and how to find a program where you'll actually play.",
    "Jada": "After four years in the ACC I moved into coaching and a career in sports marketing. I mentor wingers on 1v1 confidence and help "
            "older players think about what comes after their playing days.",
    "Liam": "I chose D3 so I could study engineering and still play at a high level. If you're weighing academics against soccer, or want to know "
            "what a week as a student-athlete actually looks like, I'm happy to share everything.",
}

EXPERIENCE = {
    "Kayla": "2023–present Georgetown University (NCAA D1)\n2019–2023 Virginia Development Academy ECNL\nHigh school varsity captain",
    "Darius": "2018–2022 University of Maryland (NCAA D1), 71 appearances\n2014–2018 Bethesda SC academy",
    "Sofia": "2022–present UCLA (NCAA D1)\n2016–2022 So Cal Blues ECNL",
    "Ethan": "2017–2021 Grand Valley State University (NCAA D2)\n2013–2017 Chicago Fire Juniors",
    "Jada": "2016–2020 Virginia Tech (NCAA D1)\n2012–2016 McLean Youth Soccer ECNL",
    "Liam": "2023–present Johns Hopkins University (NCAA D3)\n2019–2023 Baltimore Celtic SC",
}

ACHIEVEMENTS = {
    "Kayla": "Conference All-Freshman Team\nTeam captain, senior year of high school",
    "Darius": "Team captain (2021)\nAcademic All-Conference",
    "Sofia": "Two-time team leading scorer in club soccer",
    "Ethan": "Conference Goalkeeper of the Week (three times)",
    "Jada": "All-Conference Second Team\n12 career assists",
    "Liam": "Academic All-Conference\nStarted 18 games as a sophomore",
}

REVIEWS = [
    (5, "Our daughter came out of the session with three clear things to work on and a lot more confidence. Worth every minute.", 5, 5, 5),
    (5, "Honest, kind and very specific. The timestamps in the written feedback made it easy to rewatch the game together.", 5, 5, 4),
    (4, "Really helpful perspective on what college coaches look for. We'd love a little more time on the recruiting emails next time.", 4, 5, 4),
    (5, "My son listened to every word because it came from a real college player. Booking again before the spring season.", 5, 5, 5),
    (5, "Clear, organized and encouraging. The training plan is already on our fridge.", 5, 4, 5),
    (4, "Great session. Started a few minutes late but stayed over to make up for it.", 4, 4, 4),
]


class Seeder:
    def __init__(self, families, owner, photo_fn, accept_fn):
        self.families, self.owner, self.photo, self.accept = families, owner, photo_fn, accept_fn
        self.now = timezone.now()
        self.cats = {c.slug: c for c in MentorshipCategory.objects.all()}
        self.review_i = 0

    # ---------------------------------------------------------------- people
    def mentor(self, i, row):
        (first, last, tz, college, division, status, team, pos, grad, years, color, headline, cats, mode, prices, specials) = row
        u = User.objects.create_user(email=f"{first.lower()}.{last.lower().replace(chr(39), '')}@example.com", password=self.password,
                                     role=User.Role.MENTOR, first_name=first, last_name=last, email_verified=True, timezone=tz)
        self.accept(u)
        m = MentorProfile(
            user=u, status=MentorProfile.Status.APPROVED, submitted_at=self.now - timedelta(days=140 - i * 6),
            reviewed_at=self.now - timedelta(days=135 - i * 6), reviewed_by=self.owner, approved_at=self.now - timedelta(days=135 - i * 6),
            headline=headline, college=college, division=division, playing_status=status, team=team, position=pos, grad_year=grad,
            years_playing=years, playing_experience=EXPERIENCE[first], achievements=ACHIEVEMENTS[first], bio=BIOS[first],
            city={"America/Los_Angeles": "Los Angeles", "America/Chicago": "Chicago"}.get(tz, "Arlington"),
            state={"America/Los_Angeles": "CA", "America/Chicago": "IL"}.get(tz, "VA"),
            credentials_verified=True, credentials_verified_at=self.now - timedelta(days=136 - i * 6), bg_status=MentorProfile.BackgroundCheck.CLEAR,
            bg_completed_on=(self.now - timedelta(days=136 - i * 6)).date(), featured=i < 3, timezone=tz, booking_mode=mode,
            min_notice_hours=12, meeting_link=f"https://meet.example.com/{first.lower()}-{last.lower().replace(chr(39), '')}",
            specialties={"Kayla": "scanning, playing under pressure", "Darius": "defending 1v1, organizing a back line",
                         "Sofia": "finishing, movement in the box", "Ethan": "goalkeeper footwork, distribution",
                         "Jada": "1v1 attacking, confidence", "Liam": "time management, D3 recruiting"}[first],
        )
        m.photo.save(f"mentor-{first.lower()}.png", self.photo(first, last, color), save=False)
        m.save()
        m.categories.set([self.cats[s] for s in cats if s in self.cats])
        MentorCredential.objects.create(mentor=m, kind=MentorCredential.Kind.ROSTER, title="Official roster page",
                                        url="https://example.com/roster", verified=True, verified_by=self.owner, verified_at=m.credentials_verified_at)
        p30, p60 = prices
        self.package(m, "live_30", price=p30)
        self.package(m, "live_60", price=p60)
        for key, price in specials:
            self.package(m, key, price=price)
        days = [0, 1, 2, 3, 5] if i % 2 == 0 else [0, 2, 3, 4, 5]
        for wd in days:
            if wd == 5:
                MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(9), end_time=time(13))
            else:
                MentorAvailabilityRule.objects.create(mentor=m, weekday=wd, start_time=time(16), end_time=time(21))
        services.connect_payouts(m, self.owner)
        return m

    def package(self, m, key, price):
        t = dict(TEMPLATES[key])
        t.pop("price")
        cat = {"recruiting": "college-pathway", "full_game": "in-game-breakdown", "highlight": "highlight-film",
               "development": "training-development", "qa": "college-lifestyle", "evaluation": "in-game-breakdown"}.get(key)
        return MentorPackage.objects.create(mentor=m, price_cents=price * 100, category=self.cats.get(cat) if cat else None,
                                            accepts_footage=t.get("format") == "async", order=0 if key.startswith("live") else 5, **t)

    def applicant(self):
        u = User.objects.create_user(email="mentor.applicant@example.com", password=self.password, role=User.Role.MENTOR,
                                     first_name="Ryan", last_name="Chen", email_verified=True)
        self.accept(u)
        m = MentorProfile(user=u, status=MentorProfile.Status.PENDING, submitted_at=self.now - timedelta(days=1),
                          headline="D1 fullback · defending wide and getting forward", college="George Mason University", division="ncaa_d1",
                          playing_status="current", team="George Mason Men's Soccer", position="FB", grad_year=2027, years_playing=13,
                          bio="I play outside back at George Mason and grew up playing in Northern Virginia. I'd love to help younger fullbacks with "
                              "positioning, overlapping runs and what college coaches expect from wide defenders.",
                          city="Fairfax", state="VA", roster_url="https://example.com/roster", bg_status=MentorProfile.BackgroundCheck.PENDING)
        m.photo.save("mentor-ryan.png", self.photo("Ryan", "Chen", "#3d5a80"), save=False)
        m.save()
        m.categories.set([self.cats["training-development"]])
        MentorCredential.objects.create(mentor=m, kind=MentorCredential.Kind.ROSTER, title="Roster or stats page", url="https://example.com/roster")
        self.package(m, "live_30", 35)
        self.package(m, "live_60", 60)
        services.accept_mentor_agreement(u)
        return m

    # ---------------------------------------------------------------- bookings
    def _rewind(self, b, since, delta):
        b.refresh_from_db()
        upd = {f: getattr(b, f) + delta for f in STAMPS if getattr(b, f) and getattr(b, f) >= since}
        if upd:
            B.objects.filter(pk=b.pk).update(**upd)
        for model, field in [(PaymentTransaction, "created_at"), (BookingEvent, "created_at"), (MentorReview, "created_at"),
                             (MentorReview, "replied_at"), (MentorFeedback, "delivered_at"), (VideoSubmission, "created_at")]:
            key = "mentorship_booking" if model is PaymentTransaction else "booking"
            model.objects.filter(**{key: b, f"{field}__gte": since}).update(**{field: F(field) + delta})
        b.refresh_from_db()

    def book(self, fam, player, pkg, goals="", questions="", accept=True, days_out=0):
        start = None
        if pkg.is_live:
            after = timezone.now() + timedelta(days=days_out) if days_out else None
            start = slots.next_open(pkg.mentor, pkg.duration_minutes, n=1, after=after)[0]
        b = services.create_booking(family=fam, player=player, package=pkg, card=CARD, actor=fam.user, start=start,
                                    goals=goals, questions=questions, idempotency_key=uuid.uuid4().hex)
        if accept and b.status == B.Status.REQUESTED:
            services.accept_request(b, pkg.mentor.user)
            b.refresh_from_db()
        return b

    def feedback(self, b, deliver=True, rich=False):
        fb = MentorFeedback(
            summary="You read the game well and you're brave on the ball. The next step is speed of thought: deciding before the ball arrives.",
            strengths="Comfortable receiving under pressure\nGreat attitude after mistakes\nGood weak-foot passing range",
            improvements="Scan earlier, twice before every first touch\nBody shape: open up to the field when receiving\nCommunicate more with the back line",
            timestamps="04:12 Great check-in run, but the first touch goes back toward pressure\n17:45 Excellent switch of play: do this more\n"
                       "33:20 Ball-watching here; the runner gets in behind\n58:05 Smart foul to stop the counter" if rich else "",
            recommendations="Wall passes: 100 each foot, 3 times a week\nWatch one pro game a week and count how often the 6 scans\n"
                            "Ask your coach for feedback on your body shape" if rich else "Scan twice before every first touch in training this week",
        )
        services.save_feedback(b, b.mentor.user, fb, deliver=deliver)

    def review(self, b, reply=True):
        rating, text, c, a, v = REVIEWS[self.review_i % len(REVIEWS)]
        self.review_i += 1
        r = services.leave_review(b, b.family.user, rating, text, c, a, v)
        if reply:
            services.reply_to_review(r, b.mentor.user, f"Thank you! It was great working with {b.player.first_name}. Keep it up!")

    def pay(self, b):
        B.objects.filter(pk=b.pk).update(payout_hold_until=timezone.now() - timedelta(seconds=1))
        b.refresh_from_db()
        services.pay_mentor(b)

    def past_live(self, fam, player, pkg, days_ago, review=True, pay=True, rich=False, goals=""):
        t0 = timezone.now()
        b = self.book(fam, player, pkg, goals=goals)
        when = (self.now - timedelta(days=days_ago)).replace(minute=0, second=0, microsecond=0)
        self._rewind(b, t0 - timedelta(seconds=1), when - b.start)
        t1 = timezone.now()
        services.mark_complete(b, b.mentor.user)
        b.refresh_from_db()
        self.feedback(b, rich=rich)
        if review:
            self.review(b)
        if pay:
            self.pay(b)
        self._rewind(b, t1, (when + timedelta(hours=2)) - timezone.now())
        if pay:
            b.refresh_from_db()
            B.objects.filter(pk=b.pk).update(payout_hold_until=b.completed_at + timedelta(hours=48), paid_out_at=b.completed_at + timedelta(hours=48))
            PaymentTransaction.objects.filter(mentorship_booking=b, kind=PaymentTransaction.Kind.TRANSFER).update(created_at=b.completed_at + timedelta(hours=48))
        return b

    def past_review(self, fam, player, pkg, days_ago, review=True, pay=True, rich=True, goals=""):
        t0 = timezone.now()
        b = self.book(fam, player, pkg, goals=goals)
        VideoSubmission.objects.create(booking=b, uploaded_by=fam.user, kind=VideoSubmission.Kind.GAME, title="League game, second half",
                                       notes="I'm number 8 in white.", link_url="https://example.com/video/private-game")
        services.submit_for_review(b, fam.user)
        services.start_review(b, b.mentor.user)
        b.refresh_from_db()
        self.feedback(b, rich=rich)
        if review:
            self.review(b)
        if pay:
            self.pay(b)
        self._rewind(b, t0 - timedelta(seconds=1), (self.now - timedelta(days=days_ago)) - timezone.now())
        return b

    # ---------------------------------------------------------------- the whole demo
    def run(self, password):
        self.password = password
        mentors = [self.mentor(i, row) for i, row in enumerate(MENTORS)]
        kayla, darius, sofia, ethan, jada, liam = mentors
        self.applicant()
        pk = {m.first_name: {p.kind if p.kind != "specialized" else p.title: p for p in m.packages.all()} for m in mentors}
        rachel, marcus, christine, david, jennifer = self.families
        ava, eli, mia, mateo, noah = (rachel.players.get(first_name="Ava"), marcus.players.first(), christine.players.first(),
                                      david.players.get(first_name="Mateo"), jennifer.players.first())

        # History across the last four months, for reviews and the owner's monthly revenue table
        history = [
            (marcus, eli, kayla, "live_60", 112), (david, mateo, darius, "live_60", 104), (christine, mia, ethan, "live_30", 96),
            (jennifer, noah, sofia, "live_30", 88), (marcus, eli, jada, "live_60", 75), (david, mateo, liam, "live_30", 63),
            (christine, mia, ethan, "live_60", 52), (jennifer, noah, kayla, "live_30", 41), (marcus, eli, darius, "live_30", 33),
            (david, mateo, sofia, "live_60", 26), (christine, mia, jada, "live_30", 18), (jennifer, noah, liam, "live_60", 11),
        ]
        for fam, player, m, kind, days in history:
            self.past_live(fam, player, pk[m.first_name][kind], days)
        self.past_review(david, mateo, pk["Sofia"]["Highlight Film Review"], 58)
        self.past_review(marcus, eli, pk["Kayla"]["Full-Game Film Analysis"], 30)
        self.past_review(christine, mia, pk["Jada"]["Complete Player Evaluation"], 21, review=False)

        # parent@example.com: a full picture in every tab
        b = self.past_live(rachel, ava, pk["Darius"]["College Recruiting Consultation"], 20, rich=True,
                           goals="Ava wants to understand when recruiting really starts and what she should be doing now.")
        self.past_review(rachel, ava, pk["Kayla"]["Full-Game Film Analysis"], 45)
        self.book(rachel, ava, pk["Kayla"]["live_60"], goals="Playing as a 6 against teams that press high. How do I find space?",
                  questions="What did your weekly training look like in high school?")
        h = self.book(rachel, ava, pk["Sofia"]["Highlight Film Review"], goals="First highlight video for ID camps this summer.")
        VideoSubmission.objects.create(booking=h, uploaded_by=rachel.user, kind=VideoSubmission.Kind.HIGHLIGHT, title="Fall season highlights",
                                       notes="Clips are in date order. Is 4 minutes too long?", link_url="https://example.com/video/ava-highlights")
        services.submit_for_review(h, rachel.user)
        services.start_review(h, sofia.user)
        FavoriteMentor.objects.create(family=rachel, mentor=ethan)
        FavoriteMentor.objects.create(family=rachel, mentor=kayla)
        g = DevelopmentGoal.objects.create(family=rachel, player=ava, title="Start for the U12 travel team in the spring",
                                           detail="Focus: first touch under pressure and scanning.", target_date=self.now.date() + timedelta(days=120))
        DevelopmentGoal.objects.create(family=rachel, player=ava, title="Make a highlight video for summer ID camps",
                                       target_date=self.now.date() + timedelta(days=200))
        for text in MentorFeedback.objects.get(booking=b).recommendation_list[:2]:
            ActionItem.objects.create(family=rachel, player=ava, booking=b, goal=g, text=text, from_mentor=True)
        ActionItem.objects.create(family=rachel, player=ava, text="Juggle 50 in a row, both feet", done_at=self.now - timedelta(days=3))
        t = Thread.objects.create(family=rachel, mentor=kayla)
        for k, (sender, body) in enumerate([
            (rachel.user, "Hi Kayla! Ava plays the 6 for her travel team. Would a 60-minute session be the right fit before her spring tryouts?"),
            (kayla.user, "Hi Rachel! Yes, 60 minutes gives us time to watch a few clips together and build a plan. Send any game footage you have."),
        ]):
            msg = Message.objects.create(thread=t, sender=sender, body=body, read_at=self.now)
            Message.objects.filter(pk=msg.pk).update(created_at=self.now - timedelta(hours=50 - k * 4))
        t.last_message_at = self.now - timedelta(hours=46)
        t.save()

        # Things in flight for the mentor and owner dashboards
        self.book(marcus, eli, pk["Darius"]["live_30"], goals="Questions about D1 vs D2 for a 2030 grad.", accept=False)  # waits for Darius
        self.book(jennifer, noah, pk["Kayla"]["live_30"], goals="Shooting with my weak foot.")
        w = self.book(christine, mia, pk["Kayla"]["Full-Game Film Analysis"], goals="Keeper distribution in our last league game.")
        VideoSubmission.objects.create(booking=w, uploaded_by=christine.user, kind=VideoSubmission.Kind.GAME, title="League game vs. Bethesda",
                                       link_url="https://example.com/video/mia-game")
        services.submit_for_review(w, christine.user)
        c = self.book(david, mateo, pk["Ethan"]["live_60"], days_out=4)
        services.cancel_booking(c, david.user, reason="Schedule conflict with a tournament")
        refunded = self.past_live(jennifer, noah, pk["Jada"]["live_30"], 6)
        services.owner_refund(refunded, self.owner, 1500, "Session started 15 minutes late (goodwill refund)")
        disputed = self.past_review(david, mateo, pk["Sofia"]["Full-Game Film Analysis"], 0, review=False, pay=False)
        disputed.refresh_from_db()
        if services.can_dispute(disputed):
            services.open_dispute(disputed, david.user, "The written feedback was very short and didn't cover the questions we sent.")

        for m in mentors:
            services.refresh_stats(m)
        return mentors


def load(families, owner, photo_fn, accept_fn, password):
    return Seeder(families, owner, photo_fn, accept_fn).run(password)
