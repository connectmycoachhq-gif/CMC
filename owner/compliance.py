"""Owner area for Dec 6 compliance: each player's clearance record and screening (F-04, F-12-14, F-21, F-30)
and NIL flags (F-31). Every change is written to the audit log."""
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from compliance import services as cs
from compliance.forms import ClearanceForm, RosterForm
from compliance.models import AthleteRecord, NILFlag, Reference
from compliance.providers import is_simulated
from compliance.views import nil_context, nil_csv
from core.audit import audit
from core.decorators import owner_required
from core.models import SiteSettings
from core.notify import notify
from mentorship.views import _serve_private

from .listing import Col, listing


def _mode(a):
    return "Former (named)" if a.is_former else ("Named NIL" if a.is_named else "Anonymous")


@owner_required
def athletes(request):
    qs = AthleteRecord.objects.select_related("user").annotate(open_nil=Count("nil_flags", filter=Q(nil_flags__status="open"), distinct=True)).order_by("user__first_name", "user__last_name")
    state = request.GET.get("state")
    today = timezone.localdate()
    if state == "incomplete":
        qs = qs.filter(Q(screening_valid_until__isnull=True) | Q(screening_valid_until__lt=today))
    elif state == "review":
        qs = qs.filter(bg_status__in=["consider", "pre_adverse"])
    elif state == "pending":
        qs = qs.filter(Q(bg_status="pending") | Q(training_submitted_on__isnull=False, training_completed_on__isnull=True)
                       | Q(references__status="pending") | Q(roster_verified_on__isnull=True))
    cols = [
        Col("Player", lambda a: a.user.get_full_name(), link=lambda a: a.get_owner_url()),
        Col("Shown as", lambda a: a.user.get_full_name() if a.is_named else a.credential_line),
        Col("Profile", _mode),
        Col("School", "school"),
        Col("Cleared for", lambda a: ", ".join(x for x, ok in (("training", a.cleared_training), ("mentorship", a.cleared_mentorship)) if ok) or "nothing yet"),
        Col("Screening", lambda a: f"until {a.screening_valid_until:%b %-d, %Y}" if a.screening_complete else "incomplete"),
        Col("Background", lambda a: a.get_bg_status_display()),
        Col("Stripe", lambda a: "connected" if a.can_take_payments else "not connected"),
        Col("Open NIL", "open_nil"),
    ]
    filters = [{"name": "state", "label": "Show", "virtual": True,
                "choices": [("incomplete", "Screening incomplete"), ("pending", "Waiting on us"), ("review", "Background under review")]}]
    return listing(request, title="Player records", qs=qs, columns=cols, search=["user__first_name", "user__last_name", "school", "user__email"],
                   filters=filters, csv_name="player-records", row_link=lambda a: a.get_owner_url(),
                   intro="One record per D1 player who coaches or mentors: clearance, screening, Stripe and NIL. A profile is public only when "
                         "the player is cleared for that activity, every screening step is current and Stripe is connected.")


