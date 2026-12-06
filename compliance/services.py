"""Player records: creation, Stripe onboarding and screening refresh."""
from django.db import transaction
from django.utils import timezone

from bookings.payments import get_gateway
from core.audit import activity
from core.notify import notify, notify_owners, url
from core.models import SiteSettings

from .models import AthleteRecord


def athlete_for(user):
    """The player record behind a coach or mentor profile, created on first use."""
    try:
        return user.athlete
    except AthleteRecord.DoesNotExist:
        pass
    defaults = {}
    coach = getattr(user, "coach", None) if user.is_coach else None
    mentor = user.mentor_profile
    if coach:
        defaults.update(school=coach.university, confirms_18_plus=coach.confirms_18_plus)
    if mentor:
        defaults.setdefault("school", mentor.college)
        if mentor.playing_status == "former":
            defaults["playing_status"] = AthleteRecord.PlayingStatus.FORMER
    with transaction.atomic():
        athlete, _ = AthleteRecord.objects.get_or_create(user=user, defaults=defaults)
    try:
        del user._state.fields_cache["athlete"]
    except (KeyError, AttributeError):
        pass
    return athlete


def connect_stripe(athlete, by=None):
    """Create the player's connected account. In production this returns Stripe's onboarding link."""
    gw = get_gateway()
    if not athlete.stripe_account_id:
        athlete.stripe_account_id = gw.create_connected_account(athlete.user, SiteSettings.get().stripe_account_type)
    link = gw.onboarding_url(athlete.stripe_account_id, return_url="/")
    if link is None:  # test mode: onboarding finishes at once
        athlete.charges_enabled = gw.account_status(athlete.stripe_account_id)["charges_enabled"]
    athlete.save()
    activity(athlete.user, "Connected a Stripe account for payments", actor=by)
    return link


def refresh_screening():
    """Recompute every record's screening dates (daily job, and after the code of conduct changes)."""
    n = 0
    for a in AthleteRecord.objects.all():
        before = a.screening_valid_until
        a.save()
        n += before != a.screening_valid_until
    return n


def visible_now(athlete):
    return athlete.screening_complete and athlete.can_take_payments


def today():
    return timezone.localdate()


def profile_or_404(qs, key, user=None):
    """Find a coach or mentor profile by its public key. Anonymous profiles are reached only through their
    opaque "p-..." key; their name-based slug answers 404 to everyone but the player and owners."""
    from django.http import Http404
    from django.shortcuts import get_object_or_404

    if key.startswith("p-"):
        return get_object_or_404(qs, user__athlete__public_ref=key[2:])
    obj = get_object_or_404(qs, slug=key)
    privileged = user is not None and user.is_authenticated and (user.pk == obj.user_id or user.is_owner)
    if obj.is_anonymous and not privileged:
        raise Http404
    return obj


# ---------------------------------------------------------------- screening steps (F-12, F-21)

class ScreeningError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _doc(slug):
    from core.models import LegalDocument
    return LegalDocument.objects.filter(slug=slug).first()


def verify_identity(athlete, by=None):
    """Start (and in test mode finish) the Stripe Identity check. Returns a redirect URL in production."""
    from .providers import ProviderNotConfigured, get_identity

    if not athlete.confirms_18_plus:
        raise ScreeningError("Please confirm you are 18 or older first. Coaches and mentors must be adults.")
    try:
        idp = get_identity()
        ref, redirect_url = idp.start(athlete, return_url="/athlete/screening/")
    except ProviderNotConfigured as e:
        raise ScreeningError(f"ID checks aren't available right now. ({e})")
    athlete.id_session_ref, athlete.id_status = ref, AthleteRecord.IdStatus.PENDING
    if redirect_url is None:
        res = idp.result(ref)
        if res["status"] == "verified" and res["is_18_plus"]:
            athlete.id_status, athlete.id_verified_on = AthleteRecord.IdStatus.VERIFIED, today()
        else:
            athlete.id_status = AthleteRecord.IdStatus.FAILED
    athlete.save()
    activity(athlete.user, f"Photo ID check: {athlete.get_id_status_display()}", actor=by)
    return redirect_url


