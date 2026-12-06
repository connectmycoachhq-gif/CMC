"""Public mentorship pages, the booking flow, the booking page and the family's mentorship dashboard.

Every view checks who is asking on the server: families only see their own bookings and footage,
mentors only the bookings made with them, owners everything (after two-step login).
"""
import mimetypes
import os
import secrets
import urllib.parse
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Avg, Count, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from accounts.models import Player, User
from bookings.payments import PaymentError, get_gateway
from core.audit import activity, client_ip
from core.decorators import role_required
from core.models import SiteSettings, StorySection
from core.notify import notify_owners, url
from core.timezones import TIMEZONE_CHOICES, TIMEZONE_NAMES, safe_zone, short_label

from . import services, slots
from .forms import (
    DIVISION_CHOICES, POSITION_CHOICES, AccountForm, ActionItemForm, FeedbackForm, GoalForm, MentorApplicationForm, ReviewForm,
    SubmissionForm,
)
from .models import (
    ActionItem, DevelopmentGoal, FavoriteMentor, MentorCredential, MentorFeedback, MentorPackage, MentorProfile, MentorReview,
    MentorshipBooking, MentorshipCategory, VideoSubmission,
)
from .services import MentorshipError

B = MentorshipBooking
S = MentorshipBooking.Status


# ---------------------------------------------------------------- helpers

def viewer_tz(request):
    """The time zone to show times in: the account's, or one the visitor picked, or Eastern."""
    tz = request.GET.get("tz")
    if tz in TIMEZONE_NAMES:
        request.session["tz"] = tz
        if request.user.is_authenticated and request.user.timezone != tz and not getattr(request, "viewing_as", False):
            request.user.timezone = tz
            request.user.save(update_fields=["timezone"])
        return tz
    if request.user.is_authenticated:
        return request.user.timezone
    return request.session.get("tz", "America/New_York")


def public_mentors():
    return MentorProfile.objects.filter(status=MentorProfile.Status.APPROVED, user__is_active=True, user__deleted_at__isnull=True)


def sections(page):
    qs = StorySection.objects.filter(page=page, is_published=True).prefetch_related("items")
    return {s.key: s for s in qs}


def _family_of(request):
    return getattr(request.user, "family", None) if request.user.is_authenticated and request.user.is_family else None


def booking_for(request, reference):
    """The booking, if this person may see it. Anyone else gets a 404 (no hint it exists)."""
    b = get_object_or_404(B.objects.select_related("mentor__user", "family__user", "player", "package", "category"), reference=reference)
    u = request.user
    if not u.is_authenticated:
        raise Http404
    if (u.is_owner and request.session.get("mfa_verified")) or b.family.user_id == u.pk or b.mentor.user_id == u.pk:
        return b
    raise Http404


def role_in(b, user):
    if b.mentor.user_id == user.pk:
        return "mentor"
    if b.family.user_id == user.pk:
        return "family"
    return "owner"


# ---------------------------------------------------------------- landing and marketplace

def landing(request):
    mentors = list(public_mentors().select_related("user").prefetch_related("categories").order_by("-featured", "-rating_avg", "-sessions_completed")[:6])
    stats = public_mentors().aggregate(n=Count("id"))
    return render(request, "mentorship/landing.html", {
        "sec": sections("mentorship"), "mentors": mentors, "categories": MentorshipCategory.objects.filter(is_active=True),
        "mentor_count": stats["n"],
    })


SORTS = {
    "recommended": ("-featured", "-rating_avg", "-sessions_completed"),
    "rating": ("-rating_avg", "-rating_count"),
    "price_low": ("min_price_cents",),
    "price_high": ("-min_price_cents",),
    "sessions": ("-sessions_completed",),
}


