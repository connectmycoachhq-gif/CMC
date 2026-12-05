import urllib.parse
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Player
from coaches import gcal
from coaches.models import CoachProfile
from coaches.search import public_coaches
from core.audit import client_ip
from core.decorators import role_required
from core.models import SiteSettings
from core.notify import url

from . import services, slots
from .models import Booking, PackagePurchase, RescheduleProposal
from .payments import PaymentError, get_gateway
from .pricing import quote
from .services import BookingError

S = Booking.Status
EASTERN = slots.EASTERN


def _parse_start(value):
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if timezone.is_naive(dt):
        dt = dt.replace(tzinfo=EASTERN)
    return dt


def _require_verified(request):
    if not request.user.email_verified:
        messages.warning(request, "Please confirm your email address to book. We sent you a link.")
        return redirect(f"{reverse('accounts:verify_needed')}?next={urllib.parse.quote(request.get_full_path())}")
    return None


# ---------------------------------------------------------------- step 2: session details

@role_required("family")
def book_details(request, slug):
    coach = get_object_or_404(CoachProfile, slug=slug)
    if not coach.is_public:
        raise Http404
    if (r := _require_verified(request)):
        return r
    family = request.user.family
    players = list(family.active_players)
    if not players:
        messages.info(request, "First, tell us about your player. It takes a minute.")
        return redirect(f"{reverse('accounts:player_add')}?next={urllib.parse.quote(request.get_full_path())}")
    src = request.POST if request.method == "POST" else request.GET
    start = _parse_start(src.get("start"))
    session_type = src.get("type", "one_on_one")
    if session_type not in dict(coach.session_types):
        session_type = "one_on_one"
    try:
        length = int(src.get("length", 60))
    except ValueError:
        length = 60
    if not coach.price_for(session_type, length):
        length = 60
    if not start:
        messages.info(request, "Pick a time on the coach's calendar.")
        return redirect(coach.get_absolute_url())

    errors, alternatives = [], []
    if not slots.is_available(coach, start, start + timedelta(minutes=length)):
        errors.append("This slot was just booked. Here are the next 3 open times.")
        alternatives = slots.next_open(coach, n=3, length=length, exclude=start)

    fields = list(coach.fields.all())
    offers = list(coach.package_offers.filter(is_active=True, session_type=session_type, length_minutes=length))
    my_packs = [p for p in PackagePurchase.objects.filter(family=family, coach=coach, session_type=session_type, length_minutes=length) if p.is_usable]
    for o in offers:
        o.opt_key = f"buy:{o.pk}"
    for p in my_packs:
        p.opt_key = f"pack:{p.pk}"
    price = coach.price_for(session_type, length)
    q = quote(price)

    draft = {
        "player": src.get("player") or str(players[0].pk), "second_player": src.get("second_player", ""),
        "location": src.get("location") or (str(fields[0].pk) if fields else "family"),
        "family_address": src.get("family_address", family.address), "note": src.get("note", ""),
        "option": src.get("option") or (f"pack:{my_packs[0].pk}" if my_packs else "single"),
        "package_any_player": src.get("package_any_player", ""),
    }
    if request.method == "POST" and not errors:
        player = next((p for p in players if str(p.pk) == draft["player"]), None)
        second = next((p for p in players if str(p.pk) == draft["second_player"]), None)
        if not player:
            errors.append("Please choose a player.")
        if session_type == "sibling" and (not second or second == player):
            errors.append("Choose a second player for a sibling session.")
        if draft["location"] == "family":
            if not coach.allows_family_location:
                errors.append("Please choose one of the coach's fields.")
            elif not draft["family_address"].strip():
                errors.append("Enter the address where you'd like to train.")
        elif not any(str(f.pk) == draft["location"] for f in fields):
            errors.append("Please choose where to train.")
        opt = draft["option"]
        if opt.startswith("pack:"):
            pack = next((p for p in my_packs if f"pack:{p.pk}" == opt), None)
            if not pack:
                errors.append("That package can't be used for this session.")
            elif player and not pack.covers_player(player):
                errors.append(f"That package is for {pack.player.first_name}.")
        elif opt.startswith("buy:") and not any(f"buy:{o.pk}" == opt for o in offers):
            errors.append("That package is no longer available.")
        if not errors:
            request.session["booking_draft"] = {**draft, "coach": coach.pk, "start": start.isoformat(), "length": length, "type": session_type}
            return redirect("bookings:review", slug=coach.slug)

    return render(request, "bookings/book_details.html", {
        "coach": coach, "start": start, "end": start + timedelta(minutes=length), "length": length, "session_type": session_type,
        "players": players, "fields": fields, "offers": offers, "my_packs": my_packs, "price": price, "quote": q,
        "draft": draft, "errors": errors, "alternatives": alternatives,
    })


