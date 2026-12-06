"""Dec 6: one player record per existing coach or mentor, filled from what their profiles already held.

Steps the old profiles never collected (references, signed code of conduct, FCRA consent) start empty, so
existing profiles stay hidden until the player finishes them, as the Dec 6 summary requires.
"""
from decimal import Decimal

from django.db import migrations
from django.utils import timezone

CONDUCT = (
    "PLACEHOLDER TEXT FOR THE MVP. A Virginia-licensed attorney must write or review this document before launch.\n\n"
    "As a ConnectMyCoach coach or mentor I agree that:\n\n"
    "1. A parent or guardian is present at every in-person session.\n\n"
    "2. All messages go through the parent's ConnectMyCoach account. I never message a player directly, by text, "
    "social media or any other app.\n\n"
    "3. I never drive or transport a player, for any reason.\n\n"
    "4. Video calls are parent-visible: a parent can see and hear the call, and the link goes only to the parent's account.\n\n"
    "5. Payments for anything I arrange through ConnectMyCoach are made on the platform. I don't accept cash, Venmo, "
    "Cash App, Zelle or any other off-platform payment, and I understand my account can be removed if I do.\n\n"
    "6. I report any safety concern straight away with the Report a concern link."
)
DISCLOSURE = (
    "PLACEHOLDER TEXT FOR THE MVP. Counsel must review this disclosure for FCRA and state-law compliance before launch.\n\n"
    "DISCLOSURE REGARDING BACKGROUND INVESTIGATION\n\n"
    "ConnectMyCoach may obtain a consumer report about you from a consumer reporting agency (Checkr or Sterling) "
    "to decide whether you can coach or mentor on ConnectMyCoach. The report may include criminal records and a "
    "search of the national sex-offender registry. It will be repeated each year while you are on the platform.\n\n"
    "This disclosure is shown on its own, separate from any other terms, as the Fair Credit Reporting Act requires."
)
RIGHTS = (
    "PLACEHOLDER: before launch, replace this text with the current Consumer Financial Protection Bureau form "
    "\"A Summary of Your Rights Under the Fair Credit Reporting Act\" (and any state notices counsel requires). "
    "The flows that show it, record receipt and attach it to pre-adverse action notices are already in place."
)


def forward(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    AthleteRecord = apps.get_model("compliance", "AthleteRecord")
    CoachProfile = apps.get_model("coaches", "CoachProfile")
    MentorProfile = apps.get_model("mentorship", "MentorProfile")
    SiteSettings = apps.get_model("core", "SiteSettings")
    LegalDocument = apps.get_model("core", "LegalDocument")
    today = timezone.localdate()

    for site in SiteSettings.objects.all():
        site.mentor_commission_pct = Decimal("40")
        site.save(update_fields=["mentor_commission_pct"])

    user_ids = set(CoachProfile.objects.values_list("user_id", flat=True)) | set(MentorProfile.objects.values_list("user_id", flat=True))
    for user in User.objects.filter(pk__in=user_ids):
        coach = CoachProfile.objects.filter(user=user).first()
        mentor = MentorProfile.objects.filter(user=user).first()
        a = AthleteRecord(user=user)
        if coach:
            a.school = coach.university
            a.confirms_18_plus = coach.confirms_18_plus
            a.stripe_account_id = coach.stripe_account_id
            a.charges_enabled = coach.payouts_enabled and bool(coach.stripe_account_id)
            a.cleared_training = coach.status == "approved"
            if coach.id_verified:
                a.id_status, a.id_verified_on = "verified", coach.bg_completed_on or today
            if coach.bg_status == "clear" and coach.bg_completed_on:
                a.bg_status, a.bg_completed_on = "clear", coach.bg_completed_on
            if coach.roster_verified:
                a.roster_verified_on = (coach.approved_at.date() if coach.approved_at else today)
            a.training_completed_on = coach.safesport_completed_on
            if coach.safesport_certificate:
                a.training_certificate = coach.safesport_certificate.name
        if mentor:
            a.school = a.school or mentor.college
            if mentor.playing_status == "former":
                a.playing_status = "former"
            if not a.stripe_account_id:
                a.stripe_account_id = mentor.stripe_account_id
                a.charges_enabled = mentor.payouts_enabled and bool(mentor.stripe_account_id)
            a.cleared_mentorship = mentor.status == "approved"
            if a.bg_status != "clear" and mentor.bg_status == "clear" and mentor.bg_completed_on:
                a.bg_status, a.bg_completed_on = "clear", mentor.bg_completed_on
            if not a.roster_verified_on and mentor.credentials_verified:
                a.roster_verified_on = mentor.credentials_verified_at.date() if mentor.credentials_verified_at else today
        a.save()

    docs = [
        ("code-of-conduct", "Code of Conduct", "agreement", "Safety rules every coach and mentor signs, and re-signs each year.", CONDUCT),
        ("fcra-disclosure", "Background Check Disclosure", "agreement", "Standalone FCRA disclosure shown before consent.", DISCLOSURE),
        ("fcra-summary-of-rights", "A Summary of Your Rights Under the FCRA", "policy", "Given with every background check and adverse action notice.", RIGHTS),
    ]
    for slug, title, kind, summary, body in docs:
        LegalDocument.objects.get_or_create(slug=slug, defaults=dict(title=title, kind=kind, audience="coach", requires_acceptance=False,
                                                                     summary=summary, body=body))


class Migration(migrations.Migration):
    dependencies = [
        ("compliance", "0001_initial"),
        ("coaches", "0002_formula_packs"),
        ("core", "0004_dec6_settings"),
        ("mentorship", "0002_default_content"),
        ("bookings", "0005_ledger_athlete"),
    ]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