def marketplace(request):
    g = request.GET
    qs = public_mentors().select_related("user").prefetch_related(
        "categories", Prefetch("packages", queryset=MentorPackage.objects.filter(is_active=True), to_attr="active_packages")
    )
    q = g.get("q", "").strip()
    if q:
        qs = qs.filter(Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q) | Q(college__icontains=q)
                       | Q(team__icontains=q) | Q(headline__icontains=q) | Q(specialties__icontains=q))
    if g.get("division"):
        qs = qs.filter(division=g["division"])
    if g.get("position"):
        qs = qs.filter(position=g["position"])
    if g.get("category"):
        qs = qs.filter(categories__slug=g["category"])
    if g.get("status") in ("current", "former", "mentor"):
        qs = qs.filter(playing_status=g["status"])
    if g.get("max_price", "").isdigit():
        qs = qs.filter(min_price_cents__lte=int(g["max_price"]) * 100)
    if g.get("rating") in ("4", "4.5"):
        qs = qs.filter(rating_avg__gte=float(g["rating"]))
    if g.get("format") in ("live", "async"):
        qs = qs.filter(packages__is_active=True, packages__format=g["format"])
    sort = g.get("sort") if g.get("sort") in SORTS else "recommended"
    mentors = list(qs.distinct().order_by(*SORTS[sort], "id"))
    if sort in ("price_low", "price_high", "rating"):
        mentors.sort(key=lambda m: (m.min_price_cents is None if sort.startswith("price") else m.rating_avg is None))
    tz = viewer_tz(request)
    within = {"week": 7, "2weeks": 14}.get(g.get("available"))
    for m in mentors:
        live = [p for p in m.active_packages if p.is_live]
        nxt = slots.next_open(m, min(p.duration_minutes for p in live), n=1) if live else []
        m.next_slot = nxt[0].astimezone(safe_zone(tz)) if nxt else None
        m.has_async = any(not p.is_live for p in m.active_packages)
    if within:
        cutoff = timezone.now() + timedelta(days=within)
        mentors = [m for m in mentors if m.next_slot and m.next_slot <= cutoff]
    fav_ids = set()
    if (fam := _family_of(request)):
        fav_ids = set(fam.favorite_mentors.values_list("mentor_id", flat=True))
    return render(request, "mentorship/marketplace.html", {
        "mentors": mentors, "g": g, "sort": sort, "categories": MentorshipCategory.objects.filter(is_active=True),
        "division_choices": DIVISION_CHOICES, "position_choices": POSITION_CHOICES, "tz": tz, "tz_label": short_label(tz),
        "tz_choices": TIMEZONE_CHOICES, "fav_ids": fav_ids,
        "filtered": any(g.get(k) for k in ("q", "division", "position", "category", "status", "max_price", "rating", "format", "available")),
    })


def profile(request, slug):
    m = get_object_or_404(MentorProfile.objects.select_related("user").prefetch_related("categories"), slug=slug)
    is_self = request.user.is_authenticated and request.user.pk == m.user_id
    is_owner = request.user.is_authenticated and request.user.is_owner
    if not m.is_public and not is_self and not is_owner:
        raise Http404
    services.record_view(m, request)
    tz = viewer_tz(request)
    packages = list(m.packages.filter(is_active=True).select_related("category").order_by("order", "kind", "price_cents"))
    live = [p for p in packages if p.is_live]
    preview, preview_package = {}, None
    if live:
        preview_package = min(live, key=lambda p: (p.duration_minutes, p.price_cents))
        for day, times in slots.slots_by_day(m, preview_package.duration_minutes, tz, days=14).items():
            preview[day] = times[:6]
            if len(preview) >= 5:
                break
    visible = m.reviews.filter(is_hidden=False)
    reviews = visible.select_related("family__user", "booking")[:20]
    subavg = visible.aggregate(c=Avg("communication"), a=Avg("advice_quality"), v=Avg("value"))
    fam = _family_of(request)
    return render(request, "mentorship/profile.html", {
        "m": m, "packages": packages, "preview": preview, "preview_package": preview_package, "reviews": reviews, "subavg": subavg,
        "tz": tz, "tz_label": short_label(tz), "tz_choices": TIMEZONE_CHOICES, "is_self": is_self,
        "is_favorite": bool(fam and fam.favorite_mentors.filter(mentor=m).exists()),
        "pathway": MentorshipCategory.objects.filter(slug="college-pathway").first(),
        "site": SiteSettings.get(),
    })


