"""One record per D1 player who coaches or mentors (Dec 6 engineer summary).

The same person can have a coach profile and a mentor profile; both read this record:

- Stripe: the player's own connected account. Families pay on it directly (direct charges) and the
  platform fee is the charge's application fee. `processing_credit_cents` is what the platform owes the
  player after a refund (Stripe keeps its fee on refunds) and is repaid by lowering later application fees.
- Clearance (F-04, F-13, F-30): former or current player, the school's written confirmation, and what the
  owner has cleared the player for. Uncleared current players get an anonymous, credential-only profile.
- Screening (F-12, F-14, F-21): photo ID, background check (with the FCRA steps), roster and soccer history,
  references, abuse-prevention training and the signed code of conduct. Every step is re-checked yearly and
  the profile stays hidden until all of them are current.
- NIL (F-31): flags raised when one family's payments to one player reach the reporting threshold.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from coaches.models import private_storage


def add_business_days(day, n):
    """The date n business days (Monday to Friday) after `day`. Public holidays are not counted out."""
    while n > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    return day


class AthleteRecord(models.Model):
    class PlayingStatus(models.TextChoices):
        CURRENT = "current", "Current D1 player"
        FORMER = "former", "Former D1 player (out of eligibility)"

    class SchoolClearance(models.TextChoices):
        NOT_REQUESTED = "not_requested", "Not requested yet"
        PENDING = "pending", "Asked, waiting for the school"
        CLEARED = "cleared", "Confirmed in writing"
        DECLINED = "declined", "School said no"

    class IdStatus(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        PENDING = "pending", "Checking"
        VERIFIED = "verified", "Verified, 18 or older"
        FAILED = "failed", "Couldn't verify"

    class BgStatus(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        PENDING = "pending", "In progress"
        CLEAR = "clear", "Clear"
        CONSIDER = "consider", "Needs review"
        PRE_ADVERSE = "pre_adverse", "Pre-adverse notice sent"
        ADVERSE = "adverse", "Adverse action taken"

    class BgProvider(models.TextChoices):
        CHECKR = "checkr", "Checkr"
        STERLING = "sterling", "Sterling"

    BG_COUNTS = ("clear", "pending")

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="athlete")
    public_ref = models.CharField(max_length=12, unique=True, null=True, editable=False,
                                  help_text="Opaque key for anonymous profile URLs, so the address never reveals a name.")

    # ----- Stripe Connect: families pay on this account directly -----
    stripe_account_id = models.CharField(max_length=64, blank=True)
    charges_enabled = models.BooleanField(default=False, help_text="Stripe says the account can take card payments.")
    processing_credit_cents = models.PositiveIntegerField(
        default=0, help_text="Card processing the platform owes this player after refunds. Repaid out of later platform fees.")

    # ----- Clearance (F-04, F-13, F-30) -----
    playing_status = models.CharField(max_length=10, choices=PlayingStatus.choices, default=PlayingStatus.CURRENT)
    school = models.CharField(max_length=120, blank=True)
    conference = models.CharField(max_length=40, blank=True, help_text="Shown on anonymous profiles, e.g. ACC or Big Ten.")
    school_clearance = models.CharField(max_length=14, choices=SchoolClearance.choices, default=SchoolClearance.NOT_REQUESTED)
    school_contact = models.CharField("Compliance office contact", max_length=200, blank=True)
    school_confirmation_on = models.DateField("Written confirmation received on", null=True, blank=True)
    school_confirmation_file = models.FileField(storage=private_storage, upload_to="school_confirmations/", blank=True)
    cleared_training = models.BooleanField("Cleared for training", default=False)
    cleared_mentorship = models.BooleanField("Cleared for mentorship", default=False)
    named_profile = models.BooleanField(
        "Cleared for a named profile", default=False,
        help_text="Current players only, and only once the school has confirmed in writing. Former players always have a named profile.")
    clearance_notes = models.TextField(blank=True)
    clearance_updated_at = models.DateTimeField(null=True, blank=True)
    clearance_updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # ----- Screening (F-12, F-14, F-21) -----
    confirms_18_plus = models.BooleanField("Confirms they are 18 or older", default=False)
    id_status = models.CharField(max_length=12, choices=IdStatus.choices, default=IdStatus.NOT_STARTED)
    id_session_ref = models.CharField("Stripe Identity session", max_length=80, blank=True)
    id_verified_on = models.DateField(null=True, blank=True)

    bg_provider = models.CharField(max_length=10, choices=BgProvider.choices, default=BgProvider.CHECKR)
    bg_disclosure_seen_at = models.DateTimeField("Saw the standalone FCRA disclosure", null=True, blank=True)
    bg_consent_name = models.CharField("Signed consent as", max_length=120, blank=True)
    bg_consent_at = models.DateTimeField(null=True, blank=True)
    bg_rights_ack_at = models.DateTimeField("Received the Summary of Rights", null=True, blank=True)
    bg_status = models.CharField(max_length=12, choices=BgStatus.choices, default=BgStatus.NOT_STARTED)
    bg_candidate_ref = models.CharField(max_length=80, blank=True)
    bg_report_ref = models.CharField(max_length=80, blank=True)
    bg_completed_on = models.DateField(null=True, blank=True)
    bg_pre_adverse_at = models.DateTimeField(null=True, blank=True)
    bg_adverse_at = models.DateTimeField(null=True, blank=True)
    bg_adverse_reason = models.TextField("Reason (from the report)", blank=True)
    bg_fee_ref = models.CharField("Screening fee payment", max_length=64, blank=True)

    roster_verified_on = models.DateField("Roster and soccer history verified on", null=True, blank=True)
    roster_notes = models.TextField(blank=True)

    training_certificate = models.FileField(storage=private_storage, upload_to="training_certs/", blank=True)
    training_submitted_on = models.DateField("Player says they completed training on", null=True, blank=True)
    training_completed_on = models.DateField("Training verified, completed on", null=True, blank=True)

    conduct_signed_at = models.DateTimeField(null=True, blank=True)
    conduct_version = models.PositiveIntegerField(default=0)
    conduct_signed_name = models.CharField(max_length=120, blank=True)

    screening_valid_until = models.DateField(
        null=True, blank=True, editable=False,
        help_text="Day the first screening step runs out. Empty while any step is missing. Kept up to date on every save.")
    expiry_warned_for = models.DateField(null=True, blank=True, editable=False)
    owner_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__first_name", "user__last_name"]

    def __str__(self):
        return self.user.get_full_name() or self.user.email

    def get_owner_url(self):
        return reverse("owner:athlete", args=[self.pk])

    def save(self, *args, **kwargs):
        if not self.public_ref:
            self.public_ref = new_public_ref()
        self.screening_valid_until = self.compute_valid_until() if self.pk else None
        super().save(*args, **kwargs)

    # ----- profiles -----
    @property
    def coach_profile(self):
        try:
            return self.user.coach
        except Exception:
            return None

    @property
    def mentor_profile(self):
        return self.user.mentor_profile

    @property
    def position_label(self):
        c = self.coach_profile
        if c and c.position:
            return c.get_position_display()
        m = self.mentor_profile
        if m and m.position:
            return m.get_position_display()
        return "player"

    # ----- clearance -----
    @property
    def is_former(self):
        return self.playing_status == self.PlayingStatus.FORMER

    @property
    def school_confirmed(self):
        return self.school_clearance == self.SchoolClearance.CLEARED and bool(self.school_confirmation_on)

    @property
    def is_named(self):
        """Former players show a standard named profile; current players only once cleared in writing."""
        return self.is_former or (self.named_profile and self.school_confirmed)

    @property
    def credential_line(self):
        """What an anonymous profile shows instead of a name, e.g. "Current D1 midfielder, ACC"."""
        when = "Former" if self.is_former else "Current"
        position = self.position_label.split(" / ")[0].lower()
        m = self.mentor_profile
        division = (m.division_short or "college") if m and not self.coach_profile else "D1"
        return f"{when} {division} {position}" + (f", {self.conference}" if self.conference else "")

    @property
    def profile_mode_label(self):
        if self.is_former:
            return "Named profile (former D1 player)"
        if self.is_named:
            return "Named NIL profile (school confirmed)"
        return "Anonymous credential-only profile"

    # ----- Stripe -----
    @property
    def can_take_payments(self):
        return bool(self.stripe_account_id and self.charges_enabled)

    # ----- screening -----
    @staticmethod
    def _site():
        from core.models import SiteSettings
        return SiteSettings.get()

    def _conduct_doc(self):
        from core.models import LegalDocument
        return LegalDocument.objects.filter(slug="code-of-conduct").first()

    def checked_reference_dates(self):
        if not self.pk:
            return []
        return list(self.references.filter(status=Reference.Status.CHECKED, checked_on__isnull=False)
                    .order_by("-checked_on").values_list("checked_on", flat=True))

    def step_dates(self):
        """When each screening step was last done (None if missing or not valid)."""
        site = self._site()
        refs = self.checked_reference_dates()
        doc = self._conduct_doc()
        conduct_ok = bool(self.conduct_signed_at) and (doc is None or self.conduct_version >= doc.version)
        return {
            "id": self.id_verified_on if self.id_status == self.IdStatus.VERIFIED else None,
            # A yearly re-check in progress keeps last year's clear result until it runs out.
            "background": self.bg_completed_on if self.bg_status in self.BG_COUNTS else None,
            "roster": self.roster_verified_on,
            "references": refs[site.references_required - 1] if site.references_required and len(refs) >= site.references_required else (
                timezone.localdate() if not site.references_required else None),
            "training": self.training_completed_on,
            "conduct": timezone.localtime(self.conduct_signed_at).date() if conduct_ok else None,
        }

    def compute_valid_until(self):
        if not self.confirms_18_plus:
            return None
        valid = timedelta(days=self._site().screening_valid_days)
        dates = self.step_dates()
        if any(d is None for d in dates.values()):
            return None
        return min(d + valid for d in dates.values())

    def screening_steps(self):
        """F-12 checklist, in order, with who does each step and when it runs out."""
        site = self._site()
        valid = timedelta(days=site.screening_valid_days)
        today = timezone.localdate()
        dates = self.step_dates()
        refs_n = site.references_required
        labels = [
            ("id", "Photo ID check with Stripe Identity (confirms you are 18 or older)", "you"),
            ("background", "Background check: criminal records and the national sex-offender registry", "you, then ConnectMyCoach"),
            ("roster", "Roster and soccer-history verification", "ConnectMyCoach"),
            ("references", f"{refs_n} reference{'s' if refs_n != 1 else ''} checked", "you, then ConnectMyCoach"),
            ("training", "Abuse-prevention training (SafeSport or equivalent)", "you, then ConnectMyCoach"),
            ("conduct", "Signed code of conduct", "you"),
        ]
        out = []
        for key, label, who in labels:
            d = dates[key]
            expires = d + valid if d else None
            out.append({"key": key, "label": label, "who": who, "done": bool(d and expires >= today), "done_on": d,
                        "expires": expires, "expired": bool(d and expires < today),
                        "soon": bool(d and today <= expires <= today + timedelta(days=30))})
        return out

    @property
    def screening_complete(self):
        return bool(self.confirms_18_plus and self.screening_valid_until and self.screening_valid_until >= timezone.localdate()
                    and self.bg_status in self.BG_COUNTS)

    @property
    def bg_renewing(self):
        return self.bg_status == self.BgStatus.PENDING and bool(self.bg_completed_on)

    @property
    def fcra_ready(self):
        """Disclosure seen, consent signed and Summary of Rights received for the current check."""
        return bool(self.bg_disclosure_seen_at and self.bg_consent_at and self.bg_rights_ack_at)

    @property
    def can_send_final_adverse(self):
        if self.bg_status != self.BgStatus.PRE_ADVERSE or not self.bg_pre_adverse_at:
            return False
        wait = self._site().adverse_action_wait_business_days
        return timezone.localdate() >= add_business_days(timezone.localtime(self.bg_pre_adverse_at).date(), wait)

    @property
    def final_adverse_earliest(self):
        if not self.bg_pre_adverse_at:
            return None
        return add_business_days(timezone.localtime(self.bg_pre_adverse_at).date(), self._site().adverse_action_wait_business_days)

    # ----- what the record allows -----
    def can_list(self, activity):
        """Whether profiles for `activity` ("training" or "mentorship") can be shown and booked."""
        cleared = self.cleared_training if activity == "training" else self.cleared_mentorship
        return cleared and self.screening_complete and self.can_take_payments


def new_public_ref():
    import secrets
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(10))


def listable_q(prefix, activity):
    """Database filter matching AthleteRecord.can_list, for querysets of profiles: prefix is the path to the
    record from the profile (e.g. "user__athlete__")."""
    today = timezone.localdate()
    return models.Q(**{
        f"{prefix}cleared_{'training' if activity == 'training' else 'mentorship'}": True,
        f"{prefix}confirms_18_plus": True, f"{prefix}screening_valid_until__gte": today, f"{prefix}bg_status__in": AthleteRecord.BG_COUNTS,
        f"{prefix}charges_enabled": True,
    }) & ~models.Q(**{f"{prefix}stripe_account_id": ""})


class Reference(models.Model):
    class Relationship(models.TextChoices):
        COACH = "coach", "Coach"
        TEACHER = "teacher", "Teacher or professor"
        EMPLOYER = "employer", "Employer or supervisor"
        OTHER = "other", "Other (not family)"

    class Status(models.TextChoices):
        PENDING = "pending", "Not checked yet"
        CHECKED = "checked", "Checked: good"
        CONCERN = "concern", "Checked: concern raised"
        UNREACHABLE = "unreachable", "Couldn't reach"

    athlete = models.ForeignKey(AthleteRecord, on_delete=models.CASCADE, related_name="references")
    name = models.CharField(max_length=120)
    relationship = models.CharField(max_length=10, choices=Relationship.choices)
    organization = models.CharField(max_length=120, blank=True)
    email = models.EmailField()
    phone = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    checked_on = models.DateField(null=True, blank=True)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    notes = models.TextField("Owner notes", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.name} ({self.get_relationship_display()})"


class NILFlag(models.Model):
    """F-31: a family-to-player total that reached the reporting threshold, or one package at or above it."""

    class Reason(models.TextChoices):
        RUNNING_TOTAL = "running_total", "Running total reached the threshold"
        SINGLE_PACKAGE = "single_package", "One package at or above the threshold"

    class Status(models.TextChoices):
        OPEN = "open", "Report due"
        REPORTED = "reported", "Reported to NIL Go"
        DISMISSED = "dismissed", "Dismissed"

    athlete = models.ForeignKey(AthleteRecord, on_delete=models.PROTECT, related_name="nil_flags")
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.PROTECT, related_name="nil_flags")
    reason = models.CharField(max_length=16, choices=Reason.choices)
    total_cents = models.PositiveIntegerField(help_text="Family's payments to this player when the flag was raised")
    threshold_cents = models.PositiveIntegerField()
    source = models.CharField(max_length=120, blank=True, help_text="The payment that crossed the threshold")
    triggered_at = models.DateTimeField(default=timezone.now)
    due_on = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    reported_on = models.DateField(null=True, blank=True)
    report_ref = models.CharField("NIL Go reference", max_length=80, blank=True)
    notes = models.TextField(blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["status", "due_on"]
        constraints = [
            models.UniqueConstraint(fields=["athlete", "family"], condition=models.Q(reason="running_total"),
                                    name="nil_one_running_total_flag_per_pair"),
        ]

    def __str__(self):
        return f"NIL {self.athlete} / {self.family}: ${self.total_cents / 100:,.2f}"

    @property
    def is_overdue(self):
        return self.status == self.Status.OPEN and self.due_on < timezone.localdate()
