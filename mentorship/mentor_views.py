"""The mentor dashboard: overview, profile, services, calendar, bookings, submissions, earnings and reviews.

Mentors only ever see their own records. They cannot see or change the platform commission: it is
shown to them read-only so they know what they will earn.
"""
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from bookings.models import PaymentTransaction
from bookings.payments import get_gateway
from core.models import SiteSettings
from core.timezones import short_label

from . import services
from .forms import AvailabilityRuleForm, BlockedDateForm, MentorProfileForm, MentorSettingsForm, PackageForm
from .models import MentorAvailabilityRule, MentorBlockedDate, MentorPackage, MentorProfile, MentorReview, MentorshipBooking
from .pricing import quote

B = MentorshipBooking
S = MentorshipBooking.Status
PO = MentorshipBooking.PayoutStatus


def mentor_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        m = MentorProfile.objects.filter(user=request.user).select_related("user").first()
        if not m:
            if request.user.is_coach:
                messages.info(request, "Share what you know with younger players: apply to mentor below.")
                return redirect("mentorship:apply")
            raise PermissionDenied
        if request.method == "POST" and getattr(request, "viewing_as", False):
            raise PermissionDenied
        request.mentor = m
        return view(request, *args, **kwargs)

    return wrapped


def setup_steps(m):
    pk = set(m.packages.filter(is_active=True).values_list("kind", flat=True))
    return [
        ("Add a profile picture and bio", bool(m.photo and len(m.bio) >= 80), reverse("mentorship:mentor_profile")),
        ("Create your 30-minute session", "live_30" in pk, reverse("mentorship:mentor_services")),
        ("Create your 60-minute session", "live_60" in pk, reverse("mentorship:mentor_services")),
        ("Set your weekly availability", m.availability_rules.exists(), reverse("mentorship:mentor_calendar")),
        ("Add your video meeting link", bool(m.meeting_link), reverse("mentorship:mentor_calendar") + "#settings"),
        ("Connect your payout account", m.can_be_paid, reverse("mentorship:mentor_earnings")),
        ("Get approved by ConnectMyCoach", m.status == MentorProfile.Status.APPROVED, ""),
    ]


def _money(m):
    paid = m.bookings.filter(payment_status__in=B.PAID_STATES + ["refunded"])
    agg = paid.aggregate(gross=Sum("price_cents"), commission=Sum("commission_cents"), earn=Sum("mentor_earnings_cents"),
                         refunds=Sum("refunded_cents"), mref=Sum("mentor_refunded_cents"), cref=Sum("commission_refunded_cents"),
                         fees=Sum("processing_fee_cents"))
    a = {k: v or 0 for k, v in agg.items()}
    pending = sum(b.mentor_net_cents for b in m.bookings.filter(payout_status__in=[PO.PENDING, PO.ON_HOLD]))
    upcoming = sum(b.mentor_net_cents for b in m.bookings.filter(payout_status=PO.NOT_DUE, payment_status__in=B.PAID_STATES))
    paid_out = (m.bookings.aggregate(s=Sum("paid_out_cents"))["s"] or 0) - (m.bookings.aggregate(s=Sum("payout_reversed_cents"))["s"] or 0)
    return {
        "gross": a["gross"], "refunds": a["refunds"], "commission": a["commission"] - a["cref"], "fees": a["fees"],
        "net": a["earn"] - a["mref"], "pending": pending, "not_due": upcoming, "paid_out": paid_out,
    }


@mentor_required
def home(request):
    m = request.mentor
    now = timezone.now()
    bookings = m.bookings.exclude(status__in=[S.PENDING_PAYMENT, S.PAYMENT_FAILED]).select_related("player", "family__user")
    upcoming = bookings.filter(format="live", status=S.CONFIRMED, end__gt=now).order_by("start")
    return render(request, "mentorship/mentor/home.html", {
        "m": m, "steps": setup_steps(m), "money": _money(m),
        "upcoming": upcoming[:5], "upcoming_count": upcoming.count(),
        "requests": bookings.filter(status=S.REQUESTED).order_by("request_expires_at"),
        "to_review": bookings.filter(status__in=[S.SUBMITTED, S.IN_REVIEW]).order_by("due_at"),
        "awaiting_feedback": bookings.filter(format="live", status__in=[S.CONFIRMED, S.COMPLETED], end__lte=now, feedback__isnull=True).order_by("-start")[:5],
        "completed": bookings.filter(status=S.COMPLETED).count(), "total": bookings.exclude(status__in=[S.DECLINED, S.EXPIRED]).count(),
        "tz_label": m.tz_label, "tz": m.timezone,
    })


@mentor_required
def profile_edit(request):
    m = request.mentor
    form = MentorProfileForm(request.POST or None, request.FILES or None, instance=m)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile saved.")
        return redirect("mentorship:mentor_profile")
    return render(request, "mentorship/mentor/profile.html", {"m": m, "form": form})


