"""Owner (admin) area: every record on the site, found and managed in one place (F-02, F-10, F-12, F-13, F-22, F-24)."""
import mimetypes
import secrets
from datetime import datetime, timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.forms import modelform_factory
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from accounts.models import FamilyProfile, Player, User
from accounts.forms import OutboxPasswordResetForm
from accounts.views import anonymize_user
from bookings import jobs, services
from bookings.models import Booking, PackagePurchase, PaymentTransaction, Review
from bookings.services import BookingError
from coaches.forms import ProfileForm
from coaches.models import CoachProfile
from coaches.search import public_coaches
from core.audit import audit
from core.decorators import owner_required
from core.models import FAQ, AuditLog, ConcernReport, Founder, LegalDocument, Notification, SiteSettings
from core.notify import notify, url
from core.templatetags.cmc import money
from messaging.masking import mask
from messaging.models import Thread

from . import analytics
from .listing import Col, listing

S = Booking.Status


def _cents(value):
    try:
        return int(round(float(value) * 100))
    except (TypeError, ValueError):
        return 0


def _badge(text, tone="muted"):
    return format_html('<span class="badge badge-{}">{}</span>', tone, text)


# ---------------------------------------------------------------- dashboard

@owner_required
def dashboard(request):
    now = timezone.now()
    kind = request.GET.get("period", "week")
    rows = analytics.table("month" if kind == "month" else "week", 6 if kind == "month" else 8)
    return render(request, "owner/dashboard.html", {
        "rows": rows, "kind": kind, "current": rows[0] if rows else None, "previous": rows[1] if len(rows) > 1 else None,
        "queues": [
            ("Coach applications waiting", CoachProfile.objects.filter(status=CoachProfile.Status.SUBMITTED).count(), reverse("owner:coaches") + "?status=submitted"),
            ("Issues reported (payouts paused)", Booking.objects.filter(status=S.ISSUE).count(), reverse("owner:bookings") + "?status=issue_reported"),
            ("New safety and support reports", ConcernReport.objects.filter(status=ConcernReport.Status.NEW).count(), reverse("owner:reports") + "?status=new"),
            ("Profile edits to review", CoachProfile.objects.filter(edits_flagged=True).count(), reverse("owner:coaches") + "?flagged=yes"),
            ("Background checks expiring in 30 days", CoachProfile.objects.filter(bg_status="clear", bg_expires_on__lte=timezone.localdate() + timedelta(days=30)).count(), reverse("owner:coaches") + "?expiring=yes"),
            ("Requests waiting on coaches", Booking.objects.filter(status=S.REQUESTED, request_expires_at__gt=now).count(), reverse("owner:bookings") + "?status=requested"),
        ],
        "totals": {
            "families": FamilyProfile.objects.count(), "coaches_live": public_coaches().count(),
            "upcoming": Booking.objects.filter(status=S.CONFIRMED, start__gt=now).count(),
        },
    })


