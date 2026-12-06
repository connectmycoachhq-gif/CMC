from datetime import timedelta

from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import LegalAcceptance
from bookings import slots
from bookings.models import Booking, PackagePurchase, Review
from bookings.models import PaymentTransaction
from bookings.pricing import family_price, pack_specs, single_split
from bookings.payments import get_gateway
from core.audit import activity, client_ip
from core.decorators import role_required
from core.geo import in_service_area, resolve_place, zip_point
from core.models import LegalDocument, SiteSettings
from core.notify import notify, notify_owners, url

from compliance.services import profile_or_404
from . import gcal
from compliance.services import athlete_for, connect_stripe
from .forms import (AvailabilitySettingsForm, BlockDateForm, ComplianceForm, FieldFormSet, ProfileForm, RatesForm, RuleFormSet,
                    TravelForm)
from .models import LEVEL_CHOICES, SPECIALTY_CHOICES, BlockedDate, CoachProfile, PackageOffer
from .search import public_coaches, search

REVIEW_FLAG_FIELDS = {"photo": "photo", "university": "university", "bio": "bio"}


# ---------------------------------------------------------------- public pages

def search_view(request):
    site = SiteSettings.get()
    g = request.GET
    point, place_label, notice = None, "", ""
    if g.get("lat") and g.get("lng"):
        try:
            point = (float(g["lat"]), float(g["lng"]))
            place_label = "your location"
        except ValueError:
            point = None
    elif g.get("q"):
        resolved = resolve_place(g["q"], site.service_area_prefixes)
        if resolved:
            point, place_label = (resolved[0], resolved[1]), resolved[2]
            digits = "".join(ch for ch in g["q"] if ch.isdigit())
            if len(digits) == 5 and not in_service_area(digits, site.service_area_prefixes):
                notice = "We only serve Northern Virginia, DC and Maryland for now, so results may be far away."
        else:
            notice = f"We couldn't find “{g['q']}”. Try a ZIP code like 22201 or a city like Arlington."

    def num(name, cast=int):
        try:
            return cast(g[name]) if g.get(name) else None
        except ValueError:
            return None

    results = search(
        point=point, distance=num("distance") or (25 if point else None), price_min=num("price_min"), price_max=num("price_max"),
        age=num("age"), specialty=g.get("specialty") or None, gender=g.get("gender") or None,
        university=g.get("university") or None, weekday=num("day"), min_rating=num("rating", float), sort=g.get("sort", "best"),
    )
    page = Paginator(results, 20).get_page(g.get("page"))
    universities = sorted(set(public_coaches().values_list("university", flat=True)))
    return render(request, "coaches/search.html", {
        "page": page, "results": page.object_list, "count": len(results), "place_label": place_label, "notice": notice,
        "universities": universities, "specialties": SPECIALTY_CHOICES + [("GK", "Goalkeeper"), ("DEF", "Defender"), ("MID", "Midfielder"), ("FWD", "Forward")],
        "weekdays": [(0, "Mon"), (1, "Tue"), (2, "Wed"), (3, "Thu"), (4, "Fri"), (5, "Sat"), (6, "Sun")],
        "ages": range(5, 20), "has_filters": any(g.get(k) for k in ("price_min", "price_max", "age", "specialty", "gender", "university", "day", "rating")),
    })


def profile(request, slug):
    coach = profile_or_404(CoachProfile.objects.select_related("user"), slug, request.user)
    user = request.user
    is_self = user.is_authenticated and user.pk == coach.user_id
    is_owner = user.is_authenticated and user.is_owner
    if not coach.is_public and not (is_self or is_owner):
        raise Http404
    session_type = request.GET.get("type", "one_on_one")
    if session_type not in dict(coach.session_types):
        session_type = coach.session_types[0][0] if coach.session_types else "one_on_one"
    lengths = coach.lengths_for(session_type)
    try:
        length = int(request.GET.get("length", 60))
    except ValueError:
        length = 60
    if length not in lengths:
        length = 60 if 60 in lengths else (lengths[0] if lengths else 60)
    try:
        week = min(max(int(request.GET.get("week", 0)), 0), 3)
    except ValueError:
        week = 0
    day_from = timezone.localdate() + timedelta(days=7 * week)
    week_slots = slots.open_slots(coach, day_from, 7, length)
    price = coach.price_for(session_type, length)
    reviews = coach.reviews.filter(is_hidden=False).select_related("family__user", "booking__player")[:20]
    packs = coach.package_offers.filter(is_active=True)
    my_packs = []
    if user.is_authenticated and user.is_family:
        my_packs = [p for p in PackagePurchase.objects.filter(family=user.family, coach=coach) if p.is_usable]
    return render(request, "coaches/profile.html", {
        "coach": coach, "is_self": is_self, "week_slots": week_slots, "week": week, "length": length, "lengths": lengths,
        "session_type": session_type, "price": family_price(price) if price else None, "reviews": reviews,
        "packs": packs, "my_packs": my_packs, "fields": coach.fields.all(),
        "has_any_slot": any(week_slots.values()), "week_start": day_from, "week_end": day_from + timedelta(days=6),
    })


