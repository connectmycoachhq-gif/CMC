"""Owner area for the mentorship marketplace and the Our Story page.

Mentors, mentorship bookings and money, the commission setting, categories, and the Our Story /
Mentorship page copy and founder cards. Every change is written to the audit log.
"""
from datetime import datetime, timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.forms import inlineformset_factory, modelform_factory
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from bookings.models import PaymentTransaction
from core.audit import audit
from core.decorators import owner_required
from core.models import Founder, SiteSettings, StoryItem, StorySection
from core.templatetags.cmc import money
from mentorship import services
from mentorship.forms import CategoryForm, CommissionForm, OwnerMentorForm
from mentorship.models import MentorCredential, MentorPlan, MentorProfile, MentorReview, MentorshipBooking, MentorshipCategory
from mentorship.pricing import direct_split
from mentorship.services import MentorshipError
from mentorship.views import _serve_private

from .listing import Col, listing

B = MentorshipBooking
S = MentorshipBooking.Status
PS = MentorshipBooking.PaymentStatus
TX = PaymentTransaction.Kind


def _cents(value):
    try:
        return int(round(float(value) * 100))
    except (TypeError, ValueError):
        return -1


def _local(dt, fmt="%Y-%m-%d %H:%M"):
    return timezone.localtime(dt).strftime(fmt) if dt else ""


# ---------------------------------------------------------------- analytics + commission

def _month_starts(n):
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        start = datetime(y, m, 1, tzinfo=tz)
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        out.append((start, datetime(ny, nm, 1, tzinfo=tz)))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def money_between(start=None, end=None):
    """Mentorship money from the ledger, so it always matches what moved on the mentors' Stripe accounts."""
    tx = PaymentTransaction.objects.filter(Q(mentorship_booking__isnull=False) | Q(mentor_plan__isnull=False))
    if start:
        tx = tx.filter(created_at__gte=start)
    if end:
        tx = tx.filter(created_at__lt=end)
    charges = tx.filter(kind=TX.CHARGE).aggregate(gross=Sum("amount_cents"), commission=Sum("fee_cents"), fees=Sum("processing_fee_cents"),
                                                  mentor=Sum("player_cents"), n=Count("id"))
    refunds = tx.filter(kind=TX.REFUND).aggregate(total=Sum("amount_cents"), commission=Sum("fee_cents"), mentor=Sum("player_cents"))
    intro = tx.filter(kind=TX.PLATFORM_PAYMENT).aggregate(s=Sum("amount_cents"))["s"] or 0
    gross, refunded = charges["gross"] or 0, refunds["total"] or 0
    commission = (charges["commission"] or 0) - (refunds["commission"] or 0)
    return {
        "gross": gross, "refunds": refunded, "net_sales": gross - refunded, "commission": commission,
        "mentor_earnings": (charges["mentor"] or 0) + (refunds["mentor"] or 0), "fees": charges["fees"] or 0,
        "intro_paid": intro, "platform_net": commission - intro,
        "count": charges["n"] or 0, "avg": int((gross / charges["n"]) if charges["n"] else 0),
    }