# ---------------------------------------------------------------- step 3: review and pay

@role_required("family")
def book_review(request, slug):
    coach = get_object_or_404(CoachProfile, slug=slug)
    family = request.user.family
    draft = request.session.get("booking_draft")
    if not draft or draft.get("coach") != coach.pk:
        return redirect(coach.get_absolute_url())
    start = _parse_start(draft["start"])
    length, session_type = draft["length"], draft["type"]
    player = get_object_or_404(Player, pk=draft["player"], family=family, is_active=True)
    second = Player.objects.filter(pk=draft["second_player"] or 0, family=family).first() if session_type == "sibling" else None
    field = coach.fields.filter(pk=draft["location"]).first() if draft["location"] != "family" else None
    opt = draft["option"]
    pack = offer = None
    if opt.startswith("pack:"):
        pack = PackagePurchase.objects.filter(pk=opt[5:], family=family, coach=coach).first()
    elif opt.startswith("buy:"):
        offer = coach.package_offers.filter(pk=opt[4:], is_active=True).first()

    if pack:
        due, q = 0, None
    elif offer:
        q = quote(offer.total_price_cents)
        due = q.family_cents
    else:
        q = quote(coach.price_for(session_type, length))
        due = q.family_cents
    credit = min(family.credit_cents, due)
    charge = due - credit
    needs_waivers = {p: services.missing_waivers(p) for p in filter(None, [player, second])}
    needs_waivers = {p: docs for p, docs in needs_waivers.items() if docs}
    waiver_docs = services.waiver_documents() if needs_waivers else []
    errors, alternatives = [], []

    if request.method == "POST":
        if not request.POST.get("accept_policy"):
            errors.append("Please accept the cancellation policy.")
        if needs_waivers:
            if not all(request.POST.get(f"waiver_{d.slug}") for d in waiver_docs if d.slug != "photo-consent"):
                errors.append("Please read and accept each waiver.")
            if request.POST.get("photo_consent") not in ("yes", "no"):
                errors.append("Please choose whether you consent to photos and video.")
            if len(request.POST.get("signer_name", "").strip()) < 3:
                errors.append("Type your full name to sign.")
        card = None
        if charge > 0 and not errors:
            if request.POST.get("card_choice") == "saved" and family.saved_card_last4:
                card = {"token": "saved", "last4": family.saved_card_last4, "brand": family.saved_card_brand}
            else:
                try:
                    card = get_gateway().tokenize(request.POST.get("card_number"), request.POST.get("card_exp"), request.POST.get("card_cvc"))
                except PaymentError as e:
                    errors.append(str(e))
        if not errors:
            for p in needs_waivers:
                services.sign_waivers(p, request.user, request.POST["signer_name"], request.POST["photo_consent"] == "yes", client_ip(request))
            gcal.sync_busy(coach)  # F-05: check Google again at the moment of booking
            try:
                booking = services.create_booking(
                    family=family, coach=coach, player=player, second_player=second, start=start, length=length,
                    session_type=session_type, field=field, family_address=draft.get("family_address", ""), note=draft.get("note", ""),
                    option="package" if pack else "buy_package" if offer else "single", package=pack, offer=offer,
                    package_any_player=bool(draft.get("package_any_player")), card=card, actor=request.user,
                )
            except BookingError as e:
                errors.append(e.message)
                alternatives = e.alternatives
            else:
                request.session.pop("booking_draft", None)
                if booking.status == S.REQUESTED:
                    messages.success(request, f"Request sent. {coach.first_name} has {SiteSettings.get().request_expiry_hours} hours to accept. Your card is authorized, not charged.")
                else:
                    messages.success(request, "You're booked! A confirmation is on its way to your inbox.")
                return redirect(booking.get_absolute_url())

    return render(request, "bookings/book_review.html", {
        "coach": coach, "start": start, "end": start + timedelta(minutes=length), "length": length, "session_type": session_type,
        "player": player, "second": second, "field": field, "family_address": draft.get("family_address"), "note": draft.get("note"),
        "pack": pack, "offer": offer, "quote": q, "due": due, "credit": credit, "charge": charge, "family": family,
        "needs_waivers": needs_waivers, "waiver_docs": waiver_docs, "errors": errors, "alternatives": alternatives,
        "booking_fee": (q.family_cents - q.price_cents) if q else 0,
        "test_mode": get_gateway().name == "simulated", "request_mode": coach.booking_mode == CoachProfile.BookingMode.REQUEST,
    })