@role_required("family")
@require_POST
def toggle_favorite(request, slug):
    m = get_object_or_404(public_mentors(), slug=slug)
    fam = request.user.family
    fav = FavoriteMentor.objects.filter(family=fam, mentor=m)
    if fav.exists():
        fav.delete()
        messages.info(request, f"Removed {m.display_name} from your mentors.")
    else:
        FavoriteMentor.objects.create(family=fam, mentor=m)
        messages.success(request, f"Saved {m.display_name} to My Mentors.")
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else m.get_absolute_url())


# ---------------------------------------------------------------- booking flow

def _parse_slot(value):
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt if timezone.is_aware(dt) else None


def book(request, package_id):
    package = get_object_or_404(MentorPackage.objects.select_related("mentor__user", "category"), pk=package_id)
    m = package.mentor
    if not m.is_public or not package.is_active:
        raise Http404
    if not request.user.is_authenticated:
        messages.info(request, "Log in or create a free family account to book. It takes a minute.")
        return redirect(f"{reverse('accounts:login')}?next={urllib.parse.quote(request.get_full_path())}")
    if not request.user.is_family:
        messages.warning(request, "Mentorship sessions are booked from a parent or player account.")
        return redirect(m.get_absolute_url())
    if not request.user.email_verified:
        messages.warning(request, "Please confirm your email address to book. We sent you a link.")
        return redirect(f"{reverse('accounts:verify_needed')}?next={urllib.parse.quote(request.get_full_path())}")
    family = request.user.family
    players = list(family.players.filter(is_active=True))
    if not players:
        messages.info(request, "Add the player this mentorship is for first.")
        return redirect(f"{reverse('accounts:player_add')}?next={urllib.parse.quote(request.get_full_path())}")
    tz = viewer_tz(request)
    days = slots.slots_by_day(m, package.duration_minutes, tz, days=21) if package.is_live else {}
    errors, alternatives = [], []
    chosen = _parse_slot(request.POST.get("start") or request.GET.get("start"))
    key = request.POST.get("idem") or secrets.token_urlsafe(24)

    if request.method == "POST":
        player = next((p for p in players if str(p.pk) == request.POST.get("player")), None)
        if not player:
            errors.append("Please choose the player this is for.")
        if package.is_live and not chosen:
            errors.append("Please choose a time.")
        if not request.POST.get("accept_policy"):
            errors.append("Please accept the cancellation policy and the mentorship terms.")
        card = None
        if not errors:
            if request.POST.get("card_choice") == "saved" and family.saved_card_last4:
                card = {"token": "saved", "last4": family.saved_card_last4, "brand": family.saved_card_brand}
            else:
                try:
                    card = get_gateway().tokenize(request.POST.get("card_number"), request.POST.get("card_exp"), request.POST.get("card_cvc"))
                except PaymentError as e:
                    errors.append(str(e))
        if not errors:
            try:
                b = services.create_booking(
                    family=family, player=player, package=package, card=card, actor=request.user, start=chosen if package.is_live else None,
                    goals=request.POST.get("goals", "")[:2000], questions=request.POST.get("questions", "")[:2000], idempotency_key=key,
                )
            except MentorshipError as e:
                errors.append(e.message)
                alternatives = [a.astimezone(safe_zone(tz)) for a in e.alternatives]
                if "payment didn't go through" in e.message or b_failed(key):
                    key = secrets.token_urlsafe(24)  # a new attempt after a failed payment
            else:
                if card and card.get("last4") and card.get("token") != "saved":
                    family.saved_card_last4, family.saved_card_brand = card["last4"], card.get("brand", "Card")
                    family.save(update_fields=["saved_card_last4", "saved_card_brand"])
                if b.status == S.REQUESTED:
                    messages.success(request, f"Request sent. {m.first_name} has until {services.when_in(b.request_expires_at, tz)} to accept. Your card is held, not charged.")
                else:
                    messages.success(request, "You're booked! Your confirmation and receipt are on their way to your inbox.")
                return redirect(b.get_absolute_url())

    return render(request, "mentorship/book.html", {
        "m": m, "package": package, "players": players, "days": days, "chosen": chosen.astimezone(safe_zone(tz)) if chosen else None,
        "tz": tz, "tz_label": short_label(tz), "tz_choices": TIMEZONE_CHOICES, "mentor_tz_label": m.tz_label,
        "errors": errors, "alternatives": alternatives, "idem": key, "family": family,
        "test_mode": get_gateway().name == "simulated", "request_mode": m.booking_mode == MentorProfile.BookingMode.REQUEST,
        "policy": services.cancel_policy_text(_policy_probe(package)), "disclaimer": package.category.disclaimer if package.category else "",
        "selected_player": request.POST.get("player") or (str(players[0].pk) if len(players) == 1 else ""),
    })