@owner_required
def overview(request):
    site = SiteSettings.get()
    form = CommissionForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        old = SiteSettings.get().mentor_commission_pct
        form.save()
        services.sync_all_catalogs()
        audit(request, "Changed mentorship settings", site, details=f"commission {old}% -> {form.instance.mentor_commission_pct}%; " + ", ".join(form.changed_data))
        messages.success(request, f"Saved. New purchases use a {form.instance.mentor_commission_pct.normalize()}% platform fee and the plan settings above; "
                                  "plans and bookings already paid keep theirs.")
        return redirect(request.path)
    months = []
    for start, end in _month_starts(12):
        row = money_between(start, end)
        row["label"] = f"{start:%B %Y}"
        row["sessions"] = B.objects.filter(confirmed_at__gte=start, confirmed_at__lt=end).count()
        months.append(row)
    table = list(months)  # skip the empty months before the first sale
    while len(table) > 2 and not any(table[-1][k] for k in ("sessions", "gross", "refunds", "intro_paid")):
        table.pop()
    total = money_between()
    paid = B.objects.filter(payment_status__in=[PS.PAID, PS.PARTIALLY_REFUNDED, PS.REFUNDED])
    popular_cats = (paid.values("category__name").annotate(n=Count("id"), revenue=Sum("price_cents")).order_by("-n")[:8])
    popular_pkgs = (paid.values("title", "format").annotate(n=Count("id"), revenue=Sum("price_cents"), avg=Sum("price_cents") / Count("id")).order_by("-n")[:8])
    states = {
        "completed": paid.filter(status=S.COMPLETED).exclude(dispute_status="open").count(),
        "pending": B.objects.filter(status__in=B.ACTIVE).exclude(dispute_status="open").count(),
        "refunded": B.objects.filter(payment_status__in=[PS.REFUNDED, PS.PARTIALLY_REFUNDED]).count(),
        "disputed": B.objects.filter(dispute_status="open").count(),
    }
    calls_owed = sum(p.calls_left for p in MentorPlan.objects.filter(status=MentorPlan.Status.ACTIVE))
    example = []
    for n, price in ((site.mentor_plan_small_calls, site.mentor_plan_small_price_cents), (site.mentor_plan_large_calls, site.mentor_plan_large_price_cents)):
        d = direct_split(price, site)
        example.append({"calls": n, "price": price, "fee": d["platform_fee_cents"], "processing": d["processing_fee_cents"],
                        "mentor": d["mentor_net_cents"], "per_call": d["mentor_net_cents"] // n if n else 0})
    return render(request, "owner/mentorship/overview.html", {
        "form": form, "months": table, "total": total, "this_month": months[0], "last_month": months[1],
        "popular_cats": popular_cats, "popular_pkgs": popular_pkgs, "states": states, "calls_owed": calls_owed,
        "plans_sold": MentorPlan.objects.count(),
        "applications": MentorProfile.objects.filter(status=MentorProfile.Status.PENDING).count(),
        "mentors_live": MentorProfile.objects.filter(status=MentorProfile.Status.APPROVED).count(),
        "sessions_booked": B.objects.filter(confirmed_at__isnull=False).count(), "example": example, "site": site,
    })


# ---------------------------------------------------------------- mentors

@owner_required
def mentors(request):
    qs = MentorProfile.objects.select_related("user").order_by("-submitted_at")
    tone = {"approved": "ok", "pending": "warn", "rejected": "bad", "suspended": "bad"}
    from django.utils.html import format_html
    return listing(
        request, title="Mentors", qs=qs, csv_name="mentors",
        search=["user__first_name", "user__last_name", "user__email", "college", "team"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": MentorProfile.Status.choices},
                 {"name": "division", "label": "Division", "lookup": "division", "choices": MentorProfile._meta.get_field("division").choices},
                 {"name": "verified", "label": "Credentials verified", "lookup": "credentials_verified", "bool": True, "choices": [("yes", "Yes"), ("no", "No")]}],
        date_field="submitted_at", row_link=lambda m: reverse("owner:mentor", args=[m.pk]),
        intro="Mentor applications and profiles. Only approved mentors appear in the marketplace.",
        columns=[Col("Name", lambda m: m.display_name), Col("Status", lambda m: format_html('<span class="badge badge-{}">{}</span>', tone.get(m.status, "muted"), m.get_status_display())),
                 Col("College", "college"), Col("Division", lambda m: m.get_division_display()), Col("Position", lambda m: m.get_position_display()),
                 Col("Verified", lambda m: "Yes" if m.credentials_verified else "No"), Col("Rating", lambda m: f"{m.rating_avg:.1f} ({m.rating_count})" if m.rating_avg else "New"),
                 Col("Sessions", "sessions_completed"), Col("Applied (ET)", lambda m: _local(m.submitted_at, "%Y-%m-%d"))],
    )


@owner_required
def mentor(request, pk):
    m = get_object_or_404(MentorProfile.objects.select_related("user"), pk=pk)
    form = OwnerMentorForm(instance=m, prefix="m")
    if request.method == "POST":
        act = request.POST.get("action")
        reason = request.POST.get("reason", "").strip()
        if act == "save":
            form = OwnerMentorForm(request.POST, request.FILES, instance=m, prefix="m")
            if form.is_valid():
                if "credentials_verified" in form.changed_data and form.cleaned_data["credentials_verified"]:
                    form.instance.credentials_verified_at = timezone.now()
                form.save()
                services.refresh_stats(m)
                audit(request, "Edited mentor", m, details=", ".join(form.changed_data), subject_user=m.user)
                messages.success(request, "Saved.")
                return redirect(request.path)
        elif act in ("approve", "reject", "suspend", "reinstate"):
            if act in ("reject", "suspend") and not reason:
                messages.error(request, "Please give a reason. The mentor will see it.")
                return redirect(request.path)
            status = {"approve": "approved", "reject": "rejected", "suspend": "suspended", "reinstate": "approved"}[act]
            try:
                cancelled = services.set_mentor_status(m, request.user, status, reason)
            except MentorshipError as e:
                messages.error(request, e.message)
            else:
                audit(request, f"Mentor {act}", m, details=reason, subject_user=m.user)
                messages.success(request, f"Done: {m.display_name} is now {m.get_status_display().lower()}."
                                 + (f" {cancelled} upcoming booking(s) were cancelled with full refunds." if cancelled else ""))
            return redirect(request.path)
        elif act == "verify-credential":
            c = get_object_or_404(MentorCredential, pk=request.POST.get("credential"), mentor=m)
            c.verified, c.verified_by, c.verified_at = True, request.user, timezone.now()
            c.save()
            audit(request, "Verified mentor credential", m, details=c.title, subject_user=m.user)
            messages.success(request, "Credential marked as verified.")
            return redirect(request.path)
        elif act in ("hide-review", "show-review"):
            r = get_object_or_404(MentorReview, pk=request.POST.get("review"), mentor=m)
            r.is_hidden, r.hidden_reason = act == "hide-review", reason if act == "hide-review" else ""
            r.save(update_fields=["is_hidden", "hidden_reason"])
            services.refresh_stats(m)
            audit(request, "Hid mentor review" if r.is_hidden else "Restored mentor review", r.booking, details=reason)
            return redirect(request.path + "#reviews")
        elif act == "delete":
            if m.bookings.exists():
                messages.error(request, "This mentor has bookings, so the profile can't be deleted. Suspend it instead: it disappears from the marketplace and the money history is kept.")
            else:
                audit(request, "Deleted mentor profile", m, subject_user=m.user)
                m.delete()
                messages.success(request, "Mentor profile deleted.")
                return redirect("owner:mentors")
            return redirect(request.path)
    from mentorship.mentor_views import _money
    return render(request, "owner/mentorship/mentor.html", {
        "m": m, "form": form, "problems": services.application_problems(m), "credentials": m.credentials.all(),
        "packages": m.packages.select_related("category"), "bookings": m.bookings.select_related("player", "family__user")[:30],
        "reviews": m.reviews.select_related("family__user"), "money": _money(m), "categories": m.categories.all(),
        "site": SiteSettings.get(),
    })


@owner_required
def credential_file(request, pk):
    c = get_object_or_404(MentorCredential, pk=pk)
    audit(request, "Opened mentor credential", c.mentor, details=c.title)
    return _serve_private(c.file, f"credential-{c.pk}{('.' + c.file.name.rsplit('.', 1)[-1]) if '.' in c.file.name else ''}")


# ---------------------------------------------------------------- bookings and money

def _state_filter(qs, v):
    if v == "disputed":
        return qs.filter(dispute_status="open")
    if v == "refunded":
        return qs.filter(payment_status__in=[PS.REFUNDED, PS.PARTIALLY_REFUNDED])
    if v == "completed":
        return qs.filter(status=S.COMPLETED).exclude(dispute_status="open")
    if v == "pending":
        return qs.filter(status__in=B.ACTIVE + ["pending_payment"]).exclude(dispute_status="open")
    return qs


@owner_required
def bookings(request):
    qs = B.objects.select_related("mentor__user", "family__user", "player").order_by("-created_at")
    qs = _state_filter(qs, request.GET.get("state", ""))
    return listing(
        request, title="Mentorship bookings", qs=qs, csv_name="mentorship-bookings",
        search=["reference", "title", "mentor__user__last_name", "family__user__last_name", "family__user__email", "player__first_name"],
        filters=[{"name": "state", "label": "Transactions", "lookup": "pk__isnull", "choices": [("completed", "Completed"), ("pending", "Pending"), ("refunded", "Refunded"), ("disputed", "Disputed")], "virtual": True},
                 {"name": "status", "label": "Status", "lookup": "status", "choices": S.choices},
                 {"name": "payout", "label": "Payout", "lookup": "payout_status", "choices": B.PayoutStatus.choices},
                 {"name": "format", "label": "Format", "lookup": "format", "choices": [("live", "Live"), ("async", "Review")]}],
        date_field="created_at", row_link=lambda b: reverse("owner:mentorship_booking", args=[b.reference]),
        columns=[Col("Ref", "reference"), Col("Created (ET)", lambda b: _local(b.created_at)), Col("Package", "title"),
                 Col("Mentor", lambda b: b.mentor.display_name), Col("Family", lambda b: b.family.user.get_full_name()),
                 Col("Session (ET)", lambda b: _local(b.start) if b.start else "Review"), Col("Status", lambda b: b.get_status_display()),
                 Col("Payment", lambda b: b.get_payment_status_display()), Col("Price", lambda b: money(b.price_cents)),
                 Col("Commission", lambda b: money(b.commission_cents - b.commission_refunded_cents)), Col("Mentor earns", lambda b: money(b.mentor_net_cents)),
                 Col("Refunded", lambda b: money(b.refunded_cents) if b.refunded_cents else ""), Col("Payout", lambda b: b.get_payout_status_display()),
                 Col("Dispute", lambda b: b.get_dispute_status_display() if b.dispute_status else "")],
    )


@owner_required
def booking(request, reference):
    b = get_object_or_404(B.objects.select_related("mentor__user", "family__user", "player", "package"), reference=reference)
    if request.method == "POST":
        act = request.POST.get("action")
        note = request.POST.get("note", "").strip()
        try:
            if act == "refund":
                amount = _cents(request.POST.get("amount"))
                if amount <= 0:
                    raise MentorshipError("Enter a refund amount.")
                services.owner_refund(b, request.user, amount, note)
                audit(request, "Refunded mentorship booking", b, details=f"{money(amount)} {note}", subject_user=b.family.user)
                messages.success(request, f"Refunded {money(amount)} from the mentor's Stripe balance; the platform's share of its fee was returned.")
            elif act == "cancel":
                amount = _cents(request.POST.get("amount"))
                raw = (request.POST.get("amount") or "").strip()
                _, refunded = services.cancel_booking(b, request.user, reason=note or "Cancelled by ConnectMyCoach",
                                                      refund_cents=None if not raw or amount < 0 else amount,
                                                      return_call=bool(request.POST.get("return_call")) if b.plan_id else None)
                audit(request, "Cancelled mentorship booking", b, details=f"refund {money(refunded)} {note}", subject_user=b.family.user)
                messages.success(request, f"Cancelled. Refunded {money(refunded)}.")
            elif act == "resolve":
                amount = max(_cents(request.POST.get("amount") or 0), 0)
                if not note:
                    raise MentorshipError("Write a short resolution note. Both sides will see it.")
                services.resolve_dispute(b, request.user, amount, note, return_call=bool(request.POST.get("return_call")))
                audit(request, "Resolved mentorship dispute", b, details=f"refund {money(amount)} {note}", subject_user=b.family.user)
                messages.success(request, "Resolved. Both sides have been told.")
            else:
                raise Http404
        except MentorshipError as e:
            messages.error(request, e.message)
        return redirect(request.path)
    audit(request, "Viewed mentorship booking", b)
    return render(request, "owner/mentorship/booking.html", {
        "b": b, "events": b.events.select_related("actor"), "txns": b.transactions.order_by("created_at"),
        "submissions": b.submissions.all(), "feedback": getattr(b, "feedback", None) if hasattr(b, "feedback") else None,
        "refundable": b.price_cents - b.refunded_cents if b.is_paid else 0,
    })


@owner_required
def transactions(request):
    qs = (PaymentTransaction.objects.filter(Q(mentorship_booking__isnull=False) | Q(mentor_plan__isnull=False))
          .select_related("mentorship_booking", "mentor_plan", "mentor__user", "family__user").order_by("-created_at"))
    return listing(
        request, title="Mentorship transactions", qs=qs, csv_name="mentorship-transactions",
        search=["mentorship_booking__reference", "mentor_plan__reference", "processor_ref", "note", "mentor__user__last_name", "family__user__last_name"],
        filters=[{"name": "kind", "label": "Type", "lookup": "kind", "choices": [(k, l) for k, l in TX.choices if k in ("charge", "authorization", "void", "refund", "processing_credit", "platform_payment", "transfer", "transfer_reversal")]}],
        date_field="created_at", row_link=lambda t: reverse("owner:mentorship_booking", args=[t.mentorship_booking.reference]) if t.mentorship_booking else reverse("owner:mentor_plan", args=[t.mentor_plan.reference]),
        intro="Every mentorship money movement on the mentors' Stripe accounts. Platform fee, Stripe processing and the mentor's share are separate columns.",
        columns=[Col("When (ET)", lambda t: _local(t.created_at, "%Y-%m-%d %H:%M:%S")), Col("Booking or plan", lambda t: t.mentorship_booking.reference if t.mentorship_booking else t.mentor_plan.reference),
                 Col("Type", lambda t: t.get_kind_display()), Col("Amount", lambda t: money(t.amount_cents)),
                 Col("Platform fee", lambda t: money(t.fee_cents) if t.fee_cents else ""), Col("Processing", lambda t: money(t.processing_fee_cents) if t.processing_fee_cents else ""),
                 Col("To mentor", lambda t: money(t.player_cents) if t.player_cents else ""),
                 Col("Mentor", lambda t: t.mentor.display_name if t.mentor else ""), Col("Family", lambda t: t.family.user.get_full_name() if t.family else ""),
                 Col("Processor ref", "processor_ref"), Col("Note", "note")],
    )


# ---------------------------------------------------------------- plans (F-29)

@owner_required
def plans(request):
    qs = MentorPlan.objects.select_related("mentor__user", "family__user", "player").order_by("-created_at")
    return listing(
        request, title="Mentorship plans", qs=qs, csv_name="mentorship-plans",
        search=["reference", "mentor__user__last_name", "family__user__last_name", "player__first_name"],
        filters=[{"name": "status", "label": "Status", "lookup": "status", "choices": MentorPlan.Status.choices}],
        date_field="created_at", row_link=lambda p: reverse("owner:mentor_plan", args=[p.reference]),
        intro="Plans of calls bought up front with one direct charge on the mentor's Stripe account. Unused calls can be refunded.",
        columns=[Col("Plan", "reference"), Col("Bought (ET)", lambda p: _local(p.created_at, "%Y-%m-%d")), Col("Title", "title"),
                 Col("Mentor", lambda p: p.mentor.display_name), Col("Family", lambda p: p.family.user.get_full_name()),
                 Col("Player", lambda p: p.player.first_name), Col("Price", lambda p: money(p.price_cents)),
                 Col("Calls left", lambda p: f"{p.calls_left} of {p.calls_total}"), Col("Refunded", lambda p: money(p.refunded_cents) if p.refunded_cents else ""),
                 Col("Status", lambda p: p.get_status_display()), Col("Use by", lambda p: _local(p.expires_at, "%Y-%m-%d"))],
    )


@owner_required
def plan(request, reference):
    p = get_object_or_404(MentorPlan.objects.select_related("mentor__user", "family__user", "player", "package"), reference=reference)
    if request.method == "POST" and request.POST.get("action") == "refund":
        note = request.POST.get("note", "").strip()
        try:
            amount = services.refund_plan(p, request.user, note)
        except MentorshipError as e:
            messages.error(request, e.message)
        else:
            audit(request, "Refunded unused plan calls", p, details=f"{money(amount)} {note}", subject_user=p.family.user)
            messages.success(request, f"Refunded {money(amount)} for the unused calls.")
        return redirect(request.path)
    audit(request, "Viewed mentorship plan", p)
    return render(request, "owner/mentorship/plan.html", {
        "p": p, "bookings": p.bookings.select_related("player").order_by("start"),
        "txns": p.transactions.order_by("created_at"), "refund_amount": services.plan_refund_amount(p),
        "upcoming": p.bookings.filter(status__in=B.ACTIVE).exists(),
    })


# ---------------------------------------------------------------- categories

@owner_required
def categories(request):
    cats = MentorshipCategory.objects.annotate(n_mentors=Count("mentors", distinct=True), n_bookings=Count("bookings", distinct=True))
    return render(request, "owner/mentorship/categories.html", {"categories": cats})


@owner_required
def category(request, pk=None):
    obj = get_object_or_404(MentorshipCategory, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request, "Edited mentorship category", form.instance, details=", ".join(form.changed_data))
        messages.success(request, "Saved.")
        return redirect("owner:mentorship_categories")
    return render(request, "owner/form_page.html", {"form": form, "title": f"{'Edit' if obj else 'Add'} mentorship category",
                                                    "back": reverse("owner:mentorship_categories")})


# ---------------------------------------------------------------- Our Story and Mentorship page copy (CMS)

SectionForm = modelform_factory(StorySection, fields=["nav_label", "eyebrow", "headline", "subheadline", "body", "note", "image", "is_published", "order"],
                                widgets={"body": forms.Textarea(attrs={"rows": 10}), "note": forms.Textarea(attrs={"rows": 2}),
                                         "subheadline": forms.Textarea(attrs={"rows": 2})})
ItemFormSet = inlineformset_factory(StorySection, StoryItem, fields=["title", "text", "icon", "link_url", "is_published", "order"], extra=2,
                                    can_delete=True, widgets={"text": forms.Textarea(attrs={"rows": 2})})
FounderForm = modelform_factory(Founder, fields=[
    "name", "role_title", "photo", "bio", "soccer_background", "playing_experience", "education", "why_founded",
    "linkedin_url", "instagram_url", "x_url", "website_url", "is_published", "is_placeholder", "order"],
    widgets={"bio": forms.Textarea(attrs={"rows": 4}), "playing_experience": forms.Textarea(attrs={"rows": 3}), "why_founded": forms.Textarea(attrs={"rows": 3})})


@owner_required
def story(request):
    if request.method == "POST":
        act, pk = request.POST.get("action"), request.POST.get("pk")
        if act in ("founder-up", "founder-down"):
            founders = list(Founder.objects.all())
            i = next((n for n, f in enumerate(founders) if str(f.pk) == pk), None)
            j = (i - 1) if act == "founder-up" else (i + 1) if i is not None else None
            if i is not None and 0 <= j < len(founders):
                founders[i], founders[j] = founders[j], founders[i]
                for n, f in enumerate(founders, start=1):
                    Founder.objects.filter(pk=f.pk).update(order=n)
                audit(request, "Reordered founders")
        elif act == "founder-publish":
            f = get_object_or_404(Founder, pk=pk)
            f.is_published = not f.is_published
            f.save(update_fields=["is_published"])
            audit(request, "Published founder" if f.is_published else "Unpublished founder", f)
        elif act == "section-publish":
            s = get_object_or_404(StorySection, pk=pk)
            s.is_published = not s.is_published
            s.save(update_fields=["is_published", "updated_at"])
            audit(request, "Showed section" if s.is_published else "Hid section", s)
        return redirect(request.path)
    return render(request, "owner/mentorship/story.html", {
        "page_groups": [
            ("Our Story page", StorySection.objects.filter(page="story").prefetch_related("items")),
            ("Mentorship page", StorySection.objects.filter(page="mentorship").prefetch_related("items")),
        ],
        "founders": Founder.objects.all(),
    })


@owner_required
def story_section(request, pk):
    s = get_object_or_404(StorySection, pk=pk)
    form = SectionForm(request.POST or None, request.FILES or None, instance=s)
    items = ItemFormSet(request.POST or None, instance=s, prefix="items")
    if request.method == "POST" and form.is_valid() and items.is_valid():
        form.save()
        items.save()
        audit(request, "Edited page section", s, details=", ".join(form.changed_data))
        messages.success(request, "Saved. The change is live.")
        return redirect("owner:story")
    return render(request, "owner/mentorship/section.html", {"s": s, "form": form, "items": items,
                                                             "public_url": reverse("core:our_story") if s.page == "story" else reverse("mentorship:landing")})


@owner_required
def founder(request, pk=None):
    f = get_object_or_404(Founder, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("action") == "delete" and f:
        audit(request, "Deleted founder", f)
        f.delete()
        messages.success(request, "Founder removed.")
        return redirect("owner:story")
    form = FounderForm(request.POST or None, request.FILES or None, instance=f,
                       initial=None if f else {"order": (Founder.objects.count() + 1), "is_published": False})
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request, "Edited founder" if f else "Added founder", form.instance, details=", ".join(form.changed_data))
        messages.success(request, "Saved.")
        return redirect("owner:story")
    return render(request, "owner/form_page.html", {"form": form, "title": f"{'Edit' if f else 'Add'} founder", "obj": f,
                                                    "back": reverse("owner:story"), "multipart": True,
                                                    "intro": "Shown on the Our Story page. Only real details: leave a field empty rather than guessing."})