# ---------------------------------------------------------------- booking page

def _booking_for(request, pk):
    b = get_object_or_404(Booking.objects.select_related("coach__user", "family__user", "player", "second_player", "field"), pk=pk)
    u = request.user
    if not u.is_authenticated:
        raise Http404
    if u.is_owner or (u.is_family and b.family.user_id == u.pk) or (u.is_coach and b.coach.user_id == u.pk):
        return b
    raise Http404


def coach_can_see_player_details(b):
    """F-14/F-21: coaches see emergency contact and medical notes only for confirmed sessions, around the session."""
    if b.status not in (S.CONFIRMED, S.COMPLETED, S.NO_SHOW, S.ISSUE):
        return False
    now = timezone.now()
    return b.start - timedelta(hours=48) <= now <= b.end + timedelta(hours=24)


def detail(request, pk):
    b = _booking_for(request, pk)
    u = request.user
    role = "owner" if u.is_owner else ("coach" if u.is_coach else "family")
    pending = b.reschedules.filter(status=RescheduleProposal.Status.PENDING).first()
    preview = services.cancellation_preview(b, u) if b.status in Booking.UPCOMING and not u.is_owner else None
    reschedule_options = []
    if b.status == S.CONFIRMED and not b.has_ended and role != "owner":
        reschedule_options = slots.next_open(b.coach, n=8, length=b.length_minutes)
    gcal_link = outlook_link = None
    if b.status in (S.CONFIRMED, S.REQUESTED):
        fmt = "%Y%m%dT%H%M%SZ"
        utc_s, utc_e = b.start.astimezone(dt_timezone.utc), b.end.astimezone(dt_timezone.utc)
        title = f"Soccer training with {b.coach.public_name}"
        details = f"ConnectMyCoach session. Messages: {url(b.get_absolute_url())}"
        gcal_link = "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode(
            {"action": "TEMPLATE", "text": title, "dates": f"{utc_s.strftime(fmt)}/{utc_e.strftime(fmt)}", "details": details, "location": b.location_label})
        outlook_link = "https://outlook.live.com/calendar/0/deeplink/compose?" + urllib.parse.urlencode(
            {"subject": title, "startdt": utc_s.isoformat(), "enddt": utc_e.isoformat(), "body": details, "location": b.location_label, "path": "/calendar/action/compose", "rru": "addevent"})
    return render(request, "bookings/detail.html", {
        "b": b, "role": role, "pending": pending, "preview": preview, "reschedule_options": reschedule_options,
        "can_review": role == "family" and services.can_review(b),
        "can_report": role == "family" and services.can_report_issue(b),
        "show_player_details": role == "owner" or (role == "coach" and coach_can_see_player_details(b)),
        "gcal_link": gcal_link, "outlook_link": outlook_link, "site": SiteSettings.get(),
        "review": getattr(b, "review", None), "txns": b.transactions.all() if role == "owner" else None,
    })


@require_POST
def action(request, pk, name):
    b = _booking_for(request, pk)
    u = request.user
    is_coach = u.is_coach and b.coach.user_id == u.pk
    is_family = u.is_family and b.family.user_id == u.pk
    if u.is_owner:
        raise PermissionDenied  # owners act from the owner area so every action is audited
    p = request.POST
    try:
        if name == "accept" and is_coach:
            services.accept_request(b, u)
            messages.success(request, "Accepted. The family has been charged and notified.")
        elif name == "decline" and is_coach:
            services.decline_request(b, u, p.get("reason", ""))
            messages.success(request, "Declined. The family's card hold was released.")
        elif name == "cancel" and (is_coach or is_family):
            _, msg = services.cancel_booking(b, u, reason=p.get("reason", ""), weather=bool(p.get("weather")) and is_coach)
            messages.success(request, f"Session cancelled. {msg}")
        elif name in ("complete", "no_show") and is_coach:
            services.mark_complete(b, u, no_show=name == "no_show")
            messages.success(request, "Marked as a no-show." if name == "no_show" else "Marked complete. Your payout is released after the 48-hour review window.")
        elif name == "report" and is_family:
            if len(p.get("description", "").strip()) < 10:
                raise BookingError("Please tell us what went wrong (a sentence or two).")
            services.report_issue(b, u, p["description"], satisfaction=bool(p.get("satisfaction")))
            messages.success(request, "Thanks for telling us. The coach's payout is paused and our team will contact you within 1 business day.")
        elif name == "review" and is_family:
            services.leave_review(b, u, p.get("stars", 0), p.get("text", ""))
            messages.success(request, "Thanks for your review!")
        elif name == "propose" and (is_coach or is_family):
            new_start = _parse_start(p.get("new_start"))
            if not new_start:
                raise BookingError("Pick a new time.")
            services.propose_reschedule(b, u, new_start)
            messages.success(request, "New time proposed. We'll let you know when they reply.")
        elif name == "respond" and (is_coach or is_family):
            prop = get_object_or_404(RescheduleProposal, pk=p.get("proposal"), booking=b)
            services.respond_reschedule(prop, u, accept=p.get("answer") == "accept")
            messages.success(request, "Session moved." if p.get("answer") == "accept" else "Proposal declined. The original time stands.")
        else:
            raise PermissionDenied
    except BookingError as e:
        messages.error(request, e.message)
    return redirect(b.get_absolute_url())