def b_failed(key):
    return B.objects.filter(idempotency_key=key, status=S.PAYMENT_FAILED).exists()


class _policy_probe:
    """Just enough of a booking for cancel_policy_text() before a booking exists."""

    def __init__(self, package):
        self.mentor, self.is_live = package.mentor, package.is_live


# ---------------------------------------------------------------- booking page and actions

def booking(request, reference):
    b = booking_for(request, reference)
    role = role_in(b, request.user)
    tz = b.mentor.timezone if role == "mentor" else viewer_tz(request)
    feedback = MentorFeedback.objects.filter(booking=b).first()
    show_feedback = feedback and (feedback.delivered_at or role != "family")
    ctx = {
        "b": b, "role": role, "tz": tz, "tz_label": short_label(tz),
        "submissions": b.submissions.all(), "feedback": feedback if show_feedback else None,
        "events": b.events.select_related("actor"),
        "terms": services.cancellation_terms(b, request.user) if role != "owner" else None,
        "can_review": role == "family" and services.can_review(b, request.user),
        "review": MentorReview.objects.filter(booking=b).first(),
        "can_dispute": role == "family" and services.can_dispute(b),
        "can_upload": role == "family" and (b.status == S.CONFIRMED or (b.status == S.SUBMITTED and not b.is_live)),
        "can_deliver": role == "mentor" and services.can_deliver(b),
        "can_complete": role == "mentor" and b.is_live and b.status == S.CONFIRMED and b.end and b.end <= timezone.now(),
        "can_reschedule": role in ("family", "mentor") and b.is_live and b.status in (S.CONFIRMED, S.REQUESTED) and b.start > timezone.now(),
        "sub_form": SubmissionForm(), "review_form": ReviewForm(), "saved": set(),
        "site": SiteSettings.get(), "now": timezone.now(),
    }
    if role == "family" and feedback:
        ctx["saved"] = set(ActionItem.objects.filter(booking=b).values_list("text", flat=True))
    if role == "family" and b.status == S.CONFIRMED and not b.is_live and not b.submissions.exists():
        ctx["next_step"] = "upload"
    return render(request, "mentorship/booking.html", ctx)


def _back(b, anchor=""):
    return redirect(b.get_absolute_url() + anchor)


def _run(request, b, fn, success, anchor=""):
    try:
        fn()
    except MentorshipError as e:
        messages.error(request, e.message)
    else:
        if success:
            messages.success(request, success)
    return _back(b, anchor)


def _no_view_as(request):
    if getattr(request, "viewing_as", False):
        raise PermissionDenied