@owner_required
@require_POST
def run_jobs(request):
    result = jobs.run_all()
    audit(request, "Ran scheduled jobs", details=str(result))
    messages.success(request, "Jobs ran: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in result.items()))
    return redirect(request.POST.get("next") or "owner:dashboard")


# ---------------------------------------------------------------- view as (F-02)

@owner_required
@require_POST
def view_as(request, user_id):
    target = get_object_or_404(User, pk=user_id)
    if target.is_owner:
        messages.error(request, "You can't view as another owner.")
        return redirect("owner:dashboard")
    request.session["view_as_user_id"] = target.pk
    audit(request, "Started viewing as", target, subject_user=target)
    return redirect("core:dashboard")


def view_as_stop(request):
    uid = request.session.pop("view_as_user_id", None)
    if uid and request.user.is_authenticated and request.user.is_owner:
        target = User.objects.filter(pk=uid).first()
        audit(request, "Stopped viewing as", target)
        if target and target.is_family:
            return redirect("owner:family", pk=target.family.pk)
        if target and target.is_coach:
            return redirect("owner:coach", pk=target.coach.pk)
    return redirect("owner:dashboard")


# ---------------------------------------------------------------- families and players

@owner_required
def families(request):
    qs = FamilyProfile.objects.select_related("user").annotate(n_players=Count("players", distinct=True), n_bookings=Count("bookings", distinct=True)).order_by("-created_at")
    return listing(
        request, title="Families", qs=qs, csv_name="families",
        search=["user__first_name", "user__last_name", "user__email", "user__phone", "zip_code", "players__first_name", "players__last_name"],
        filters=[{"name": "suspended", "label": "Account", "lookup": "user__is_suspended", "bool": True, "choices": [("no", "Active"), ("yes", "Suspended")]}],
        date_field="created_at", row_link=lambda f: reverse("owner:family", args=[f.pk]),
        columns=[
            Col("Parent", lambda f: f.user.get_full_name()), Col("Email", "user__email"), Col("Phone", "user__phone"),
            Col("ZIP", "zip_code"), Col("Players", "n_players"), Col("Bookings", "n_bookings"),
            Col("Status", lambda f: "Deleted" if f.user.deleted_at else "Suspended" if f.user.is_suspended else "Active"),
            Col("Joined", lambda f: timezone.localtime(f.created_at).strftime("%Y-%m-%d")),
        ],
    )


class FamilyEditForm(forms.Form):
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    phone = forms.CharField(max_length=20, required=False)
    zip_code = forms.CharField(max_length=10, required=False)
    address = forms.CharField(max_length=255, required=False)


@owner_required
def family(request, pk):
    fam = get_object_or_404(FamilyProfile.objects.select_related("user"), pk=pk)
    user = fam.user
    form = FamilyEditForm(initial={"first_name": user.first_name, "last_name": user.last_name, "email": user.email,
                                   "phone": user.phone, "zip_code": fam.zip_code, "address": fam.address})
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "edit":
            form = FamilyEditForm(request.POST)
            if form.is_valid():
                d = form.cleaned_data
                if User.objects.filter(email=d["email"].lower()).exclude(pk=user.pk).exists():
                    form.add_error("email", "Another account uses this email.")
                else:
                    changes = [k for k in ("first_name", "last_name", "email", "phone") if getattr(user, k) != (d[k].lower() if k == "email" else d[k])]
                    user.first_name, user.last_name, user.email, user.phone = d["first_name"], d["last_name"], d["email"].lower(), d["phone"]
                    user.save()
                    fam.zip_code, fam.address = d["zip_code"], d["address"]
                    fam.save()
                    audit(request, "Edited family", fam, details=", ".join(changes) or "address", subject_user=user)
                    messages.success(request, "Saved.")
                    return redirect(request.path)
        elif act == "notes":
            user.owner_notes = request.POST.get("owner_notes", "")
            user.save(update_fields=["owner_notes"])
            audit(request, "Updated owner notes", fam)
            messages.success(request, "Notes saved.")
            return redirect(request.path)
        elif act in ("suspend", "unsuspend"):
            user.is_suspended = act == "suspend"
            user.suspended_reason = request.POST.get("reason", "") if act == "suspend" else ""
            user.save(update_fields=["is_suspended", "suspended_reason"])
            audit(request, f"{act.title()}ed family", fam, details=user.suspended_reason, subject_user=user)
            messages.success(request, "Account updated.")
            return redirect(request.path)
        elif act == "credit":
            amount = _cents(request.POST.get("amount"))
            if amount > 0:
                fam.credit_cents += amount
                fam.save(update_fields=["credit_cents"])
                PaymentTransaction.objects.create(kind=PaymentTransaction.Kind.CREDIT_ISSUED, family=fam, amount_cents=amount,
                                                  note=request.POST.get("reason", "Owner credit")[:255], created_by=request.real_user if hasattr(request, "real_user") else request.user)
                audit(request, "Added account credit", fam, details=f"{money(amount)} {request.POST.get('reason', '')}", subject_user=user)
                notify(user, "account", "We added credit to your account", f"{money(amount)} of credit was added. It's applied automatically at your next booking.")
                messages.success(request, f"{money(amount)} credit added.")
            return redirect(request.path)
        elif act == "delete":
            if request.POST.get("confirm") == "DELETE":
                if Booking.objects.filter(family=fam, status__in=Booking.UPCOMING, end__gt=timezone.now()).exists():
                    messages.error(request, "Cancel this family's upcoming sessions first.")
                else:
                    audit(request, "Deleted family account", fam, subject_user=user)
                    anonymize_user(user, by=request.user)
                    messages.success(request, "Account deleted. Payment and waiver records were kept.")
                return redirect(request.path)
            messages.error(request, "Type DELETE to confirm.")
    bookings = fam.bookings.select_related("coach__user", "player").order_by("-start")
    return render(request, "owner/family.html", {
        "fam": fam, "u": user, "form": form, "players": fam.players.all(), "bookings": bookings[:50],
        "payments": PaymentTransaction.objects.filter(Q(family=fam) | Q(booking__family=fam) | Q(package__family=fam)).distinct()[:50],
        "packs": fam.packages.select_related("coach__user"), "reviews": fam.reviews.select_related("coach__user"),
        "threads": fam.threads.select_related("coach__user", "mentor__user"), "activity": user.activity.select_related("actor")[:50],
        "acceptances": user.legal_acceptances.all()[:20], "reports": ConcernReport.objects.filter(reporter=user),
    })


@owner_required
def players(request):
    qs = Player.objects.select_related("family__user").order_by("first_name")
    return listing(
        request, title="Players", qs=qs, csv_name="players",
        search=["first_name", "last_name", "club", "family__user__last_name", "family__user__email"],
        filters=[{"name": "level", "label": "Level", "lookup": "level", "choices": Player.Level.choices},
                 {"name": "active", "label": "Status", "lookup": "is_active", "bool": True, "choices": [("yes", "Active"), ("no", "Removed")]}],
        row_link=lambda p: reverse("owner:player", args=[p.pk]),
        columns=[Col("Player", lambda p: f"{p.first_name} {p.last_name}"), Col("Birth year", "birth_year"), Col("Age group", "age_group"),
                 Col("Gender", "get_gender_display"), Col("Club", "club"), Col("Position", "get_position_display"), Col("Level", "get_level_display"),
                 Col("Parent", lambda p: p.family.user.get_full_name()), Col("Waivers", lambda p: "Signed" if not services.missing_waivers(p) else "Missing")],
    )


@owner_required
def player(request, pk):
    from accounts.forms import PlayerForm

    p = get_object_or_404(Player.objects.select_related("family__user"), pk=pk)
    form = PlayerForm(request.POST or None, instance=p)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request, "Edited player", p, details=", ".join(form.changed_data), subject_user=p.family.user)
        messages.success(request, "Saved.")
        return redirect(request.path)
    audit(request, "Viewed player record (incl. medical notes)", p)
    return render(request, "owner/player.html", {"p": p, "form": form, "waivers": p.waivers.all(),
                                                 "bookings": Booking.objects.filter(Q(player=p) | Q(second_player=p)).select_related("coach__user")})