@owner_required
def athlete(request, pk):
    a = get_object_or_404(AthleteRecord.objects.select_related("user"), pk=pk)
    cform = ClearanceForm(instance=a, prefix="c")
    rform = RosterForm(instance=a, prefix="r")
    if request.method == "POST":
        act = request.POST.get("action")
        u = a.user
        try:
            if act == "clearance":
                cform = ClearanceForm(request.POST, request.FILES, instance=a, prefix="c")
                if cform.is_valid():
                    obj = cform.save(commit=False)
                    obj.clearance_updated_at, obj.clearance_updated_by = timezone.now(), request.user
                    obj.save()
                    audit(request, "Updated player clearance", a, details=", ".join(cform.changed_data), subject_user=u)
                    messages.success(request, f"Clearance saved. Profile: {a.profile_mode_label}.")
                    return redirect(request.path)
            elif act == "roster":
                rform = RosterForm(request.POST, instance=a, prefix="r")
                if rform.is_valid():
                    rform.save()
                    audit(request, "Recorded roster verification", a, subject_user=u)
                    messages.success(request, "Roster verification saved.")
                    return redirect(request.path)
            elif act == "id_result":
                ok = request.POST.get("result") == "verified"
                a.id_status = AthleteRecord.IdStatus.VERIFIED if ok else AthleteRecord.IdStatus.FAILED
                a.id_verified_on = timezone.localdate() if ok else a.id_verified_on
                a.save()
                audit(request, "Recorded ID check result", a, details=a.get_id_status_display(), subject_user=u)
                messages.success(request, "ID result saved.")
                return redirect(request.path)
            elif act == "bg_result":
                cs.record_background_result(a, request.POST.get("result"), request.POST.get("report_ref", "").strip(), by=request.user)
                audit(request, "Recorded background check result", a, details=a.get_bg_status_display(), subject_user=u)
                messages.success(request, f"Background check: {a.get_bg_status_display()}.")
                return redirect(request.path)
            elif act == "pre_adverse":
                cs.send_pre_adverse(a, request.POST.get("reason", ""), request.user)
                audit(request, "Sent pre-adverse action notice", a, details=a.bg_adverse_reason, subject_user=u)
                messages.success(request, f"Pre-adverse notice sent. A final decision can be sent from {a.final_adverse_earliest:%A, %B %-d}.")
                return redirect(request.path)
            elif act == "final_adverse":
                cs.send_final_adverse(a, request.user)
                audit(request, "Sent final adverse action notice", a, subject_user=u)
                messages.success(request, "Adverse action notice sent. The player is no longer cleared and their profiles are hidden.")
                return redirect(request.path)
            elif act == "bg_clear":
                cs.clear_after_review(a, request.POST.get("note", "").strip(), request.user)
                audit(request, "Cleared background check after review", a, subject_user=u)
                messages.success(request, "Background check cleared.")
                return redirect(request.path)
            elif act == "reference":
                ref = get_object_or_404(Reference, pk=request.POST.get("ref"), athlete=a)
                status = request.POST.get("status")
                if status not in Reference.Status.values:
                    raise cs.ScreeningError("Unknown status.")
                ref.status, ref.notes = status, request.POST.get("notes", ref.notes)
                ref.checked_on, ref.checked_by = timezone.localdate(), request.user
                ref.save()
                a.save()
                audit(request, "Checked a reference", a, details=f"{ref.name}: {ref.get_status_display()}", subject_user=u)
                messages.success(request, "Reference updated.")
                return redirect(request.path)
            elif act == "training_ok":
                if not a.training_submitted_on:
                    raise cs.ScreeningError("No certificate uploaded.")
                a.training_completed_on = a.training_submitted_on
                a.save()
                audit(request, "Verified abuse-prevention training", a, subject_user=u)
                notify(u, "screening", "Your training certificate is verified", "Thanks. That step of your screening is done.")
                messages.success(request, "Training verified.")
                return redirect(request.path)
            elif act == "notes":
                a.owner_notes = request.POST.get("owner_notes", "")
                a.save(update_fields=["owner_notes"])
                audit(request, "Updated player record notes", a)
                messages.success(request, "Notes saved.")
                return redirect(request.path)
        except cs.ScreeningError as e:
            messages.error(request, e.message)
            return redirect(request.path)
    audit(request, "Viewed player record", a)
    ctx = nil_context(a)
    ctx.update({
        "cform": cform, "rform": rform, "steps": a.screening_steps(), "references": a.references.all(),
        "simulated": is_simulated(), "site": SiteSettings.get(), "coach": a.coach_profile, "mentor": a.mentor_profile,
        "activity": a.user.activity.select_related("actor")[:30],
    })
    return render(request, "owner/athlete.html", ctx)


@owner_required
def athlete_file(request, pk, which):
    a = get_object_or_404(AthleteRecord, pk=pk)
    f = {"training": a.training_certificate, "school": a.school_confirmation_file}.get(which)
    audit(request, "Opened player record file", a, details=which)
    return _serve_private(f, f"{which}-{a.pk}{(f.name or '')[-4:] if f else ''}")


@owner_required
def athlete_nil_csv(request, pk):
    a = get_object_or_404(AthleteRecord, pk=pk)
    audit(request, "Exported NIL records", a, subject_user=a.user)
    return nil_csv(a)


@owner_required
def athlete_disclosure(request, pk):
    a = get_object_or_404(AthleteRecord, pk=pk)
    audit(request, "Opened NIL disclosure document", a, subject_user=a.user)
    return render(request, "compliance/disclosure.html", {**nil_context(a), "generated": timezone.now(), "back": a.get_owner_url()})