def start_fcra(athlete):
    """A new (or yearly) background check starts the FCRA steps again: disclosure, consent, rights."""
    if athlete.bg_status in (AthleteRecord.BgStatus.PRE_ADVERSE, AthleteRecord.BgStatus.ADVERSE, AthleteRecord.BgStatus.CONSIDER):
        raise ScreeningError("Your background check is with ConnectMyCoach for review. We'll be in touch by email.")
    if athlete.bg_status == AthleteRecord.BgStatus.PENDING:
        raise ScreeningError("Your background check is already in progress.")
    athlete.bg_disclosure_seen_at = athlete.bg_consent_at = athlete.bg_rights_ack_at = None
    athlete.bg_consent_name = ""
    athlete.save()


def record_fcra(athlete, step, signed_name=""):
    """Record one FCRA step, strictly in order."""
    now = timezone.now()
    if step == "disclosure":
        athlete.bg_disclosure_seen_at = now
    elif step == "consent":
        if not athlete.bg_disclosure_seen_at:
            raise ScreeningError("Please read the disclosure first.")
        full = athlete.user.get_full_name().strip().lower()
        if not signed_name.strip() or (full and signed_name.strip().lower() != full):
            raise ScreeningError("Please type your full legal name exactly as on your account to sign.")
        athlete.bg_consent_name, athlete.bg_consent_at = signed_name.strip(), now
    elif step == "rights":
        if not athlete.bg_consent_at:
            raise ScreeningError("Please sign the authorization first.")
        athlete.bg_rights_ack_at = now
    else:
        raise ScreeningError("Unknown step.")
    athlete.save()


def order_background_check(athlete, card=None, by=None):
    """Order the check once the FCRA steps are done. Charges the player's fee first if they pay for it."""
    from bookings.payments import PaymentError

    from .providers import ProviderNotConfigured, get_background

    if not athlete.fcra_ready:
        raise ScreeningError("Please finish the disclosure, authorization and Summary of Rights first.")
    if athlete.bg_status == AthleteRecord.BgStatus.PENDING:
        raise ScreeningError("Your background check is already in progress.")
    site = SiteSettings.get()
    fee = site.screening_fee_cents if site.screening_fee_payer == SiteSettings.ScreeningPayer.PLAYER else 0
    try:
        provider = get_background(athlete.bg_provider)
    except ProviderNotConfigured as e:
        raise ScreeningError(f"Background checks aren't available right now. ({e})")
    if fee:
        if not card:
            raise ScreeningError("Please enter a card for the background check fee.")
        try:
            athlete.bg_fee_ref = get_gateway().platform_charge(fee, card, "Background check fee")
        except PaymentError as e:
            raise ScreeningError(str(e))
        from bookings.models import PaymentTransaction
        PaymentTransaction.objects.create(kind=PaymentTransaction.Kind.SCREENING_FEE, athlete=athlete, amount_cents=fee, fee_cents=fee,
                                          processor_ref=athlete.bg_fee_ref, card_last4=card.get("last4", ""),
                                          note="Background check fee paid by the player", created_by=by)
    athlete.bg_candidate_ref = athlete.bg_candidate_ref or provider.create_candidate(athlete)
    athlete.bg_report_ref = provider.order_report(athlete.bg_candidate_ref)
    athlete.bg_status = AthleteRecord.BgStatus.PENDING
    athlete.bg_pre_adverse_at = athlete.bg_adverse_at = None
    athlete.bg_adverse_reason = ""
    athlete.save()
    activity(athlete.user, f"Ordered a background check ({provider.label})", actor=by)
    notify_owners("screening", f"Background check ordered: {athlete}", f"{athlete} ordered a background check. {url(athlete.get_owner_url())}")


def record_background_result(athlete, result, report_ref="", by=None):
    """The provider's result (its webhook in production; the owner page in test mode)."""
    if athlete.bg_status != AthleteRecord.BgStatus.PENDING:
        raise ScreeningError("No background check is in progress.")
    if report_ref:
        athlete.bg_report_ref = report_ref
    if result == "clear":
        athlete.bg_status, athlete.bg_completed_on = AthleteRecord.BgStatus.CLEAR, today()
        notify(athlete.user, "screening", "Your background check is clear", "Thanks. That step of your screening is done.")
    elif result == "consider":
        athlete.bg_status = AthleteRecord.BgStatus.CONSIDER
        notify_owners("screening", f"Background check needs review: {athlete}",
                      f"{athlete}'s report came back for review. Your profile actions: {url(athlete.get_owner_url())}")
    else:
        raise ScreeningError("Unknown result.")
    athlete.save()
    activity(athlete.user, f"Background check result: {athlete.get_bg_status_display()}", actor=by)


