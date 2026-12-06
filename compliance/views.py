"""The player's own compliance pages: screening (F-12, F-14, F-21) and NIL records (F-31).

Only the signed-in coach or mentor ever sees their own record here; every write is a POST with CSRF.
"""
import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from bookings.payments import PaymentError, get_gateway
from core.models import LegalDocument, SiteSettings

from . import nil
from .forms import ReferenceForm, TrainingForm
from .models import AthleteRecord, Reference
from .providers import get_background, get_identity, is_simulated
from .services import ScreeningError, athlete_for, connect_stripe, record_fcra, sign_conduct, start_fcra, verify_identity

MAX_REFERENCES = 5


def _athlete(request):
    u = request.user
    if not (u.is_coach or u.mentor_profile):
        raise PermissionDenied
    return athlete_for(u)


def _profiles(a):
    out = []
    if a.coach_profile:
        out.append(("Training", a.coach_profile, a.can_list("training"), a.cleared_training))
    if a.mentor_profile:
        out.append(("Mentorship", a.mentor_profile, a.can_list("mentorship"), a.cleared_mentorship))
    return out


@login_required
def screening(request):
    a = _athlete(request)
    site = SiteSettings.get()
    if request.method == "POST":
        act = request.POST.get("action")
        try:
            if act == "age":
                if request.POST.get("confirms_18_plus") != "1":
                    raise ScreeningError("Please tick the box to confirm you are 18 or older.")
                a.confirms_18_plus = True
                a.save()
                messages.success(request, "Thanks. Next, verify your photo ID.")
            elif act == "identity":
                link = verify_identity(a, by=request.user)
                if link:
                    return redirect(link)
                if a.id_status == AthleteRecord.IdStatus.VERIFIED:
                    messages.success(request, "Your photo ID is verified.")
                else:
                    messages.error(request, "We couldn't verify your ID. Please try again or contact us.")
            elif act == "background":
                start_fcra(a)
                return redirect("compliance:background")
            elif act == "reference":
                if a.references.count() >= MAX_REFERENCES:
                    raise ScreeningError(f"You can add up to {MAX_REFERENCES} references.")
                rform = ReferenceForm(request.POST, prefix="ref")
                if not rform.is_valid():
                    raise ScreeningError("Please fill in the reference's name, relationship and email.")
                ref = rform.save(commit=False)
                ref.athlete = a
                ref.save()
                messages.success(request, f"Added {ref.name}. We'll contact them.")
            elif act == "remove_reference":
                ref = get_object_or_404(Reference, pk=request.POST.get("ref"), athlete=a, status=Reference.Status.PENDING)
                ref.delete()
                messages.success(request, "Reference removed.")
            elif act == "training":
                tform = TrainingForm(request.POST, request.FILES, prefix="tr")
                if not tform.is_valid():
                    raise ScreeningError(" ".join(e for errs in tform.errors.values() for e in errs))
                a.training_certificate = tform.cleaned_data["certificate"]
                a.training_submitted_on = tform.cleaned_data["completed_on"]
                a.save()
                messages.success(request, "Certificate uploaded. We'll check it shortly.")
            elif act == "conduct":
                sign_conduct(a, request.POST.get("signed_name", ""))
                messages.success(request, "Code of conduct signed.")
            elif act == "stripe":
                link = connect_stripe(a, by=request.user)
                if link:
                    return redirect(link)
                messages.success(request, "Stripe connected. Families now pay your own Stripe account directly.")
            else:
                raise ScreeningError("Unknown action.")
        except ScreeningError as e:
            messages.error(request, e.message)
        return redirect("compliance:screening")
    conduct = LegalDocument.objects.filter(slug="code-of-conduct").first()
    return render(request, "compliance/screening.html", {
        "a": a, "steps": a.screening_steps(), "site": site, "profiles": _profiles(a),
        "references": a.references.all(), "ref_form": ReferenceForm(prefix="ref"), "training_form": TrainingForm(prefix="tr"),
        "max_refs": MAX_REFERENCES, "conduct": conduct,
        "conduct_current": bool(a.conduct_signed_at and (conduct is None or a.conduct_version >= conduct.version)),
        "identity": get_identity() if a.confirms_18_plus else None, "simulated": is_simulated(),
    })