# ---------------------------------------------------------------- coaches (F-12, F-13)

@owner_required
def coaches(request):
    qs = CoachProfile.objects.select_related("user").order_by("-created_at")
    if request.GET.get("expiring") == "yes":
        qs = qs.filter(bg_status="clear", bg_expires_on__lte=timezone.localdate() + timedelta(days=30))
    return listing(
        request, title="Coaches", qs=qs, csv_name="coaches",
        search=["user__first_name", "user__last_name", "user__email", "university", "home_zip"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": CoachProfile.Status.choices},
                 {"name": "bg", "label": "Background check", "lookup": "bg_status", "choices": CoachProfile.BGStatus.choices},
                 {"name": "flagged", "label": "Edits to review", "lookup": "edits_flagged", "bool": True, "choices": [("yes", "Flagged")]},
                 {"name": "featured", "label": "Featured", "lookup": "is_featured", "bool": True, "choices": [("yes", "Featured"), ("no", "Not featured")]}],
        date_field="created_at", row_link=lambda c: reverse("owner:coach", args=[c.pk]),
        columns=[Col("Coach", lambda c: c.user.get_full_name()), Col("Email", "user__email"), Col("University", "university"),
                 Col("Status", lambda c: _badge(c.get_status_display(), "ok" if c.status == "approved" else "warn" if c.status in ("submitted", "needs_info") else "muted")),
                 Col("Background", "get_bg_status_display"), Col("Expires", "bg_expires_on"),
                 Col("Verified", lambda c: "Yes" if c.is_verified else "No"), Col("Payouts", lambda c: "On" if c.payouts_enabled else "Off"),
                 Col("Rating", lambda c: f"{c.rating_avg:.1f} ({c.rating_count})" if c.rating_count else "New"),
                 Col("Flags", lambda c: "Edits to review" if c.edits_flagged else "")],
    )


class VerificationForm(forms.ModelForm):
    class Meta:
        model = CoachProfile
        fields = ["bg_provider", "bg_status", "bg_completed_on", "bg_expires_on", "roster_verified", "id_verified",
                  "safesport_completed_on", "is_featured", "featured_highlight", "featured_order", "booking_mode"]
        widgets = {f: forms.DateInput(attrs={"type": "date"}) for f in ("bg_completed_on", "bg_expires_on", "safesport_completed_on")}

    def clean(self):
        d = super().clean()
        if d.get("bg_completed_on") and not d.get("bg_expires_on"):
            d["bg_expires_on"] = d["bg_completed_on"] + timedelta(days=365)  # F-12: re-check every 12 months
        return d