# ---------------------------------------------------------------- coach dashboard (F-06)

def coach_dashboard(request):
    coach = request.user.coach
    now = timezone.now()
    bookings = Booking.objects.filter(coach=coach).select_related("family__user", "player", "second_player")
    ledger = PaymentTransaction.objects.filter(coach=coach)
    earned = ledger.aggregate(s=Sum("player_cents"))["s"] or 0
    pending = bookings.filter(status=Booking.Status.REQUESTED, package__isnull=True).aggregate(s=Sum("price_cents"))["s"] or 0
    month_start = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    this_month = ledger.filter(created_at__gte=month_start).aggregate(s=Sum("player_cents"))["s"] or 0
    return render(request, "coaches/dashboard.html", {
        "coach": coach,
        "checklist": coach.application_checklist(),
        "requests": bookings.filter(status=Booking.Status.REQUESTED, request_expires_at__gt=now).order_by("start"),
        "upcoming": bookings.filter(status=Booking.Status.CONFIRMED, end__gt=now).order_by("start")[:20],
        "to_complete": bookings.filter(status=Booking.Status.CONFIRMED, end__lte=now).order_by("start"),
        "recent": bookings.filter(status__in=[Booking.Status.COMPLETED, Booking.Status.PAID_OUT, Booking.Status.NO_SHOW, Booking.Status.ISSUE]).order_by("-start")[:10],
        "athlete": athlete_for(request.user),
        "earned": earned, "pending": pending, "this_month": this_month,
        "unreplied": Review.objects.filter(coach=coach, coach_reply="", is_hidden=False)[:5],
    })


def _flag_review_edits(coach, form):
    if coach.status == CoachProfile.Status.APPROVED:
        changed = [label for f, label in REVIEW_FLAG_FIELDS.items() if f in form.changed_data]
        if changed:
            coach.edits_flagged = True
            coach.edits_flagged_fields = ", ".join(sorted(set(filter(None, coach.edits_flagged_fields.split(", "))) | set(changed)))
            coach.save(update_fields=["edits_flagged", "edits_flagged_fields"])


def _step_nav(request):
    return [
        ("coaches:edit_profile", "Profile"), ("coaches:edit_rates", "Sessions and rates"), ("coaches:edit_fields", "Fields"),
        ("coaches:edit_availability", "Availability"), ("coaches:packages", "Packages"), ("coaches:payouts", "Payouts"),
        ("coaches:compliance", "Compliance"),
    ]


def _done(request, coach, msg="Saved."):
    messages.success(request, msg)
    nxt = request.POST.get("next_step")
    return redirect(nxt if nxt and nxt.startswith("/coach/") else request.path)


@role_required("coach")
def edit_profile(request):
    coach = request.user.coach
    form = ProfileForm(request.POST or None, request.FILES or None, instance=coach)
    if request.method == "POST" and form.is_valid():
        form.save()
        _flag_review_edits(coach, form)
        activity(request.user, "Updated profile")
        return _done(request, coach, "Profile saved. Live edits to photo, university or bio are reviewed by our team.")
    return render(request, "coaches/edit_profile.html", {"form": form, "coach": coach, "steps": _step_nav(request), "next_step": reverse("coaches:edit_rates")})


@role_required("coach")
def edit_rates(request):
    coach = request.user.coach
    form = RatesForm(request.POST or None, instance=coach)
    if request.method == "POST" and form.is_valid():
        form.save()
        coach.sync_packs()
        activity(request.user, "Updated rates")
        return _done(request, coach)
    site = SiteSettings.get()
    example = single_split(coach.price_60) if coach.price_60 else None
    packs = pack_specs(coach.price_60) if coach.price_60 else []
    return render(request, "coaches/edit_rates.html", {"form": form, "coach": coach, "steps": _step_nav(request), "site": site,
                                                       "example": example, "packs": packs, "next_step": reverse("coaches:edit_fields")})