def ics(request, pk):
    b = _booking_for(request, pk)
    fmt = "%Y%m%dT%H%M%SZ"
    s, e = b.start.astimezone(dt_timezone.utc), b.end.astimezone(dt_timezone.utc)

    def esc(t):
        return t.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")

    body = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ConnectMyCoach//EN", "BEGIN:VEVENT",
        f"UID:booking-{b.pk}@connectmycoach", f"DTSTAMP:{timezone.now().astimezone(dt_timezone.utc).strftime(fmt)}",
        f"DTSTART:{s.strftime(fmt)}", f"DTEND:{e.strftime(fmt)}",
        f"SUMMARY:{esc('Soccer training with ' + b.coach.public_name)}", f"LOCATION:{esc(b.location_label)}",
        f"DESCRIPTION:{esc('Details and messages: ' + url(b.get_absolute_url()))}", "END:VEVENT", "END:VCALENDAR", "",
    ])
    resp = HttpResponse(body, content_type="text/calendar")
    resp["Content-Disposition"] = f'attachment; filename="connectmycoach-session-{b.pk}.ics"'
    return resp


# ---------------------------------------------------------------- family dashboard and packages

def family_dashboard(request):
    family = request.user.family
    now = timezone.now()
    bookings = Booking.objects.filter(family=family).select_related("coach__user", "player", "second_player")
    upcoming = bookings.filter(status__in=Booking.UPCOMING, end__gt=now).order_by("start")
    past = bookings.filter(Q(end__lte=now) | ~Q(status__in=Booking.UPCOMING)).order_by("-start")[:30]
    by_player = []
    for p in family.active_players:
        by_player.append((p, [b for b in upcoming if b.player_id == p.pk or b.second_player_id == p.pk]))
    needs_action = [b for b in bookings.filter(status__in=[S.COMPLETED, S.PAID_OUT], completed_at__gte=now - timedelta(days=14)) if services.can_review(b)]
    proposals = RescheduleProposal.objects.filter(booking__family=family, status=RescheduleProposal.Status.PENDING).exclude(proposed_by=request.user)
    packs = [p for p in family.packages.select_related("coach__user") if p.is_usable]
    return render(request, "bookings/family_dashboard.html", {
        "by_player": by_player, "upcoming": upcoming, "past": past, "to_review": needs_action, "proposals": proposals,
        "packs": packs, "family": family,
    })


@role_required("family")
def my_packages(request):
    family = request.user.family
    packs = family.packages.select_related("coach__user", "player").prefetch_related("bookings")
    coaches = list(public_coaches())
    return render(request, "bookings/packages.html", {"packs": packs, "coaches": coaches})


@role_required("family")
@require_POST
def package_choice(request, pk):
    """F-19: when a coach leaves or is suspended, the family picks a refund or a move."""
    pack = get_object_or_404(PackagePurchase, pk=pk, family=request.user.family)
    if pack.coach.is_public:
        messages.error(request, "This coach is still active. Contact us if you need help with this package.")
        return redirect("bookings:packages")
    try:
        if request.POST.get("choice") == "refund":
            amount = services.refund_unused_sessions(pack, request.user, "Family chose a refund after the coach left")
            messages.success(request, f"Refund of ${amount / 100:,.2f} on its way.")
        else:
            new_coach = get_object_or_404(CoachProfile, pk=request.POST.get("coach"))
            services.move_package(pack, new_coach, request.user)
            messages.success(request, f"Your sessions now book with {new_coach.public_name}.")
    except BookingError as e:
        messages.error(request, e.message)
    return redirect("bookings:packages")