@owner_required
def coach(request, pk):
    c = get_object_or_404(CoachProfile.objects.select_related("user"), pk=pk)
    vform = VerificationForm(instance=c)
    pform = ProfileForm(instance=c, prefix="p")
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "verify":
            vform = VerificationForm(request.POST, instance=c)
            if vform.is_valid():
                if "bg_expires_on" in vform.changed_data:
                    c.bg_expiry_warned = False
                vform.save()
                audit(request, "Updated verification", c, details=", ".join(vform.changed_data), subject_user=c.user)
                messages.success(request, "Verification saved.")
                return redirect(request.path)
        elif act == "profile":
            pform = ProfileForm(request.POST, request.FILES, instance=c, prefix="p")
            if pform.is_valid():
                pform.save()
                audit(request, "Edited coach profile", c, details=", ".join(pform.changed_data), subject_user=c.user)
                messages.success(request, "Profile saved.")
                return redirect(request.path)
        elif act == "approve":
            if not c.can_be_approved:
                messages.error(request, "This coach can't be approved yet: every checklist item must be done, payouts connected, and the coach must not be on an F-1 visa.")
            else:
                c.status, c.approved_at, c.status_reason = CoachProfile.Status.APPROVED, timezone.now(), ""
                c.save()
                audit(request, "Approved coach", c, subject_user=c.user)
                notify(c.user, "coach_status", "You're approved on ConnectMyCoach",
                       f"Congratulations, your profile is live and families can book you.\nSee it: {url(c.get_absolute_url())}")
                messages.success(request, "Approved. The coach now appears in search.")
            return redirect(request.path)
        elif act in ("reject", "needs_info"):
            reason = request.POST.get("reason", "").strip()
            if not reason:
                messages.error(request, "Please give a reason. The coach will see it.")
                return redirect(request.path)
            c.status = CoachProfile.Status.REJECTED if act == "reject" else CoachProfile.Status.NEEDS_INFO
            c.status_reason = reason
            c.save()
            audit(request, "Rejected coach" if act == "reject" else "Asked coach for more info", c, details=reason, subject_user=c.user)
            notify(c.user, "coach_status", "An update on your application" if act == "reject" else "We need a little more information",
                   f"{reason}\n\n" + ("" if act == "reject" else f"Update your profile and submit again: {url('/dashboard/')}"))
            messages.success(request, "Coach notified.")
            return redirect(request.path)
        elif act == "suspend":
            reason = request.POST.get("reason", "").strip() or "Suspended by ConnectMyCoach"
            n = services.suspend_coach(c, request.user, reason)
            audit(request, "Suspended coach", c, details=f"{reason}; {n} upcoming sessions cancelled and refunded", subject_user=c.user)
            notify(c.user, "coach_status", "Your profile has been suspended", f"{reason}\nContact us with any questions.")
            messages.success(request, f"Suspended. Profile hidden; {n} upcoming sessions cancelled with full refunds and families notified.")
            return redirect(request.path)
        elif act == "reinstate":
            c.status, c.status_reason = CoachProfile.Status.APPROVED, ""
            c.save()
            audit(request, "Reinstated coach", c, subject_user=c.user)
            messages.success(request, "Reinstated.")
            return redirect(request.path)
        elif act == "clear_flag":
            c.edits_flagged, c.edits_flagged_fields = False, ""
            c.save(update_fields=["edits_flagged", "edits_flagged_fields"])
            audit(request, "Reviewed profile edits", c)
            messages.success(request, "Edits marked as reviewed.")
            return redirect(request.path)
        elif act == "notes":
            c.owner_notes = request.POST.get("owner_notes", "")
            c.save(update_fields=["owner_notes"])
            audit(request, "Updated owner notes", c)
            messages.success(request, "Notes saved.")
            return redirect(request.path)
    b = c.bookings.select_related("family__user", "player")
    return render(request, "owner/coach.html", {
        "c": c, "vform": vform, "pform": pform, "checklist": c.application_checklist(),
        "bookings": b.order_by("-start")[:30],
        "earned": PaymentTransaction.objects.filter(coach=c).aggregate(s=Sum("player_cents"))["s"] or 0,
        "pending": b.filter(status=S.REQUESTED, package__isnull=True).aggregate(s=Sum("price_cents"))["s"] or 0,
        "reviews": c.reviews.select_related("family__user", "booking__player"), "activity": c.user.activity.select_related("actor")[:50],
        "reports": c.reports.all(), "fields": c.fields.all(), "rules": c.availability_rules.all(), "packs": c.package_offers.all(),
        "agreements": c.user.legal_acceptances.all(),
    })


@owner_required
def coach_file(request, pk, which):
    c = get_object_or_404(CoachProfile, pk=pk)
    f = {"school": c.school_approval_file, "training": c.safesport_certificate}.get(which)
    if not f:
        raise Http404
    audit(request, f"Opened coach document ({which})", c)
    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    return FileResponse(f.open("rb"), content_type=ctype)


# ---------------------------------------------------------------- bookings and money (F-07, F-10, F-18)

@owner_required
def bookings(request):
    qs = Booking.objects.select_related("coach__user", "family__user", "player").order_by("-start")
    return listing(
        request, title="Bookings", qs=qs, csv_name="bookings",
        search=["coach__user__first_name", "coach__user__last_name", "family__user__first_name", "family__user__last_name", "family__user__email", "player__first_name", "location_label"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": Booking.Status.choices},
                 {"name": "type", "label": "Paid with", "lookup": "package__isnull", "bool": True, "choices": [("yes", "Card"), ("no", "Package")]}],
        date_field="start", row_link=lambda b: reverse("owner:booking", args=[b.pk]),
        columns=[Col("#", "pk"), Col("When (ET)", lambda b: timezone.localtime(b.start).strftime("%Y-%m-%d %H:%M")),
                 Col("Coach", lambda b: b.coach.user.get_full_name()), Col("Family", lambda b: b.family.user.get_full_name()),
                 Col("Player", lambda b: b.players_label), Col("Length", "length_minutes"), Col("Location", "location_label"),
                 Col("Status", lambda b: _badge(b.get_status_display(), b.status_tone)), Col("Price", lambda b: money(b.price_cents)),
                 Col("Platform fee", lambda b: money(b.fee_cents)), Col("Family paid", lambda b: money(b.total_cents)),
                 Col("Processing", lambda b: money(b.processing_fee_cents)), Col("Refunded", lambda b: money(b.refunded_cents) if b.refunded_cents else ""),
                 Col("Coach keeps", lambda b: money(b.coach_share_cents))],
    )