@role_required("coach")
def edit_fields(request):
    coach = request.user.coach
    travel = TravelForm(request.POST or None, instance=coach, prefix="t")
    formset = FieldFormSet(request.POST or None, instance=coach, prefix="f")
    if request.method == "POST" and travel.is_valid() and formset.is_valid():
        with transaction.atomic():
            c = travel.save(commit=False)
            pt = zip_point(c.home_zip)
            c.home_lat, c.home_lng = pt if pt else (None, None)
            c.save()
            formset.save()
        if not coach.fields.exists():
            messages.warning(request, "Add at least one field or park where you train.")
            return redirect(request.path)
        activity(request.user, "Updated fields and travel")
        return _done(request, coach)
    return render(request, "coaches/edit_fields.html", {"travel": travel, "formset": formset, "coach": coach, "steps": _step_nav(request),
                                                        "next_step": reverse("coaches:edit_availability")})


@role_required("coach")
def edit_availability(request):
    coach = request.user.coach
    settings_form = AvailabilitySettingsForm(request.POST or None, instance=coach, prefix="s")
    rules = RuleFormSet(request.POST or None, instance=coach, prefix="r")
    block_form = BlockDateForm(prefix="b")
    if request.method == "POST" and request.POST.get("action") == "block":
        block_form = BlockDateForm(request.POST, prefix="b")
        if block_form.is_valid():
            BlockedDate.objects.update_or_create(coach=coach, date=block_form.cleaned_data["date"], defaults={"note": block_form.cleaned_data["note"]})
            messages.success(request, "Date blocked.")
            return redirect(request.path)
    elif request.method == "POST" and request.POST.get("action") == "unblock":
        BlockedDate.objects.filter(coach=coach, pk=request.POST.get("id")).delete()
        messages.success(request, "Date unblocked.")
        return redirect(request.path)
    elif request.method == "POST" and settings_form.is_valid() and rules.is_valid():
        settings_form.save()
        rules.save()
        activity(request.user, "Updated availability")
        return _done(request, coach)
    preview = slots.open_slots(coach, timezone.localdate(), 7, 60) if coach.pk else {}
    return render(request, "coaches/edit_availability.html", {
        "settings_form": settings_form, "rules": rules, "block_form": block_form, "coach": coach, "steps": _step_nav(request),
        "blocked": coach.blocked_dates.filter(date__gte=timezone.localdate()), "gcal_ready": gcal.is_configured(),
        "preview": preview, "next_step": reverse("coaches:packages"),
    })


@role_required("coach")
def gcal_connect(request):
    coach = request.user.coach
    if not gcal.is_configured():
        messages.info(request, "Google Calendar sync isn't switched on for this site yet. Your weekly hours still work.")
        return redirect("coaches:edit_availability")
    state = signing.dumps({"c": coach.pk}, salt="gcal")
    return redirect(gcal.connect_url(url(reverse("coaches:gcal_callback")), state))


@role_required("coach")
def gcal_callback(request):
    coach = request.user.coach
    try:
        data = signing.loads(request.GET.get("state", ""), salt="gcal", max_age=900)
        if data["c"] != coach.pk or "code" not in request.GET:
            raise ValueError
        gcal.exchange_code(coach, request.GET["code"], url(reverse("coaches:gcal_callback")))
        messages.success(request, "Google Calendar connected. Busy times now hide your open slots.")
    except Exception:
        messages.error(request, "We couldn't connect Google Calendar. Please try again.")
    return redirect("coaches:edit_availability")


@role_required("coach")
@require_POST
def gcal_disconnect(request):
    coach = request.user.coach
    coach.gcal_connected = False
    coach.gcal_token_encrypted = ""
    coach.save(update_fields=["gcal_connected", "gcal_token_encrypted"])
    coach.busy_blocks.all().delete()
    messages.success(request, "Google Calendar disconnected.")
    return redirect("coaches:edit_availability")