@owner_required
def nil_flags(request):
    if request.method == "POST":
        flag = get_object_or_404(NILFlag, pk=request.POST.get("flag"))
        act = request.POST.get("action")
        note = request.POST.get("note", "").strip()
        if act == "reported":
            ref = request.POST.get("report_ref", "").strip()[:80]
            if not ref:
                messages.error(request, "Enter the NIL Go confirmation number.")
                return redirect(request.get_full_path())
            flag.status, flag.report_ref, flag.reported_on = NILFlag.Status.REPORTED, ref, timezone.localdate()
        elif act == "dismiss":
            if not note:
                messages.error(request, "Say why the flag is dismissed.")
                return redirect(request.get_full_path())
            flag.status = NILFlag.Status.DISMISSED
        elif act == "reopen":
            flag.status, flag.reported_on = NILFlag.Status.OPEN, None
        else:
            return redirect(request.get_full_path())
        if note:
            flag.notes = (flag.notes + "\n" + note).strip()
        flag.resolved_by = request.user
        flag.save()
        audit(request, f"NIL flag: {flag.get_status_display()}", flag, details=note or flag.report_ref, subject_user=flag.athlete.user)
        messages.success(request, "Saved.")
        return redirect(request.get_full_path())
    status = request.GET.get("status", "open")
    qs = NILFlag.objects.select_related("athlete__user", "family__user").order_by("due_on")
    if status in NILFlag.Status.values:
        qs = qs.filter(status=status)
    return render(request, "owner/nil.html", {"flags": qs, "status": status, "statuses": NILFlag.Status.choices,
                                              "today": timezone.localdate()})


# ---------------------------------------------------------------- F-32 flagged messages

def remove_account(user, by, reason):
    """Off-platform violation (F-23, F-32): suspend the account, hide and cancel any coach or mentor profile
    (families are refunded through the normal suspension paths), and tell the person why."""
    from bookings import services as bs
    from mentorship import services as ms
    from mentorship.models import MentorProfile

    user.is_suspended, user.suspended_reason = True, reason
    user.save(update_fields=["is_suspended", "suspended_reason"])
    coach = getattr(user, "coach", None) if user.is_coach else None
    if coach and coach.status != coach.Status.SUSPENDED:
        bs.suspend_coach(coach, by, reason)
    mentor = user.mentor_profile
    if mentor and mentor.status != MentorProfile.Status.SUSPENDED:
        ms.set_mentor_status(mentor, by, MentorProfile.Status.SUSPENDED, reason)
    notify(user, "account", "Your ConnectMyCoach account has been removed",
           f"{reason}\n\nOur Terms require every payment to go through ConnectMyCoach. Contact us if you think this is a mistake.")


@owner_required
def flagged_messages(request):
    from messaging.models import Message

    R = Message.Review
    if request.method == "POST":
        msg = get_object_or_404(Message.objects.select_related("sender", "thread"), pk=request.POST.get("message"))
        act = request.POST.get("action")
        reason = request.POST.get("reason", "").strip()
        if act == "ok":
            msg.review = R.OK
        elif act == "warn":
            msg.review = R.WARNED
            notify(msg.sender, "account", "A reminder about payments on ConnectMyCoach",
                   "One of your messages looked like an arrangement to pay or be paid outside ConnectMyCoach. Every payment for "
                   "sessions, calls and reviews must go through the platform; that is what protects families and players. "
                   "A repeat can lead to your account being removed." + (f"\n\n{reason}" if reason else ""))
        elif act == "remove":
            if not reason:
                messages.error(request, "Give a reason. The person will see it.")
                return redirect(request.get_full_path())
            remove_account(msg.sender, request.user, reason)
            msg.review = R.REMOVED
            audit(request, "Removed account for off-platform activity", msg.sender, details=reason, subject_user=msg.sender)
        else:
            return redirect(request.get_full_path())
        msg.reviewed_by, msg.reviewed_at = request.user, timezone.now()
        msg.save(update_fields=["review", "reviewed_by", "reviewed_at"])
        # one decision covers the sender's other open flags in the same conversation
        Message.objects.filter(thread=msg.thread, sender=msg.sender, review=R.OPEN).update(
            review=msg.review, reviewed_by=request.user, reviewed_at=timezone.now())
        audit(request, f"Flagged message: {msg.get_review_display()}", msg.thread, details=reason, subject_user=msg.sender)
        messages.success(request, f"Saved: {msg.get_review_display()}.")
        return redirect(request.get_full_path())
    status = request.GET.get("status", "open")
    qs = Message.objects.exclude(review="").select_related("sender", "thread__family__user", "thread__coach__user", "thread__mentor__user",
                                                            "reviewed_by").order_by("-created_at")
    if status in R.values and status:
        qs = qs.filter(review=status)
    rows = []
    for m in qs[:200]:
        rows.append({"m": m, "booked": m.thread.has_confirmed_booking,
                     "prior": Message.objects.filter(sender=m.sender).exclude(review__in=["", "open"]).exclude(pk=m.pk).count()})
    return render(request, "owner/flagged_messages.html", {"rows": rows, "status": status,
                                                          "statuses": [c for c in R.choices if c[0]]})