@owner_required
def booking(request, pk):
    b = get_object_or_404(Booking.objects.select_related("coach__user", "family__user", "player"), pk=pk)
    if request.method == "POST":
        act = request.POST.get("action")
        u = request.user
        try:
            if act == "cancel":
                refund = request.POST.get("refund")
                _, msg = services.cancel_booking(b, u, reason=request.POST.get("reason", ""),
                                                 refund_cents=None if not refund else _cents(refund))
                audit(request, "Cancelled booking", b, details=f"{request.POST.get('reason', '')} {msg}", subject_user=b.family.user)
                messages.success(request, f"Cancelled. {msg}")
            elif act == "refund":
                services.owner_refund(b, u, _cents(request.POST.get("amount")), request.POST.get("reason", ""))
                audit(request, "Refunded booking", b, details=f"{request.POST.get('amount')} {request.POST.get('reason', '')}", subject_user=b.family.user)
                messages.success(request, "Refund recorded and the family notified.")
            elif act == "resolve":
                refund = _cents(request.POST.get("refund"))
                services.resolve_issue(b, u, refund_cents=refund, note=request.POST.get("note", ""))
                audit(request, "Resolved reported issue", b, details=f"refund {money(refund)}; {request.POST.get('note', '')}", subject_user=b.family.user)
                messages.success(request, "Issue resolved.")
            elif act in ("complete", "no_show"):
                services.mark_complete(b, u, no_show=act == "no_show")
                audit(request, f"Marked booking {act.replace('_', '-')}", b)
                messages.success(request, "Updated.")
            elif act == "move":
                new_start = datetime.fromisoformat(request.POST.get("new_start"))
                new_start = timezone.make_aware(new_start) if timezone.is_naive(new_start) else new_start
                old = b.start
                b.start, b.end = new_start, new_start + timedelta(minutes=b.length_minutes)
                b.reminder_sent = False
                b.save()
                audit(request, "Moved booking time", b, details=f"from {old.isoformat()} to {new_start.isoformat()}")
                for person in (b.family.user, b.coach.user):
                    notify(person, "booking_rescheduled", "Your session time changed",
                           f"ConnectMyCoach moved your session to {timezone.localtime(b.start):%A, %B %-d at %-I:%M %p ET}.")
                messages.success(request, "Moved and both sides notified.")
        except (BookingError, ValueError) as e:
            messages.error(request, getattr(e, "message", str(e)))
        return redirect(request.path)
    return render(request, "owner/booking.html", {"b": b, "txns": b.transactions.all(), "review": getattr(b, "review", None),
                                                  "reports": b.reports.all(), "reschedules": b.reschedules.all()})


@owner_required
def payments(request):
    qs = PaymentTransaction.objects.select_related("booking", "package", "family__user", "coach__user").order_by("-created_at")
    return listing(
        request, title="Payments", qs=qs, csv_name="payments", search=["processor_ref", "family__user__email", "family__user__last_name", "coach__user__last_name", "note"],
        filters=[{"name": "kind", "label": "Type", "lookup": "kind", "choices": PaymentTransaction.Kind.choices}],
        date_field="created_at",
        intro="Direct charges on each player's Stripe account, application fees, refunds and processing owed, each matched to its booking or package.",
        columns=[Col("Date (ET)", lambda t: timezone.localtime(t.created_at).strftime("%Y-%m-%d %H:%M")), Col("Type", "get_kind_display"),
                 Col("Amount", lambda t: money(t.amount_cents)), Col("Application fee", lambda t: money(t.fee_cents) if t.fee_cents else ""),
                 Col("Processing", lambda t: money(t.processing_fee_cents) if t.processing_fee_cents else ""),
                 Col("Player's balance", lambda t: money(t.player_cents) if t.player_cents else ""),
                 Col("Booking", lambda t: f"#{t.booking_id}" if t.booking_id else "", link=lambda t: reverse("owner:booking", args=[t.booking_id]) if t.booking_id else None),
                 Col("Package", lambda t: f"#{t.package_id}" if t.package_id else "", link=lambda t: reverse("owner:package", args=[t.package_id]) if t.package_id else None),
                 Col("Family", lambda t: t.family.user.get_full_name() if t.family else ""), Col("Coach", lambda t: t.coach.user.get_full_name() if t.coach else ""),
                 Col("Processor ID", "processor_ref"), Col("Note", "note")],
    )