@login_required
@require_POST
def booking_action(request, reference, action):
    _no_view_as(request)
    b = booking_for(request, reference)
    role = role_in(b, request.user)
    P = request.POST
    if action == "cancel" and role in ("family", "mentor"):
        def go():
            _, refunded = services.cancel_booking(b, request.user, reason=P.get("reason", "")[:500])
            messages.success(request, "Cancelled." + (f" {services.dollars(refunded)} is on its way back to the card." if refunded else ""))
        return _run(request, b, go, None)
    if action == "accept" and role == "mentor":
        return _run(request, b, lambda: services.accept_request(b, request.user), "Accepted. The family has been told and charged.")
    if action == "decline" and role == "mentor":
        return _run(request, b, lambda: services.decline_request(b, request.user, P.get("reason", "")[:500]), "Declined. The card hold was released.")
    if action == "submit" and role == "family":
        return _run(request, b, lambda: services.submit_for_review(b, request.user), "Sent! Your mentor has been told your footage is ready.")
    if action == "start-review" and role == "mentor":
        return _run(request, b, lambda: services.start_review(b, request.user), "Marked as in review.")
    if action == "complete" and role == "mentor":
        return _run(request, b, lambda: services.mark_complete(b, request.user), "Marked complete. Add feedback any time; your payout follows after the hold period.")
    if action == "dispute" and role == "family":
        reason = P.get("reason", "").strip()
        if len(reason) < 10:
            messages.error(request, "Please tell us what went wrong (at least a sentence).")
            return _back(b, "#problem")
        return _run(request, b, lambda: services.open_dispute(b, request.user, reason), "Thanks. We've paused the mentor's payout and will be in touch within 1 business day.")
    if action == "review" and role == "family":
        form = ReviewForm(P)
        if not form.is_valid():
            messages.error(request, "Please choose a star rating and write at least a sentence.")
            return _back(b, "#review")
        d = form.cleaned_data
        return _run(request, b, lambda: services.leave_review(b, request.user, d["rating"], d["text"], d["communication"], d["advice_quality"], d["value"]),
                    "Thanks for your review!", "#review")
    if action == "save" and role == "family":
        return _run(request, b, lambda: services.save_recommendation(b, request.user, P.get("text", "")), "Saved to My Development.", "#feedback")
    if action == "upload" and role == "family":
        if not (b.status == S.CONFIRMED or (b.status == S.SUBMITTED and not b.is_live)):
            messages.error(request, "Footage can't be added to this booking any more.")
            return _back(b)
        form = SubmissionForm(P, request.FILES)
        if form.is_valid():
            sub = form.save(commit=False)
            sub.booking, sub.uploaded_by = b, request.user
            if sub.file:
                sub.size_bytes, sub.content_type = sub.file.size, mimetypes.guess_type(sub.file.name)[0] or ""
            sub.save()
            services._event(b, "footage_added", f"Added {sub.get_kind_display().lower()}: {sub.title}", request.user)
            messages.success(request, "Added. Only your mentor and our safety team can see it." + (" Press Submit for review when everything is there." if not b.is_live and b.status == S.CONFIRMED else ""))
        else:
            for errs in form.errors.values():
                for e in errs:
                    messages.error(request, e)
        return _back(b, "#footage")
    if action == "remove-footage" and role == "family":
        sub = get_object_or_404(VideoSubmission, pk=P.get("submission"), booking=b)
        if b.status != S.CONFIRMED:
            messages.error(request, "Footage can't be removed once it has been submitted.")
        else:
            if sub.file:
                sub.file.delete(save=False)
            sub.delete()
            messages.info(request, "Removed.")
        return _back(b, "#footage")
    raise PermissionDenied