@role_required("coach")
def packages(request):
    """F-19 since Dec 6: packs are built from the coach's rate; the coach can switch each one off or on."""
    coach = request.user.coach
    coach.sync_packs()
    if request.method == "POST" and request.POST.get("action") == "toggle":
        offer = get_object_or_404(PackageOffer, pk=request.POST.get("id"), coach=coach, kind__in=["small", "top"])
        offer.switched_off = not offer.switched_off
        offer.save(update_fields=["switched_off"])
        coach.sync_packs()
        messages.success(request, "Package switched " + ("off." if offer.switched_off else "on."))
        return redirect(request.path)
    offers = coach.package_offers.filter(kind__in=["small", "top"])
    return render(request, "coaches/packages.html", {"coach": coach, "offers": offers, "site": SiteSettings.get(),
                                                     "steps": _step_nav(request), "next_step": reverse("coaches:payouts")})


@role_required("coach")
def payouts(request):
    """Dec 6: families pay on the coach's own Stripe account (direct charges). Simulated in test mode."""
    coach = request.user.coach
    athlete = athlete_for(request.user)
    if request.method == "POST":
        link = connect_stripe(athlete, by=request.user)
        if link:
            return redirect(link)
        messages.success(request, "Stripe connected. Families now pay you directly when they book.")
        return redirect(request.path)
    ledger = PaymentTransaction.objects.filter(athlete=athlete).exclude(kind__in=["authorization", "void"]).select_related(
        "booking", "package", "family__user", "mentorship_booking").order_by("-created_at")[:30]
    return render(request, "coaches/payouts.html", {"coach": coach, "athlete": athlete, "ledger": ledger, "steps": _step_nav(request),
                                                    "test_mode": get_gateway().name == "simulated", "site": SiteSettings.get()})


@role_required("coach")
def compliance(request):
    coach = request.user.coach
    agreement = LegalDocument.objects.filter(slug="coach-agreement").first()
    agreed = agreement and request.user.legal_acceptances.filter(document_slug="coach-agreement", version=agreement.version).exists()
    form = ComplianceForm(request.POST or None, request.FILES or None, instance=coach)
    if request.method == "POST" and form.is_valid():
        form.save()
        if form.cleaned_data.get("accept_agreement") and agreement and not agreed:
            LegalAcceptance.objects.create(user=request.user, document_slug=agreement.slug, version=agreement.version, ip_address=client_ip(request))
        if coach.on_f1_visa:
            messages.warning(request, "Thanks for telling us. F-1 visa holders can't be approved for paid sessions, so we can't approve this profile.")
        activity(request.user, "Updated compliance answers")
        return _done(request, coach)
    return render(request, "coaches/compliance.html", {"form": form, "coach": coach, "agreement": agreement, "agreed": agreed, "steps": _step_nav(request)})


@role_required("coach")
@require_POST
def submit_application(request):
    coach = request.user.coach
    if coach.status not in (CoachProfile.Status.DRAFT, CoachProfile.Status.NEEDS_INFO):
        messages.info(request, "Your profile has already been submitted.")
    elif not request.user.email_verified:
        messages.error(request, "Please confirm your email address first.")
    elif coach.missing_profile_fields:
        messages.error(request, "Please complete these first: " + ", ".join(coach.missing_profile_fields) + ".")
    elif not coach.can_submit:
        messages.error(request, "Please finish every step marked “you” in your checklist first.")
    else:
        coach.status = CoachProfile.Status.SUBMITTED
        coach.submitted_at = timezone.now()
        coach.save(update_fields=["status", "submitted_at"])
        activity(request.user, "Submitted application for approval")
        notify_owners("new_application", f"New coach application: {request.user.get_full_name()}",
                      f"{request.user.get_full_name()} ({coach.university}) submitted their profile.\nReview: {url(f'/owner/coaches/{coach.pk}/')}")
        notify(request.user, "coach_status", "We received your application",
               "Thanks for applying. We'll email you a background check link and verify your roster listing and ID. "
               "Most applications are reviewed within 3 business days.")
        messages.success(request, "Submitted. We'll be in touch about your background check.")
    return redirect("core:dashboard")


@role_required("coach")
@require_POST
def reply_review(request, pk):
    review = get_object_or_404(Review, pk=pk, coach=request.user.coach)
    if review.coach_reply:
        messages.error(request, "You've already replied to this review.")
    else:
        text = request.POST.get("reply", "").strip()[:1000]
        if text:
            review.coach_reply = text
            review.coach_replied_at = timezone.now()
            review.save(update_fields=["coach_reply", "coach_replied_at"])
            messages.success(request, "Reply posted.")
    return redirect(request.POST.get("next") or "core:dashboard")


LEVELS = LEVEL_CHOICES