@mentor_required
def services_list(request):
    m = request.mentor
    site = SiteSettings.get()
    packages = list(m.packages.select_related("category").order_by("order", "kind", "price_cents"))
    for p in packages:
        p.q = quote(p, site)
    return render(request, "mentorship/mentor/services.html", {"m": m, "packages": packages, "site": site,
                                                               "has30": any(p.kind == "live_30" for p in packages),
                                                               "has60": any(p.kind == "live_60" for p in packages)})


TEMPLATES = {
    "live_30": dict(kind="live_30", title="30-Minute Mentorship Session", format="live", duration_minutes=30, price="35",
                    description="One-on-one video meeting focused on your goals: one main topic, with time for your questions and personalized feedback.",
                    deliverables="30-minute one-on-one video call\nFocused discussion on one mentorship topic\nPersonalized feedback and next steps"),
    "live_60": dict(kind="live_60", title="60-Minute Mentorship Session", format="live", duration_minutes=60, price="60",
                    description="Extended one-on-one mentorship with a more detailed evaluation, several topics, and in-depth tactical, recruiting or career discussion.",
                    deliverables="60-minute one-on-one video call\nMore detailed player evaluation\nMultiple mentorship topics\nPersonalized development recommendations"),
    "recruiting": dict(kind="specialized", title="College Recruiting Consultation", format="live", duration_minutes=60, price="90",
                       description="Timelines, divisions, emails to college coaches and building a target school list that matches your level and goals.",
                       deliverables="60-minute video call\nRecruiting timeline for your grad year\nTarget school list framework\nEmail template feedback"),
    "full_game": dict(kind="specialized", title="Full-Game Film Analysis", format="async", turnaround_days=5, price="120",
                      description="Send a full game. I'll break down your positioning, decisions, off-the-ball movement and what you could have done differently.",
                      deliverables="Written breakdown with timestamps\nStrengths and areas to improve\nTactical recommendations\nOptional video or audio walkthrough"),
    "highlight": dict(kind="specialized", title="Highlight Film Review", format="async", turnaround_days=3, price="75",
                      description="How will a college coach see your highlight video? Clip selection, structure, first impression, length and pacing.",
                      deliverables="Timestamped notes on every clip\nRecommended order and length\nWhat to cut and what to add"),
    "development": dict(kind="specialized", title="Player Development Consultation", format="live", duration_minutes=45, price="70",
                        description="A personalized training plan for your position, experience and goals: technical, physical and tactical.",
                        deliverables="45-minute video call\nWritten 4-week training plan\nPosition-specific drills"),
    "qa": dict(kind="specialized", title="College Soccer Q&A", format="live", duration_minutes=30, price="40",
               description="Ask anything about life as a college soccer player: schedules, academics, team culture, playing time.",
               deliverables="30-minute video call\nHonest answers from someone who's lived it"),
    "evaluation": dict(kind="specialized", title="Complete Player Evaluation", format="async", turnaround_days=7, price="150",
                       description="Send game and training footage. I'll evaluate every part of your game and give you a development plan.",
                       deliverables="Full written evaluation\nTimestamped game notes\nPriority development areas\n6-week action plan"),
}


@mentor_required
def package_edit(request, pk=None):
    m = request.mentor
    pkg = get_object_or_404(MentorPackage, pk=pk, mentor=m) if pk else None
    initial = {}
    if not pkg and request.GET.get("template") in TEMPLATES:
        initial = dict(TEMPLATES[request.GET["template"]])
        from .models import MentorshipCategory
        cat = {"recruiting": "college-pathway", "full_game": "in-game-breakdown", "highlight": "highlight-film",
               "development": "training-development", "qa": "college-lifestyle", "evaluation": "in-game-breakdown"}.get(request.GET["template"])
        if cat:
            initial["category"] = MentorshipCategory.objects.filter(slug=cat).first()
    form = PackageForm(request.POST or None, instance=pkg, mentor=m, initial=initial)
    if request.method == "POST" and form.is_valid():
        form.save()
        services.refresh_stats(m)
        messages.success(request, "Package saved." if pkg else "Package created. Players can book it as soon as your profile is approved.")
        return redirect("mentorship:mentor_services")
    site = SiteSettings.get()
    return render(request, "mentorship/mentor/package_form.html", {"m": m, "form": form, "pkg": pkg, "site": site,
                                                                   "commission": site.mentor_commission_pct})


@mentor_required
@require_POST
def package_toggle(request, pk):
    pkg = get_object_or_404(MentorPackage, pk=pk, mentor=request.mentor)
    pkg.is_active = not pkg.is_active
    pkg.save(update_fields=["is_active", "updated_at"])
    services.refresh_stats(request.mentor)
    messages.success(request, f"{pkg.title} is now {'available' if pkg.is_active else 'hidden'}.")
    return redirect("mentorship:mentor_services")