@login_required
def reschedule(request, reference):
    b = booking_for(request, reference)
    role = role_in(b, request.user)
    if role not in ("family", "mentor") or not b.is_live or b.status not in (S.CONFIRMED, S.REQUESTED):
        raise PermissionDenied
    tz = b.mentor.timezone if role == "mentor" else viewer_tz(request)
    errors, alternatives = [], []
    if request.method == "POST":
        _no_view_as(request)
        start = _parse_slot(request.POST.get("start"))
        if not start:
            errors.append("Please choose a new time.")
        else:
            try:
                services.reschedule(b, request.user, start)
            except MentorshipError as e:
                errors.append(e.message)
                alternatives = [a.astimezone(safe_zone(tz)) for a in e.alternatives]
            else:
                messages.success(request, "Moved. Everyone has been told the new time.")
                return _back(b)
    mentor_cal = slots.MentorCalendar(b.mentor, timezone.now(), timezone.now() + timedelta(days=22), exclude_id=b.pk)
    days = {}
    for t in mentor_cal.slots(b.duration_minutes, 21):
        if role == "family" and t < timezone.now() + timedelta(hours=b.mentor.min_notice_hours):
            continue
        local = t.astimezone(safe_zone(tz))
        days.setdefault(local.date(), []).append(local)
    return render(request, "mentorship/reschedule.html", {"b": b, "days": days, "tz": tz, "tz_label": short_label(tz), "errors": errors,
                                                          "alternatives": alternatives, "role": role})


@login_required
def feedback_edit(request, reference):
    b = booking_for(request, reference)
    if role_in(b, request.user) != "mentor":
        raise PermissionDenied
    fb = MentorFeedback.objects.filter(booking=b).first() or MentorFeedback(booking=b)
    form = FeedbackForm(request.POST or None, request.FILES or None, instance=fb)
    if request.method == "POST":
        _no_view_as(request)
        if form.is_valid():
            deliver = request.POST.get("deliver") == "1"
            try:
                services.save_feedback(b, request.user, form.save(commit=False), deliver=deliver)
            except MentorshipError as e:
                messages.error(request, e.message)
            else:
                messages.success(request, "Delivered. The family has been told." if deliver else "Draft saved. Only you can see it until you deliver it.")
                return _back(b, "#feedback")
    return render(request, "mentorship/feedback_edit.html", {"b": b, "form": form, "fb": fb, "can_deliver": services.can_deliver(b)})


def _serve_private(f, download_name):
    if not f:
        raise Http404
    try:
        handle = f.open("rb")
    except FileNotFoundError:
        raise Http404
    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    resp = FileResponse(handle, content_type=ctype)
    resp["Content-Disposition"] = f'inline; filename="{download_name}"'
    resp["Cache-Control"] = "private, no-store"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "default-src 'none'; media-src 'self'; sandbox"
    return resp


@login_required
def submission_file(request, pk):
    """Footage: only the family that sent it, the booked mentor, and owners. Everyone else gets a 404."""
    sub = get_object_or_404(VideoSubmission.objects.select_related("booking__mentor", "booking__family"), pk=pk)
    booking_for(request, sub.booking.reference)
    return _serve_private(sub.file, f"{sub.booking.reference}-{sub.pk}{os.path.splitext(sub.file.name)[1]}")


@login_required
def feedback_file(request, pk):
    fb = get_object_or_404(MentorFeedback.objects.select_related("booking__mentor", "booking__family"), pk=pk)
    b = booking_for(request, fb.booking.reference)
    if role_in(b, request.user) == "family" and not fb.delivered_at:
        raise Http404
    return _serve_private(fb.attachment, f"{b.reference}-breakdown{os.path.splitext(fb.attachment.name)[1]}")


# ---------------------------------------------------------------- family dashboard: My Mentorship