def send_pre_adverse(athlete, reason, by):
    """FCRA step 1 of adverse action: notice + copy of the report + Summary of Rights, then a waiting period."""
    if athlete.bg_status != AthleteRecord.BgStatus.CONSIDER:
        raise ScreeningError("A pre-adverse notice can only follow a report that needs review.")
    if not reason.strip():
        raise ScreeningError("Please say which part of the report the decision is based on.")
    site = SiteSettings.get()
    athlete.bg_status, athlete.bg_pre_adverse_at, athlete.bg_adverse_reason = AthleteRecord.BgStatus.PRE_ADVERSE, timezone.now(), reason.strip()
    athlete.save()
    rights = _doc("fcra-summary-of-rights")
    notify(athlete.user, "screening", "Pre-adverse action notice about your background check",
           "PLACEHOLDER NOTICE: counsel to review before launch.\n\n"
           f"Based on your background report ({athlete.get_bg_provider_display()}, report {athlete.bg_report_ref}), ConnectMyCoach "
           f"may decide not to let you coach or mentor on the platform. The part of the report concerned: {reason.strip()}\n\n"
           f"You can get a free copy of your report from {athlete.get_bg_provider_display()} and dispute anything that is wrong or "
           f"incomplete. We will wait at least {site.adverse_action_wait_business_days} business days before any final decision.\n\n"
           f"A Summary of Your Rights Under the FCRA: {url('/legal/' + rights.slug + '/') if rights else '(attached)'}")
    activity(athlete.user, "Pre-adverse action notice sent", actor=by)


def send_final_adverse(athlete, by):
    if not athlete.can_send_final_adverse:
        raise ScreeningError("The waiting period after the pre-adverse notice hasn't ended yet.")
    athlete.bg_status, athlete.bg_adverse_at = AthleteRecord.BgStatus.ADVERSE, timezone.now()
    athlete.cleared_training = athlete.cleared_mentorship = False
    athlete.save()
    rights = _doc("fcra-summary-of-rights")
    notify(athlete.user, "screening", "Adverse action notice",
           "PLACEHOLDER NOTICE: counsel to review before launch.\n\n"
           "Based in whole or in part on your background report, ConnectMyCoach can't approve you to coach or mentor. "
           f"{athlete.get_bg_provider_display()} made the report but did not make this decision and can't tell you why it was made. "
           "You have the right to a free copy of your report within 60 days and to dispute its accuracy or completeness "
           f"with {athlete.get_bg_provider_display()}.\n\n"
           f"A Summary of Your Rights Under the FCRA: {url('/legal/' + rights.slug + '/') if rights else '(attached)'}")
    activity(athlete.user, "Final adverse action notice sent; profiles hidden", actor=by)


def clear_after_review(athlete, note, by):
    """The owner decides the report doesn't disqualify (or the player's dispute succeeded)."""
    if athlete.bg_status not in (AthleteRecord.BgStatus.CONSIDER, AthleteRecord.BgStatus.PRE_ADVERSE):
        raise ScreeningError("Only a report under review can be cleared.")
    athlete.bg_status, athlete.bg_completed_on = AthleteRecord.BgStatus.CLEAR, today()
    athlete.owner_notes = (athlete.owner_notes + f"\n{today():%Y-%m-%d} background cleared after review: {note}").strip()
    athlete.save()
    notify(athlete.user, "screening", "Your background check is clear", "Thanks for your patience. That step of your screening is done.")
    activity(athlete.user, "Background check cleared after review", actor=by)


def sign_conduct(athlete, signed_name):
    doc = _doc("code-of-conduct")
    full = athlete.user.get_full_name().strip().lower()
    if not signed_name.strip() or (full and signed_name.strip().lower() != full):
        raise ScreeningError("Please type your full legal name exactly as on your account to sign.")
    athlete.conduct_signed_at, athlete.conduct_version, athlete.conduct_signed_name = timezone.now(), doc.version if doc else 1, signed_name.strip()
    athlete.save()
    activity(athlete.user, f"Signed the code of conduct (version {athlete.conduct_version})")
