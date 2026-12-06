import json
from io import BytesIO

import pyotp
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from bookings.models import Booking
from coaches.models import CoachProfile
from core.audit import activity, client_ip
from core.decorators import role_required
from core.geo import zip_point
from core.middleware import required_documents_for
from core.models import Notification, SiteSettings
from core.notify import send_plain_email, url

from .forms import AccountForm, CodeForm, LoginForm, PlayerForm, SignupForm
from .models import FamilyProfile, LegalAcceptance, Player, User

VERIFY_SALT = "verify-email"


def _safe_next(request, fallback="core:dashboard"):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return nxt
    return reverse(fallback)


def send_verification(user, next_url=""):
    token = signing.dumps({"u": user.pk, "e": user.email, "n": next_url}, salt=VERIFY_SALT)
    link = url(reverse("accounts:verify_email", args=[token]))
    send_plain_email(user.email, "Confirm your email for ConnectMyCoach",
                     f"Hi {user.first_name},\n\nConfirm your email address to start using ConnectMyCoach:\n{link}\n\n"
                     "This link works for 3 days. If you didn't sign up, you can ignore this email.", user=user)


def signup(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    role = request.GET.get("role", "family")
    if role == "mentor":
        return redirect("mentorship:apply")
    form = SignupForm(request.POST or None, initial={"role": role if role in ("family", "coach") else "family"})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        site = SiteSettings.get()
        with transaction.atomic():
            user = User.objects.create_user(
                email=d["email"], password=d["password"], first_name=d["first_name"].strip(), last_name=d["last_name"].strip(),
                role=d["role"], phone=d["phone"], sms_opt_in=d["sms_opt_in"],
            )
            if user.is_family:
                FamilyProfile.objects.create(user=user, zip_code=d["zip_code"])
            else:
                pt = zip_point(d["zip_code"]) if d["zip_code"] else None
                CoachProfile.objects.create(
                    user=user, home_zip=d["zip_code"], home_lat=pt[0] if pt else None, home_lng=pt[1] if pt else None,
                    min_notice_hours=site.default_min_notice_hours, buffer_minutes=site.default_buffer_minutes,
                )
            for doc in required_documents_for(user):
                LegalAcceptance.objects.create(user=user, document_slug=doc.slug, version=doc.version, ip_address=client_ip(request))
            activity(user, "Signed up")
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        nxt = request.POST.get("next", "")
        send_verification(user, nxt)
        return redirect(f"{reverse('accounts:verify_needed')}?next={nxt}" if nxt else "accounts:verify_needed")
    nxt = request.GET.get("next", "") or request.POST.get("next", "")
    purpose = "mentorship" if (request.GET.get("for") == "mentorship" or request.POST.get("purpose") == "mentorship"
                               or nxt.startswith("/mentorship/")) else ""
    return render(request, "accounts/signup.html", {"form": form, "next": request.GET.get("next", ""), "purpose": purpose})


def verify_email(request, token):
    try:
        data = signing.loads(token, salt=VERIFY_SALT, max_age=60 * 60 * 24 * 3)
    except signing.BadSignature:
        messages.error(request, "That link has expired or isn't valid. Log in and we'll send a new one.")
        return redirect("accounts:login")
    user = get_object_or_404(User, pk=data["u"], email=data["e"])
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
        activity(user, "Confirmed email address")
    messages.success(request, "Thanks, your email is confirmed.")
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    nxt = data.get("n")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    if user.is_family and not user.family.active_players.exists():
        return redirect("accounts:player_add")
    return redirect("core:dashboard")


@login_required
def verify_needed(request):
    if request.user.email_verified:
        return redirect(_safe_next(request))
    if request.method == "POST":
        send_verification(request.user, request.POST.get("next", ""))
        messages.success(request, f"We sent a new link to {request.user.email}.")
        return redirect(request.get_full_path())
    latest = None
    if settings.DEBUG:
        latest = Notification.objects.filter(to=request.user.email, subject__startswith="Confirm your email").first()
    return render(request, "accounts/verify_needed.html", {"latest": latest, "next": request.GET.get("next", "")})


def login_view(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        fails = request.session.get("login_fails", 0)
        if fails >= 8:
            messages.error(request, "Too many attempts. Please reset your password or try again later.")
            return redirect("accounts:password_reset")
        user = authenticate(request, email=form.cleaned_data["email"].lower(), password=form.cleaned_data["password"])
        if user is None or user.deleted_at:
            request.session["login_fails"] = fails + 1
            form.add_error(None, "That email and password don't match. Please try again.")
        elif user.is_owner:
            # F-01: owners log in only after the second verification step.
            request.session["pending_owner_id"] = user.pk
            request.session["mfa_tries"] = 0
            return redirect(f"{reverse('accounts:login_2fa')}?next={request.POST.get('next', '')}")
        else:
            request.session.pop("login_fails", None)
            login(request, user)
            return redirect(_safe_next(request))
    return render(request, "accounts/login.html", {"form": form, "next": request.GET.get("next", "")})


def login_2fa(request):
    uid = request.session.get("pending_owner_id")
    if not uid:
        return redirect("accounts:login")
    user = get_object_or_404(User, pk=uid, role=User.Role.OWNER)
    enrolling = not user.totp_confirmed
    if enrolling and not user.totp_secret:
        user.totp_secret = pyotp.random_base32()
        user.save(update_fields=["totp_secret"])
    totp = pyotp.TOTP(user.totp_secret)
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        request.session["mfa_tries"] = request.session.get("mfa_tries", 0) + 1
        if request.session["mfa_tries"] > 6:
            request.session.flush()
            messages.error(request, "Too many wrong codes. Please log in again.")
            return redirect("accounts:login")
        if totp.verify(form.cleaned_data["code"], valid_window=1):
            if enrolling:
                user.totp_confirmed = True
                user.save(update_fields=["totp_confirmed"])
            nxt = request.POST.get("next")
            login(request, user)
            request.session["mfa_verified"] = True
            activity(user, "Owner login with two-step verification")
            if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
                return redirect(nxt)
            return redirect("owner:dashboard")
        form.add_error("code", "That code didn't match. Codes change every 30 seconds.")
    qr_svg = None
    if enrolling:
        uri = totp.provisioning_uri(name=user.email, issuer_name="ConnectMyCoach")
        img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
        buf = BytesIO()
        img.save(buf)
        qr_svg = buf.getvalue().decode()
    return render(request, "accounts/login_2fa.html", {"form": form, "enrolling": enrolling, "qr_svg": qr_svg,
                                                       "secret": user.totp_secret if enrolling else None, "next": request.GET.get("next", "")})


@require_POST
def logout_view(request):
    logout(request)
    messages.success(request, "You're logged out.")
    return redirect("core:home")


# ---------------------------------------------------------------- players (F-01, F-21)

@role_required("family")
def players(request):
    return render(request, "accounts/players.html", {"players": request.user.family.active_players})


@role_required("family")
def player_edit(request, pk=None):
    family = request.user.family
    player = get_object_or_404(Player, pk=pk, family=family, is_active=True) if pk else None
    form = PlayerForm(request.POST or None, instance=player)
    if request.method == "POST" and form.is_valid():
        p = form.save(commit=False)
        p.family = family
        p.save()
        activity(request.user, f"{'Updated' if pk else 'Added'} player {p.first_name}")
        messages.success(request, f"{p.first_name}'s profile is saved.")
        return redirect(_safe_next(request, "accounts:players"))
    return render(request, "accounts/player_form.html", {"form": form, "player": player, "next": request.GET.get("next", "")})


@role_required("family")
@require_POST
def player_remove(request, pk):
    player = get_object_or_404(Player, pk=pk, family=request.user.family)
    if Booking.objects.filter(player=player, status__in=Booking.UPCOMING).exists():
        messages.error(request, f"{player.first_name} has upcoming sessions. Cancel them first.")
    else:
        player.is_active = False
        player.save(update_fields=["is_active"])
        messages.success(request, f"{player.first_name} was removed.")
    return redirect("accounts:players")


# ---------------------------------------------------------------- account settings

@login_required
def account(request):
    form = AccountForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Your details are saved.")
        return redirect("accounts:account")
    return render(request, "accounts/account.html", {"form": form})


@role_required("family")
def export_data(request):
    """F-21: parents can download their family's data."""
    user = request.user
    fam = user.family
    data = {
        "exported_at": timezone.now().isoformat(),
        "account": {"name": user.get_full_name(), "email": user.email, "phone": user.phone, "zip": fam.zip_code,
                    "address": fam.address, "sms_opt_in": user.sms_opt_in, "credit_cents": fam.credit_cents,
                    "joined": user.date_joined.isoformat()},
        "players": [
            {"first_name": p.first_name, "last_name": p.last_name, "birth_year": p.birth_year, "gender": p.gender,
             "club": p.club, "position": p.position, "level": p.level, "goals": p.goals, "medical_notes": p.medical_notes,
             "emergency_contact": {"name": p.emergency_contact_name, "phone": p.emergency_contact_phone},
             "waivers": [{"document": w.document_slug, "version": w.document_version, "signed_at": w.signed_at.isoformat(),
                          "photo_consent": w.photo_consent} for w in p.waivers.all()]}
            for p in fam.players.all()
        ],
        "bookings": [
            {"id": b.pk, "coach": b.coach.public_name, "player": b.player.first_name, "start": b.start.isoformat(),
             "length_minutes": b.length_minutes, "location": b.location_label, "status": b.status,
             "total_cents": b.total_cents, "refunded_cents": b.refunded_cents}
            for b in fam.bookings.select_related("coach__user", "player")
        ],
        "packages": [
            {"coach": p.coach.public_name, "sessions_total": p.sessions_total, "sessions_left": p.sessions_left,
             "paid_cents": p.family_paid_cents, "expires_at": p.expires_at.isoformat(), "status": p.status}
            for p in fam.packages.all()
        ],
        "reviews": [{"coach": r.coach.public_name, "stars": r.stars, "text": r.text, "created_at": r.created_at.isoformat()} for r in fam.reviews.all()],
        "messages": [
            {"with": t.counterpart_name, "messages": [{"from": m.sender.public_name, "at": m.created_at.isoformat(), "body": m.body} for m in t.messages.all()]}
            for t in fam.threads.all()
        ],
        "legal_acceptances": [{"document": a.document_slug, "version": a.version, "accepted_at": a.accepted_at.isoformat()} for a in user.legal_acceptances.all()],
    }
    activity(user, "Downloaded family data")
    resp = HttpResponse(json.dumps(data, indent=2), content_type="application/json")
    resp["Content-Disposition"] = 'attachment; filename="connectmycoach-family-data.json"'
    return resp


@login_required
def delete_account(request):
    """F-21: delete family data. Payment and waiver records are kept for legal reasons."""
    user = request.user
    if user.is_owner:
        messages.error(request, "Owner accounts are removed by another owner.")
        return redirect("accounts:account")
    upcoming = Booking.objects.filter(status__in=Booking.UPCOMING, end__gt=timezone.now())
    upcoming = upcoming.filter(family__user=user) if user.is_family else upcoming.filter(coach__user=user)
    if request.method == "POST":
        if request.POST.get("confirm", "").strip().upper() != "DELETE":
            messages.error(request, 'Type DELETE to confirm.')
        elif upcoming.exists():
            messages.error(request, "Please cancel your upcoming sessions first.")
        else:
            anonymize_user(user)
            logout(request)
            messages.success(request, "Your account and personal data have been deleted.")
            return redirect("core:home")
    return render(request, "accounts/delete_account.html", {"upcoming": upcoming})


@transaction.atomic
def anonymize_user(user, by=None):
    from messaging.models import Message

    activity(user, "Account deleted", actor=by)
    if user.is_family:
        for p in user.family.players.all():
            p.first_name, p.last_name = "Deleted", "Player"
            p.club = p.goals = p.emergency_contact_name = p.emergency_contact_phone = ""
            p.medical_notes_encrypted = ""
            p.is_active = False
            p.save()
        fam = user.family
        fam.address = ""
        fam.save()
    if user.is_coach:
        c = user.coach
        c.status = CoachProfile.Status.SUSPENDED
        c.status_reason = "Account deleted"
        c.bio = c.highlights = ""
        c.photo = None
        c.save()
    Message.objects.filter(sender=user).update(body="[message deleted]")
    user.email = f"deleted-{user.pk}@deleted.invalid"
    user.first_name, user.last_name, user.phone = "Deleted", "User", ""
    user.sms_opt_in = False
    user.is_active = False
    user.deleted_at = timezone.now()
    user.set_unusable_password()
    user.save()