@role_required("family")
def my_mentorship(request):
    fam = request.user.family
    tz = viewer_tz(request)
    now = timezone.now()
    bookings = B.objects.filter(family=fam).exclude(status=S.PENDING_PAYMENT).select_related("mentor__user", "player", "package").order_by("-created_at")
    upcoming = [b for b in bookings if b.is_live and b.status in (S.REQUESTED, S.CONFIRMED) and b.end > now]
    upcoming.sort(key=lambda b: b.start)
    in_progress = [b for b in bookings if not b.is_live and b.status in (S.REQUESTED, S.CONFIRMED, S.SUBMITTED, S.IN_REVIEW)]
    past = [b for b in bookings if b.status in (S.COMPLETED, S.REFUNDED) or (b.is_live and b.status == S.CONFIRMED and b.end <= now)]
    other = [b for b in bookings if b.status in (S.CANCELLED, S.DECLINED, S.EXPIRED, S.PAYMENT_FAILED)][:10]
    past_mentor_ids = {b.mentor_id for b in bookings if b.status in (S.CONFIRMED, S.SUBMITTED, S.IN_REVIEW, S.COMPLETED)}
    favorites = {f.mentor_id for f in fam.favorite_mentors.all()}
    my_mentors = list(MentorProfile.objects.filter(pk__in=past_mentor_ids | favorites).select_related("user"))
    for mm in my_mentors:
        mm.is_favorite = mm.pk in favorites
        mm.booked = mm.pk in past_mentor_ids
    submissions = VideoSubmission.objects.filter(booking__family=fam).select_related("booking__mentor__user").order_by("-created_at")
    questions = [b for b in bookings if b.questions]
    tab = request.GET.get("tab", "sessions")
    return render(request, "mentorship/my.html", {
        "upcoming": upcoming, "in_progress": in_progress, "past": past, "other": other, "my_mentors": my_mentors,
        "submissions": submissions, "questions": questions, "tz": tz, "tz_label": short_label(tz), "tab": tab,
        "tz_choices": TIMEZONE_CHOICES, "active_count": len(upcoming) + len(in_progress),
        "goals": fam.development_goals.select_related("player"), "actions": fam.action_items.select_related("booking__mentor__user"),
        "goal_form": GoalForm(family=fam), "action_form": ActionItemForm(),
        "to_review": [b for b in past if services.can_review(b, request.user)],
    })


@role_required("family")
@require_POST
def development(request, what, pk=None):
    _no_view_as(request)
    fam = request.user.family
    if what == "goal":
        form = GoalForm(request.POST, family=fam)
        if form.is_valid():
            g = form.save(commit=False)
            g.family = fam
            g.save()
            messages.success(request, "Goal added.")
        else:
            messages.error(request, "Please give the goal a title.")
    elif what == "goal-toggle":
        g = get_object_or_404(DevelopmentGoal, pk=pk, family=fam)
        g.status = DevelopmentGoal.Status.ACTIVE if g.status == DevelopmentGoal.Status.ACHIEVED else DevelopmentGoal.Status.ACHIEVED
        g.save(update_fields=["status"])
    elif what == "goal-delete":
        get_object_or_404(DevelopmentGoal, pk=pk, family=fam).delete()
    elif what == "action":
        form = ActionItemForm(request.POST)
        if form.is_valid():
            a = form.save(commit=False)
            a.family = fam
            a.save()
    elif what == "action-toggle":
        a = get_object_or_404(ActionItem, pk=pk, family=fam)
        a.done_at = None if a.done_at else timezone.now()
        a.save(update_fields=["done_at"])
    elif what == "action-delete":
        get_object_or_404(ActionItem, pk=pk, family=fam).delete()
    else:
        raise Http404
    return redirect(reverse("mentorship:my") + "?tab=development")


# ---------------------------------------------------------------- become a mentor