@mentor_required
def calendar(request):
    m = request.mentor
    settings_form = MentorSettingsForm(request.POST if request.POST.get("form") == "settings" else None, instance=m)
    rule_form = AvailabilityRuleForm(request.POST if request.POST.get("form") == "rule" else None)
    block_form = BlockedDateForm(request.POST if request.POST.get("form") == "block" else None)
    if request.method == "POST":
        which = request.POST.get("form")
        if which == "settings" and settings_form.is_valid():
            settings_form.save()
            messages.success(request, "Booking settings saved.")
            return redirect(reverse("mentorship:mentor_calendar") + "#settings")
        if which == "rule" and rule_form.is_valid():
            r = rule_form.save(commit=False)
            r.mentor = m
            r.save()
            messages.success(request, "Time added.")
            return redirect("mentorship:mentor_calendar")
        if which == "block" and block_form.is_valid():
            d = block_form.save(commit=False)
            d.mentor = m
            if MentorBlockedDate.objects.filter(mentor=m, date=d.date).exists():
                messages.info(request, "That date is already blocked.")
            else:
                d.save()
                messages.success(request, "Date blocked.")
            return redirect(reverse("mentorship:mentor_calendar") + "#blocked")
        if which == "delete-rule":
            MentorAvailabilityRule.objects.filter(mentor=m, pk=request.POST.get("pk")).delete()
            return redirect("mentorship:mentor_calendar")
        if which == "delete-block":
            MentorBlockedDate.objects.filter(mentor=m, pk=request.POST.get("pk")).delete()
            return redirect(reverse("mentorship:mentor_calendar") + "#blocked")
    now = timezone.now()
    upcoming = m.bookings.filter(format="live", status__in=[S.CONFIRMED, S.REQUESTED], end__gt=now).select_related("player", "family__user").order_by("start")
    rules = m.availability_rules.all()
    by_day = [(label, [r for r in rules if r.weekday == wd]) for wd, label in MentorAvailabilityRule.WEEKDAYS]
    return render(request, "mentorship/mentor/calendar.html", {
        "m": m, "settings_form": settings_form, "rule_form": rule_form, "block_form": block_form, "by_day": by_day,
        "blocked": m.blocked_dates.filter(date__gte=timezone.localdate() - timedelta(days=1)), "upcoming": upcoming,
        "tz": m.timezone, "tz_label": m.tz_label,
    })


@mentor_required
def bookings(request):
    m = request.mentor
    qs = m.bookings.exclude(status__in=[S.PENDING_PAYMENT, S.PAYMENT_FAILED]).select_related("player", "family__user", "category")
    status = request.GET.get("status", "")
    if status == "active":
        qs = qs.filter(status__in=B.ACTIVE)
    elif status:
        qs = qs.filter(status=status)
    return render(request, "mentorship/mentor/bookings.html", {"m": m, "bookings": qs.order_by("-created_at")[:200], "status": status,
                                                               "statuses": S.choices, "tz": m.timezone, "tz_label": m.tz_label})


@mentor_required
def submissions(request):
    m = request.mentor
    queue = m.bookings.filter(format="async", status__in=[S.CONFIRMED, S.SUBMITTED, S.IN_REVIEW]).select_related("player", "family__user").order_by("due_at", "created_at")
    from .models import VideoSubmission
    recent = VideoSubmission.objects.filter(booking__mentor=m).select_related("booking__player", "booking").order_by("-created_at")[:50]
    return render(request, "mentorship/mentor/submissions.html", {"m": m, "queue": queue, "recent": recent, "tz": m.timezone, "tz_label": m.tz_label})


@mentor_required
def earnings(request):
    m = request.mentor
    # Only money that moved to or from the mentor: never the family's card details.
    txns = PaymentTransaction.objects.filter(
        mentor=m, kind__in=[PaymentTransaction.Kind.TRANSFER, PaymentTransaction.Kind.TRANSFER_REVERSAL],
    ).select_related("mentorship_booking").order_by("-created_at")[:200]
    payouts = m.bookings.filter(Q(payout_status__in=[PO.PENDING, PO.ON_HOLD, PO.PAID, PO.NOT_DUE]) & Q(payment_status__in=B.PAID_STATES + ["refunded"])) \
        .select_related("player").order_by("-created_at")[:100]
    return render(request, "mentorship/mentor/earnings.html", {
        "m": m, "money": _money(m), "txns": txns, "payouts": payouts, "site": SiteSettings.get(),
        "gateway_test": get_gateway().name == "simulated",
    })


@mentor_required
@require_POST
def connect_payouts(request):
    services.connect_payouts(request.mentor, request.user)
    messages.success(request, "Payout account connected. Completed bookings are paid out automatically after the hold period.")
    return redirect("mentorship:mentor_earnings")


@mentor_required
def reviews(request):
    m = request.mentor
    if request.method == "POST":
        r = get_object_or_404(MentorReview, pk=request.POST.get("review"), mentor=m)
        text = request.POST.get("reply", "").strip()
        if len(text) < 2:
            messages.error(request, "Write a reply first.")
        else:
            services.reply_to_review(r, request.user, text[:1000])
            messages.success(request, "Reply posted.")
        return redirect("mentorship:mentor_reviews")
    qs = m.reviews.select_related("family__user", "booking")
    return render(request, "mentorship/mentor/reviews.html", {"m": m, "reviews": qs})