@owner_required
def packages(request):
    qs = PackagePurchase.objects.select_related("coach__user", "family__user", "player").order_by("-created_at")
    return listing(
        request, title="Packages", qs=qs, csv_name="packages", search=["family__user__last_name", "family__user__email", "coach__user__last_name"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": PackagePurchase.Status.choices}],
        date_field="created_at", row_link=lambda p: reverse("owner:package", args=[p.pk]),
        columns=[Col("#", "pk"), Col("Family", lambda p: p.family.user.get_full_name()), Col("Coach", lambda p: p.coach.user.get_full_name()),
                 Col("Player", lambda p: p.player.first_name if p.player else "Any player"), Col("Sessions", "sessions_total"),
                 Col("Left", "sessions_left"), Col("Paid", lambda p: money(p.family_paid_cents)),
                 Col("Expires", lambda p: timezone.localtime(p.expires_at).strftime("%Y-%m-%d")), Col("Status", "get_status_display")],
    )


@owner_required
def package(request, pk):
    p = get_object_or_404(PackagePurchase.objects.select_related("coach__user", "family__user"), pk=pk)
    if request.method == "POST":
        act = request.POST.get("action")
        try:
            if act == "extend":
                d = datetime.fromisoformat(request.POST["expires"])
                p.expires_at = timezone.make_aware(datetime.combine(d.date(), datetime.max.time().replace(microsecond=0)))
                if p.status == PackagePurchase.Status.CLOSED:
                    p.status = PackagePurchase.Status.ACTIVE
                p.save()
                audit(request, "Extended package expiry", p, details=request.POST["expires"], subject_user=p.family.user)
                messages.success(request, "Expiry updated.")
            elif act == "refund":
                amount = services.refund_unused_sessions(p, request.user, request.POST.get("reason", ""))
                audit(request, "Refunded unused package sessions", p, details=money(amount), subject_user=p.family.user)
                messages.success(request, f"Refunded {money(amount)}.")
        except (BookingError, ValueError, KeyError) as e:
            messages.error(request, getattr(e, "message", "Please check the form and try again."))
        return redirect(request.path)
    return render(request, "owner/package.html", {"p": p, "history": p.bookings.order_by("start"), "txns": p.transactions.all()})


# ---------------------------------------------------------------- reviews, messages, reports

@owner_required
def reviews(request):
    if request.method == "POST":
        r = get_object_or_404(Review, pk=request.POST.get("id"))
        hide = request.POST.get("action") == "hide"
        reason = request.POST.get("reason", "").strip()
        if hide and not reason:
            messages.error(request, "Give a reason for hiding the review.")
        else:
            r.is_hidden, r.hidden_reason = hide, reason if hide else f"Restored: {reason}" if reason else ""
            r.save(update_fields=["is_hidden", "hidden_reason"])
            services.recompute_rating(r.coach)  # F-09: hiding recalculates the average at once
            audit(request, "Hid review" if hide else "Restored review", r, details=reason)
            messages.success(request, "Review hidden." if hide else "Review restored.")
        return redirect(request.get_full_path())
    qs = Review.objects.select_related("coach__user", "family__user", "booking__player").order_by("-created_at")
    q = request.GET.get("q", "")
    if q:
        qs = qs.filter(Q(text__icontains=q) | Q(coach__user__last_name__icontains=q) | Q(family__user__last_name__icontains=q))
    if request.GET.get("hidden") in ("yes", "no"):
        qs = qs.filter(is_hidden=request.GET["hidden"] == "yes")
    if request.GET.get("export") == "csv":
        return listing(request, title="Reviews", qs=qs, csv_name="reviews", columns=[
            Col("Date", lambda r: r.created_at.date()), Col("Coach", lambda r: r.coach.user.get_full_name()), Col("Parent", lambda r: r.family.user.get_full_name()),
            Col("Stars", "stars"), Col("Text", "text"), Col("Coach reply", "coach_reply"), Col("Hidden", "is_hidden"), Col("Reason", "hidden_reason")])
    return render(request, "owner/reviews.html", {"reviews": qs[:200], "q": q})


@owner_required
def threads(request):
    qs = Thread.objects.select_related("family__user", "coach__user", "mentor__user").annotate(n=Count("messages")).order_by("-last_message_at")
    return listing(
        request, title="Messages", qs=qs, csv_name="threads", search=["family__user__last_name", "family__user__email", "coach__user__last_name", "mentor__user__last_name", "messages__body"],
        intro="Read-only access to every conversation, for safety and disputes. Owners can read any thread (stated in the Terms).",
        filters=[{"name": "flagged", "label": "Contact info shared", "lookup": "messages__contained_contact_info", "bool": True, "choices": [("yes", "Yes")]},
                 {"name": "review", "label": "Off-platform flag", "lookup": "messages__review", "choices": [("open", "To review"), ("warned", "Sender warned"), ("removed", "Account removed")]}],
        row_link=lambda t: reverse("owner:thread", args=[t.pk]),
        columns=[Col("Family", lambda t: t.family.user.get_full_name()), Col("Coach or mentor", lambda t: t.counterpart.user.get_full_name() + (" (mentor)" if t.is_mentorship else "")), Col("Messages", "n"),
                 Col("Last message", lambda t: timezone.localtime(t.last_message_at).strftime("%Y-%m-%d %H:%M") if t.last_message_at else "")],
    )


@owner_required
def thread(request, pk):
    t = get_object_or_404(Thread.objects.select_related("family__user", "coach__user", "mentor__user"), pk=pk)
    audit(request, "Read message thread", t)
    return render(request, "owner/thread.html", {"t": t, "msgs": [{"m": m, "masked": mask(m.body)[1]} for m in t.messages.select_related("sender")]})


@owner_required
def reports(request):
    qs = ConcernReport.objects.select_related("about_coach__user", "about_mentor__user", "booking").order_by("-created_at")
    return listing(
        request, title="Safety and support reports", qs=qs, csv_name="reports", search=["name", "email", "description"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": ConcernReport.Status.choices},
                 {"name": "category", "label": "Category", "lookup": "category", "choices": ConcernReport.Category.choices}],
        date_field="created_at", row_link=lambda r: reverse("owner:report", args=[r.pk]),
        columns=[Col("Filed (ET)", lambda r: timezone.localtime(r.created_at).strftime("%Y-%m-%d %H:%M")),
                 Col("Category", lambda r: _badge(r.get_category_display(), "bad" if r.is_urgent else "muted")),
                 Col("From", "name"), Col("About", lambda r: r.about_coach.user.get_full_name() if r.about_coach else (f"Mentor {r.about_mentor.display_name}" if r.about_mentor else "")),
                 Col("Booking", lambda r: f"#{r.booking_id}" if r.booking_id else ""), Col("Status", "get_status_display"),
                 Col("Summary", lambda r: r.description[:80])],
    )


@owner_required
def report(request, pk):
    r = get_object_or_404(ConcernReport, pk=pk)
    if request.method == "POST":
        r.status = request.POST.get("status", r.status)
        r.owner_note = request.POST.get("owner_note", r.owner_note)
        r.save()
        audit(request, "Updated report", r, details=f"status {r.status}")
        messages.success(request, "Report updated.")
        return redirect(request.path)
    return render(request, "owner/report.html", {"r": r, "statuses": ConcernReport.Status.choices})


# ---------------------------------------------------------------- content and settings

ContentForm = modelform_factory(SiteSettings, fields=["hero_headline", "hero_subhead", "mission_title", "mission_text", "trust_text", "contact_email"],
                                widgets={"mission_text": forms.Textarea(attrs={"rows": 5})})
SettingsForm = modelform_factory(SiteSettings, fields=[
    # Dec 6 training prices: built from each player's rate (replaces the old F-07 fee settings)
    "single_player_share_pct", "package_rate_pct", "small_pack_sessions", "small_pack_discount_pct", "top_package_price_cents",
    "top_package_discount_pct", "top_package_min_sessions", "top_package_max_sessions", "package_default_expiry_days",
    "processing_fee_pct", "processing_fee_fixed_cents", "stripe_account_type", "min_rate_dollars", "max_rate_dollars",
    # booking defaults
    "free_cancel_hours", "request_expiry_hours", "default_min_notice_hours", "default_buffer_minutes", "auto_complete_hours",
    "issue_window_hours", "review_window_days", "coach_cancel_flag_count", "service_area_prefixes",
    # NIL (F-31) and screening (F-12)
    "nil_threshold_cents", "nil_report_business_days", "screening_valid_days", "references_required",
    "adverse_action_wait_business_days", "screening_fee_payer", "screening_fee_cents"],
    widgets={"service_area_prefixes": forms.Textarea(attrs={"rows": 2}), "stripe_account_type": forms.RadioSelect,
             "screening_fee_payer": forms.RadioSelect})
from .mentorship import FounderForm  # noqa: E402  (one founder form, with every field)
FAQForm = modelform_factory(FAQ, fields=["question", "answer", "audience", "order"], widgets={"answer": forms.Textarea(attrs={"rows": 3})})
LegalForm = modelform_factory(LegalDocument, fields=["title", "summary", "body", "requires_acceptance", "audience"], widgets={"body": forms.Textarea(attrs={"rows": 18})})


def _save_simple(request, form, label, target=None):
    form.save()
    audit(request, f"Edited {label}", target or form.instance, details=", ".join(form.changed_data))
    messages.success(request, "Saved.")


@owner_required
def content(request):
    site = SiteSettings.get()
    form = ContentForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        _save_simple(request, form, "home page content")
        return redirect(request.path)
    return render(request, "owner/content.html", {"form": form, "founders": Founder.objects.all(), "faqs": FAQ.objects.all(),
                                                  "docs": LegalDocument.objects.all(),
                                                  "featured": CoachProfile.objects.filter(is_featured=True).select_related("user").order_by("featured_order")})


@owner_required
def edit_object(request, kind, pk=None):
    model, form_cls, label = {"founder": (Founder, FounderForm, "founder"), "faq": (FAQ, FAQForm, "FAQ")}[kind]
    obj = get_object_or_404(model, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("action") == "delete" and obj:
        audit(request, f"Deleted {label}", obj)
        obj.delete()
        messages.success(request, "Deleted.")
        return redirect("owner:content")
    form = form_cls(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        _save_simple(request, form, label)
        return redirect("owner:content")
    return render(request, "owner/form_page.html", {"form": form, "title": f"{'Edit' if obj else 'Add'} {label}", "obj": obj, "back": reverse("owner:content"), "multipart": True})


@owner_required
def edit_legal(request, pk):
    doc = get_object_or_404(LegalDocument, pk=pk)
    form = LegalForm(request.POST or None, instance=doc)
    if request.method == "POST" and form.is_valid():
        d = form.save(commit=False)
        if request.POST.get("new_version"):
            d.version += 1
        d.save()
        audit(request, "Edited legal document", d, details=f"v{d.version}" + (" (new version: people must accept again)" if request.POST.get("new_version") else ""))
        messages.success(request, f"Saved as version {d.version}." + (" Everyone it applies to will be asked to accept it." if request.POST.get("new_version") and d.requires_acceptance else ""))
        return redirect("owner:content")
    return render(request, "owner/legal_edit.html", {"form": form, "doc": doc})


@owner_required
def site_settings(request):
    site = SiteSettings.get()
    form = SettingsForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        _save_simple(request, form, "site settings", target=site)
        pricing = {"single_player_share_pct", "package_rate_pct", "small_pack_sessions", "small_pack_discount_pct", "top_package_price_cents",
                   "top_package_discount_pct", "top_package_min_sessions", "top_package_max_sessions", "processing_fee_pct", "processing_fee_fixed_cents"}
        if pricing & set(form.changed_data):
            n = 0
            for c in CoachProfile.objects.all():
                c.sync_packs()
                n += 1
            messages.info(request, f"Training packs recalculated for {n} coaches. Packs families already bought keep their price.")
        return redirect(request.path)
    from bookings.pricing import pack_specs, single_split
    examples = []
    for rate in (4000, 6000, 8000):
        sp = single_split(rate, site)
        examples.append({"rate": rate, "single": sp, "packs": pack_specs(rate, site)})
    return render(request, "owner/form_page.html", {
        "form": form, "title": "Settings", "settings_page": True, "pricing_examples": examples,
        "intro": "Training prices (Dec 6 formula), booking defaults, NIL and screening. Mentorship plans and the mentorship fee are "
                 "under Mentorship > Revenue and commission."})


@owner_required
def audit_log(request):
    qs = AuditLog.objects.select_related("actor").order_by("-created_at")
    return listing(
        request, title="Audit log", qs=qs, csv_name="audit-log", search=["action", "target_label", "details", "actor__email"],
        date_field="created_at", intro="Every owner action: who, what and when.",
        columns=[Col("When (ET)", lambda a: timezone.localtime(a.created_at).strftime("%Y-%m-%d %H:%M:%S")), Col("Owner", lambda a: a.actor.email if a.actor else "system"),
                 Col("Action", "action"), Col("Record", lambda a: f"{a.target_type} {a.target_label}"), Col("Details", "details"), Col("IP", "ip_address")],
    )


@owner_required
def outbox(request):
    qs = Notification.objects.select_related("user").order_by("-created_at")
    return listing(
        request, title="Notifications sent", qs=qs, csv_name="notifications", search=["to", "subject", "body", "event"],
        filters=[{"name": "channel", "label": "Channel", "lookup": "channel", "choices": Notification.Channel.choices},
                 {"name": "status", "label": "Status", "lookup": "status", "choices": Notification.Status.choices}],
        date_field="created_at", intro="Every email and text the platform sent (F-17).",
        columns=[Col("When (ET)", lambda n: timezone.localtime(n.created_at).strftime("%Y-%m-%d %H:%M")), Col("Channel", "get_channel_display"),
                 Col("To", "to"), Col("Event", "event"), Col("Subject", "subject"), Col("Message", lambda n: n.body[:160]), Col("Status", "get_status_display")],
    )


class OwnerForm(forms.Form):
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()


@owner_required
def owners(request):
    """F-01: owner accounts are never self-serve; an existing owner creates them."""
    form = OwnerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if User.objects.filter(email=d["email"].lower()).exists():
            form.add_error("email", "An account with this email already exists.")
        else:
            new = get_user_model().objects.create_user(email=d["email"], password=None, first_name=d["first_name"], last_name=d["last_name"],
                                                       role=User.Role.OWNER, email_verified=True)
            # A random password the new owner never sees: they set their own from the emailed link.
            new.set_password(secrets.token_urlsafe(24))
            new.save()
            reset = OutboxPasswordResetForm({"email": new.email})
            if reset.is_valid():
                reset.save(request=request, use_https=request.is_secure(), email_template_name="emails/password_reset.txt",
                           subject_template_name="emails/password_reset_subject.txt", from_email=None)
            audit(request, "Created owner account", new)
            messages.success(request, f"Owner account created. {new.email} got a link to set a password, then sets up two-step verification at first login.")
            return redirect(request.path)
    return render(request, "owner/owners.html", {"form": form, "owners": User.objects.filter(role=User.Role.OWNER)})
