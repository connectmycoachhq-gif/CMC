"""Demo helpers: give a fictional coach or mentor a complete, current screening record (used by seed_demo)."""
from datetime import datetime, time, timedelta

from django.utils import timezone

from core.models import LegalDocument

from .models import AthleteRecord, Reference
from .services import athlete_for

REFS = [("Coach Pat Rivera", "coach", "Club soccer"), ("Dr. Morgan Lee", "teacher", "University")]


def screen(user, owner, days_ago=100, *, playing_status=None, conference="", training=False, mentorship=False,
           named=False, school_cleared=False, stripe=True, n=0):
    """Mark every F-12 step done `days_ago` days ago, connect Stripe, and set the clearance the owner recorded."""
    a = athlete_for(user)
    today = timezone.localdate()
    on = today - timedelta(days=days_ago)
    at = timezone.make_aware(datetime.combine(on, time(12)))
    doc = LegalDocument.objects.filter(slug="code-of-conduct").first()
    name = user.get_full_name()
    a.confirms_18_plus = True
    a.id_status, a.id_verified_on, a.id_session_ref = AthleteRecord.IdStatus.VERIFIED, on, f"vs_demo_{user.pk}"
    a.bg_disclosure_seen_at = a.bg_consent_at = a.bg_rights_ack_at = at
    a.bg_consent_name = name
    a.bg_status, a.bg_completed_on = AthleteRecord.BgStatus.CLEAR, on
    a.bg_candidate_ref, a.bg_report_ref = f"cand_demo_{user.pk}", f"rpt_demo_{user.pk}"
    a.roster_verified_on, a.roster_notes = on, "Roster page and club history checked."
    a.training_submitted_on = a.training_completed_on = on
    a.conduct_signed_at, a.conduct_version, a.conduct_signed_name = at, doc.version if doc else 1, name
    if playing_status:
        a.playing_status = playing_status
    a.conference = conference
    a.cleared_training, a.cleared_mentorship = training, mentorship
    if school_cleared:
        a.school_clearance, a.school_confirmation_on = AthleteRecord.SchoolClearance.CLEARED, on
        a.school_contact = "Athletics compliance office"
    a.named_profile = named
    a.clearance_updated_at, a.clearance_updated_by = at, owner
    if stripe and not a.stripe_account_id:
        a.stripe_account_id, a.charges_enabled = f"acct_sim_{3000 + user.pk}", True
    a.save()
    for i, (rname, rel, org) in enumerate(REFS):
        Reference.objects.get_or_create(athlete=a, name=rname, defaults=dict(
            relationship=rel, organization=org, email=f"ref{i + 1}.{user.pk}@example.com",
            status=Reference.Status.CHECKED, checked_on=on, checked_by=owner))
    a.save()
    return a