@login_required
def background(request):
    """The FCRA flow, one document per screen: standalone disclosure -> authorization -> Summary of Rights -> order."""
    a = _athlete(request)
    site = SiteSettings.get()
    fee = site.screening_fee_cents if site.screening_fee_payer == SiteSettings.ScreeningPayer.PLAYER else 0
    if a.bg_status in (AthleteRecord.BgStatus.PENDING, AthleteRecord.BgStatus.CONSIDER, AthleteRecord.BgStatus.PRE_ADVERSE,
                       AthleteRecord.BgStatus.ADVERSE):
        return redirect("compliance:screening")
    if request.method == "POST":
        step = request.POST.get("step")
        try:
            if step in ("disclosure", "consent", "rights"):
                if step == "consent" and request.POST.get("authorize") != "1":
                    raise ScreeningError("Please tick the box to authorize the background check.")
                record_fcra(a, step, request.POST.get("signed_name", ""))
            elif step == "order":
                from .services import order_background_check
                card = None
                if fee:
                    try:
                        card = get_gateway().tokenize(request.POST.get("card_number"), request.POST.get("card_exp"), request.POST.get("card_cvc"))
                    except PaymentError as e:
                        raise ScreeningError(str(e))
                order_background_check(a, card=card, by=request.user)
                messages.success(request, "Background check ordered. We'll email you when it's back, usually within a few days.")
                return redirect("compliance:screening")
        except ScreeningError as e:
            messages.error(request, e.message)
        return redirect("compliance:background")
    if not a.bg_disclosure_seen_at:
        step, doc = "disclosure", LegalDocument.objects.filter(slug="fcra-disclosure").first()
    elif not a.bg_consent_at:
        step, doc = "consent", None
    elif not a.bg_rights_ack_at:
        step, doc = "rights", LegalDocument.objects.filter(slug="fcra-summary-of-rights").first()
    else:
        step, doc = "order", None
    return render(request, "compliance/background.html", {
        "a": a, "step": step, "doc": doc, "fee": fee, "provider": get_background(a.bg_provider) if step == "order" else None,
        "test_mode": get_gateway().name == "simulated",
        "step_no": {"disclosure": 1, "consent": 2, "rights": 3, "order": 4}[step],
    })


# ---------------------------------------------------------------- NIL (F-31)

def nil_context(a):
    rows = list(nil.ledger_rows(a))
    totals = nil.totals_for(a)
    site = SiteSettings.get()
    return {
        "a": a, "totals": totals, "rows": rows, "flags": a.nil_flags.select_related("family__user").order_by("-triggered_at"),
        "threshold": site.nil_threshold_cents, "report_days": site.nil_report_business_days,
        "gross": sum(t[1] for t in totals), "today": timezone.localdate(),
        "fees": sum(r.fee_cents for r in rows if r.kind == "charge") - sum(r.fee_cents for r in rows if r.kind == "refund"),
        "net": sum(r.player_cents for r in rows),
    }


def nil_csv(a):
    resp = HttpResponse(content_type="text/csv")
    name = (a.user.get_full_name() or "player").replace(" ", "-").lower()
    resp["Content-Disposition"] = f'attachment; filename="nil-{name}-{timezone.localdate():%Y%m%d}.csv"'
    w = csv.writer(resp)
    w.writerow(["Date", "Type", "Service", "Family", "Family paid", "Platform fee", "To player (before Stripe processing)", "Reference", "Note"])
    for t in nil.ledger_rows(a):
        service = (t.booking_id and f"Training session #{t.booking_id}") or (t.mentorship_booking and t.mentorship_booking.reference) or (
            t.mentor_plan_id and f"Plan {t.mentor_plan.reference}") or (t.package_id and "Training pack") or ""
        fam = t.family.user.get_full_name() if t.family_id else ""
        sign = -1 if t.kind == "refund" else 1
        w.writerow([timezone.localtime(t.created_at).strftime("%Y-%m-%d"), t.get_kind_display(), service, fam,
                    f"{sign * t.amount_cents / 100:.2f}", f"{sign * t.fee_cents / 100:.2f}", f"{t.player_cents / 100:.2f}",
                    t.processor_ref, t.note])
    return resp


@login_required
def nil_page(request):
    a = _athlete(request)
    return render(request, "compliance/nil.html", nil_context(a))


@login_required
def nil_export(request):
    return nil_csv(_athlete(request))


@login_required
def nil_disclosure(request):
    a = _athlete(request)
    return render(request, "compliance/disclosure.html", {**nil_context(a), "generated": timezone.now()})


@login_required
@require_POST
def nil_mark_reported(request, pk):
    """The player records that they filed the NIL Go report (the owner sees it and can confirm)."""
    a = _athlete(request)
    flag = get_object_or_404(a.nil_flags, pk=pk, status="open")
    ref = request.POST.get("report_ref", "").strip()[:80]
    if not ref:
        messages.error(request, "Please enter the NIL Go confirmation number.")
        return redirect("compliance:nil")
    flag.status, flag.report_ref, flag.reported_on, flag.resolved_by = "reported", ref, timezone.localdate(), request.user
    flag.save()
    messages.success(request, "Thanks. Marked as reported to NIL Go.")
    return redirect("compliance:nil")