def apply(request):
    user = request.user if request.user.is_authenticated else None
    if user and hasattr(user, "mentor"):
        return redirect("mentorship:mentor_home")
    if user and (user.is_owner or user.is_family):
        messages.info(request, "Mentor applications need their own account. Log out and apply with a new email address."
                      if user.is_family else "Owners can't apply as mentors.")
        return redirect("mentorship:landing")
    form = MentorApplicationForm(request.POST or None, request.FILES or None,
                                 initial={"timezone": user.timezone if user else "America/New_York"})
    acct = AccountForm(request.POST or None, prefix="acct") if not user else None
    if request.method == "POST":
        ok = form.is_valid() and (acct is None or acct.is_valid())
        if ok:
            from django.contrib.auth import login
            from django.db import transaction

            with transaction.atomic():
                if not user:
                    d = acct.cleaned_data
                    user = User.objects.create_user(email=d["email"], password=d["password"], role=User.Role.MENTOR,
                                                    first_name=d["first_name"].strip(), last_name=d["last_name"].strip(),
                                                    timezone=form.cleaned_data["timezone"])
                    _accept_core_terms(user, client_ip(request))
                    from accounts.views import send_verification
                    send_verification(user, reverse("mentorship:mentor_home"))
                    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                mentor = form.save(commit=False)
                mentor.user = user
                mentor.roster_url = form.cleaned_data.get("roster_url", "")
                mentor.status = MentorProfile.Status.PENDING
                if user.is_coach and getattr(user, "coach", None) and user.coach.bg_status == "clear":
                    mentor.bg_status, mentor.bg_completed_on = MentorProfile.BackgroundCheck.CLEAR, user.coach.bg_completed_on
                mentor.save()
                form.save_m2m()
                if form.cleaned_data.get("credential_file") or form.cleaned_data.get("roster_url"):
                    MentorCredential.objects.create(
                        mentor=mentor, kind=MentorCredential.Kind.ROSTER if not form.cleaned_data.get("credential_file") else MentorCredential.Kind.OTHER,
                        title=form.cleaned_data.get("credential_title") or ("Roster or stats page" if not form.cleaned_data.get("credential_file") else "Supporting credential"),
                        file=form.cleaned_data.get("credential_file"), url=form.cleaned_data.get("roster_url", ""),
                    )
                services.accept_mentor_agreement(user, client_ip(request))
                activity(user, "Applied to be a mentor")
            notify_owners("mentor_application", f"New mentor application: {user.get_full_name()}",
                          f"{user.get_full_name()} ({mentor.college}, {mentor.get_division_display()}) applied to mentor.\n\nReview: {url(reverse('owner:mentor', args=[mentor.pk]))}")
            messages.success(request, "Application sent! We'll review it within 2 business days. Meanwhile, set up your packages and availability.")
            return redirect("mentorship:mentor_home")
    site = SiteSettings.get()
    return render(request, "mentorship/apply.html", {"form": form, "acct": acct, "site": site,
                                                     "keep_pct": 100 - site.mentor_commission_pct})


def _accept_core_terms(user, ip):
    from accounts.models import LegalAcceptance
    from core.models import LegalDocument

    for d in LegalDocument.objects.filter(requires_acceptance=True, audience__in=["all", "mentor"]).exclude(kind="waiver"):
        LegalAcceptance.objects.get_or_create(user=user, document_slug=d.slug, version=d.version, defaults={"ip_address": ip})


# ---------------------------------------------------------------- payment provider webhook (Stripe)

@csrf_exempt
@require_POST
def stripe_webhook(request):
    """Stripe calls this when a payment, payout or refund changes. Turned on with STRIPE_WEBHOOK_SECRET.

    Handles payment_intent.succeeded / payment_intent.payment_failed by booking reference in the
    PaymentIntent metadata. confirm_payment() is idempotent, so Stripe's retries are safe.
    """
    from django.conf import settings

    secret = settings.STRIPE_WEBHOOK_SECRET
    if not secret:
        return HttpResponse("Stripe webhooks are not configured (set STRIPE_WEBHOOK_SECRET).", status=503)
    try:
        import stripe
    except ImportError:
        return HttpResponse("Install the stripe package to receive webhooks.", status=503)
    try:
        event = stripe.Webhook.construct_event(request.body, request.headers.get("Stripe-Signature", ""), secret)
    except Exception:
        return HttpResponseBadRequest("Invalid signature")
    obj = event["data"]["object"]
    ref = (obj.get("metadata") or {}).get("mentorship_reference")
    if ref:
        b = B.objects.filter(reference=ref).first()
        if b and event["type"] == "payment_intent.succeeded":
            card = ((obj.get("charges") or {}).get("data") or [{}])[0].get("payment_method_details", {}).get("card", {})
            services.confirm_payment(b, obj["id"], last4=card.get("last4", ""), brand=card.get("brand", ""))
        elif b and event["type"] == "payment_intent.payment_failed":
            services.payment_failed(b, (obj.get("last_payment_error") or {}).get("message", "Card declined"))
    return HttpResponse("ok")
