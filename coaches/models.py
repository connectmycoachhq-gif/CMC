from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.text import slugify

private_storage = FileSystemStorage(location=settings.PRIVATE_MEDIA_ROOT, base_url=None)

LEVEL_CHOICES = [
    ("recreational", "Recreational"),
    ("travel", "Travel / club"),
    ("high_school", "High school"),
    ("academy", "ECNL / MLS NEXT"),
]
SPECIALTY_CHOICES = [
    ("goalkeeping", "Goalkeeping"),
    ("finishing", "Finishing"),
    ("dribbling", "Dribbling and 1v1"),
    ("first_touch", "First touch"),
    ("passing", "Passing and vision"),
    ("defending", "Defending"),
    ("speed", "Speed and agility"),
]
LENGTHS = (45, 60, 90)


class CoachProfile(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Application in progress"
        SUBMITTED = "submitted", "Awaiting owner review"
        NEEDS_INFO = "needs_info", "More information requested"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Not approved"
        SUSPENDED = "suspended", "Suspended"

    class Team(models.TextChoices):
        MENS = "mens", "Men's team"
        WOMENS = "womens", "Women's team"

    class Gender(models.TextChoices):
        WOMAN = "woman", "Woman"
        MAN = "man", "Man"
        OTHER = "other", "Prefer not to say"

    class Position(models.TextChoices):
        GK = "GK", "Goalkeeper"
        DEF = "DEF", "Defender"
        MID = "MID", "Midfielder"
        FWD = "FWD", "Forward"

    class BookingMode(models.TextChoices):
        INSTANT = "instant", "Instant book: sessions confirm right away"
        REQUEST = "request", "Request to book: I accept each request (within 12 hours)"

    class BGStatus(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        PENDING = "pending", "Pending"
        CLEAR = "clear", "Clear"
        NEEDS_REVIEW = "needs_review", "Needs review"
        FAILED = "failed", "Failed"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="coach")
    slug = models.SlugField(unique=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    status_reason = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    # F-04 public profile
    photo = models.ImageField(upload_to="coach_photos/", blank=True)
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True)
    university = models.CharField(max_length=120, blank=True)
    team = models.CharField(max_length=10, choices=Team.choices, blank=True)
    class_year = models.CharField("Class year", max_length=40, blank=True, help_text="e.g. Junior, or Class of 2025")
    position = models.CharField(max_length=4, choices=Position.choices, blank=True)
    roster_url = models.URLField("Link to your official roster page", blank=True)
    bio = models.TextField("Short bio", max_length=500, blank=True)
    highlights = models.TextField("Playing highlights", blank=True, help_text="One per line, up to 5.")
    age_min = models.PositiveSmallIntegerField("Youngest age group (U)", default=8)
    age_max = models.PositiveSmallIntegerField("Oldest age group (U)", default=14)
    levels = models.CharField(max_length=200, blank=True)
    specialties = models.CharField(max_length=200, blank=True)

    # Sessions and rates (cents per session)
    offers_one_on_one = models.BooleanField("1-on-1 sessions", default=True)
    offers_sibling = models.BooleanField("Sibling pair sessions", default=False)
    price_60 = models.PositiveIntegerField(null=True, blank=True)
    price_45 = models.PositiveIntegerField(null=True, blank=True)
    price_90 = models.PositiveIntegerField(null=True, blank=True)
    sibling_price_60 = models.PositiveIntegerField(null=True, blank=True)
    sibling_price_45 = models.PositiveIntegerField(null=True, blank=True)
    sibling_price_90 = models.PositiveIntegerField(null=True, blank=True)
    booking_mode = models.CharField(max_length=10, choices=BookingMode.choices, default=BookingMode.INSTANT)

    # Fields and travel
    home_zip = models.CharField("Home ZIP code", max_length=10, blank=True)
    home_lat = models.FloatField(null=True, blank=True)
    home_lng = models.FloatField(null=True, blank=True)
    travel_radius_miles = models.PositiveSmallIntegerField("Travel radius (miles)", default=10)
    allows_family_location = models.BooleanField("I can train at the family's location", default=False)

    # Availability rules (F-05)
    min_notice_hours = models.PositiveSmallIntegerField("Minimum notice (hours)", default=24)
    buffer_minutes = models.PositiveSmallIntegerField("Buffer between sessions (minutes)", default=30)
    gcal_connected = models.BooleanField(default=False)
    gcal_token_encrypted = models.TextField(blank=True)
    gcal_calendar_ids = models.CharField(max_length=500, blank=True, default="primary")
    gcal_last_sync = models.DateTimeField(null=True, blank=True)

    # F-13 compliance answers (coach)
    confirms_18_plus = models.BooleanField("I am 18 or older", default=False)
    school_approval_file = models.FileField(storage=private_storage, upload_to="school_approvals/", blank=True)
    school_approval_attested = models.BooleanField(
        "My school's compliance office has approved my fee-for-lesson work", default=False
    )
    on_f1_visa = models.BooleanField("Are you on an F-1 student visa?", null=True, blank=True)
    no_facilities_attested = models.BooleanField(
        "I will not use university facilities, uniforms or logos in sessions", default=False
    )
    safesport_certificate = models.FileField(storage=private_storage, upload_to="training_certs/", blank=True)

    # F-12 verification (entered by the owner)
    bg_provider = models.CharField("Background check provider", max_length=60, default="Checkr")
    bg_status = models.CharField(max_length=20, choices=BGStatus.choices, default=BGStatus.NOT_STARTED)
    bg_completed_on = models.DateField(null=True, blank=True)
    bg_expires_on = models.DateField(null=True, blank=True)
    bg_expiry_warned = models.BooleanField(default=False)
    roster_verified = models.BooleanField(default=False)
    id_verified = models.BooleanField(default=False)
    safesport_completed_on = models.DateField("Abuse-prevention training completed on", null=True, blank=True)

    # F-07 payouts
    stripe_account_id = models.CharField(max_length=64, blank=True)
    payouts_enabled = models.BooleanField(default=False)

    # Owner tools
    edits_flagged = models.BooleanField(default=False)
    edits_flagged_fields = models.CharField(max_length=200, blank=True)
    is_featured = models.BooleanField(default=False)
    featured_highlight = models.CharField(max_length=80, blank=True, help_text='e.g. "2025 All-Conference"')
    featured_order = models.PositiveIntegerField(default=0)
    owner_notes = models.TextField(blank=True)

    rating_avg = models.FloatField(default=0)
    rating_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__first_name"]

    def __str__(self):
        return self.public_name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(f"{self.user.first_name}-{self.user.last_name[:1]}") or "coach"
            slug, n = base, 2
            while CoachProfile.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, n = f"{base}-{n}", n + 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("coaches:profile", args=[self.url_key])

    # ----- display helpers -----
    @property
    def public_name(self):
        return self.user.public_name

    @property
    def first_name(self):
        return self.user.first_name

    @property
    def initials(self):
        return (self.user.first_name[:1] + self.user.last_name[:1]).upper()

    @property
    def highlight_list(self):
        return [h.strip(" -•\t") for h in self.highlights.splitlines() if h.strip()][:5]

    @property
    def level_list(self):
        return [x for x in self.levels.split(",") if x]

    @property
    def specialty_list(self):
        return [x for x in self.specialties.split(",") if x]

    @property
    def level_labels(self):
        d = dict(LEVEL_CHOICES)
        return [d.get(x, x) for x in self.level_list]

    @property
    def specialty_labels(self):
        d = dict(SPECIALTY_CHOICES)
        return [d.get(x, x) for x in self.specialty_list]

    @property
    def ages_label(self):
        return f"U{self.age_min} to U{self.age_max}"

    # ----- pricing -----
    def price_for(self, session_type, length):
        prefix = "sibling_price" if session_type == "sibling" else "price"
        if session_type == "sibling" and not self.offers_sibling:
            return None
        if session_type != "sibling" and not self.offers_one_on_one:
            return None
        return getattr(self, f"{prefix}_{int(length)}", None)

    def lengths_for(self, session_type):
        return [n for n in LENGTHS if self.price_for(session_type, n)]

    @property
    def session_types(self):
        out = []
        if self.offers_one_on_one and self.price_60:
            out.append(("one_on_one", "1-on-1"))
        if self.offers_sibling and self.sibling_price_60:
            out.append(("sibling", "Sibling pair"))
        return out

    def family_price_for(self, session_type, length):
        """What a family pays for one session, all in (Dec 6: built from the player's rate)."""
        from bookings.pricing import family_price
        rate = self.price_for(session_type, length)
        return family_price(rate) if rate else None

    @property
    def price_from(self):
        """Lowest all-in price a family can pay for one session (shown in search and on cards)."""
        prices = [self.family_price_for(t, n) for t, _ in self.session_types for n in LENGTHS]
        prices = [p for p in prices if p]
        return min(prices) if prices else None

    @property
    def rate_table(self):
        """The player's own rates (what they receive)."""
        rows = []
        for t, label in self.session_types:
            rows.append({"type": t, "label": label, "prices": [(n, self.price_for(t, n)) for n in LENGTHS]})
        return rows

    @property
    def family_rate_table(self):
        """The all-in prices families see."""
        rows = []
        for t, label in self.session_types:
            rows.append({"type": t, "label": label, "prices": [(n, self.family_price_for(t, n)) for n in LENGTHS]})
        return rows

    # ----- anonymous profiles (F-04, F-13, F-30) -----
    @property
    def is_anonymous(self):
        """Current players without written school clearance appear credential-only: no name, photo or school."""
        return not self.athlete.is_named

    @property
    def url_key(self):
        return f"p-{self.athlete.public_ref}" if self.is_anonymous else self.slug

    @property
    def call_name(self):
        """How public pages refer to the player in a sentence: their first name, or "this coach" when anonymous."""
        return "this coach" if self.is_anonymous else self.first_name

    @property
    def school_line(self):
        """The school, or the conference only for anonymous profiles."""
        return (self.athlete.conference or "college soccer") if self.is_anonymous else self.university

    @property
    def listing_name(self):
        return self.athlete.credential_line if self.is_anonymous else self.public_name

    @property
    def athlete(self):
        from compliance.services import athlete_for
        return athlete_for(self.user)

    def sync_packs(self):
        """Keep the formula packs in step with the 60-minute 1-on-1 rate and Settings (Dec 6, F-19)."""
        from bookings.pricing import pack_specs
        from core.models import SiteSettings

        site = SiteSettings.get()
        specs = {sp.kind: sp for sp in pack_specs(self.price_60, site)} if self.offers_one_on_one and self.price_60 else {}
        existing = {o.kind: o for o in self.package_offers.filter(kind__in=[PackageOffer.Kind.SMALL, PackageOffer.Kind.TOP])}
        for kind, sp in specs.items():
            o = existing.get(kind) or PackageOffer(coach=self, kind=kind, session_type="one_on_one", length_minutes=60)
            o.sessions, o.total_price_cents, o.player_share_cents = sp.sessions, sp.total_cents, sp.player_share_cents
            o.expiry_days = site.package_default_expiry_days
            o.is_active = not o.switched_off
            o.save()
        for kind, o in existing.items():
            if kind not in specs and o.is_active:
                o.is_active = False
                o.save(update_fields=["is_active"])
        self.package_offers.filter(kind=PackageOffer.Kind.CUSTOM, is_active=True).update(is_active=False)

    # ----- trust and search eligibility (F-12, F-13) -----
    @property
    def bg_in_date(self):
        return self.bg_status == self.BGStatus.CLEAR and bool(self.bg_expires_on) and self.bg_expires_on >= timezone.localdate()

    @property
    def is_verified(self):
        """Dec 6 (F-12): the player's screening record is complete and current."""
        return self.athlete.screening_complete

    @property
    def is_public(self):
        return (
            self.status == self.Status.APPROVED
            and self.athlete.can_list("training")
            and self.user.is_active
            and not self.user.is_suspended
        )

    @cached_property
    def missing_profile_fields(self):
        """Required F-04 fields still empty. A coach cannot submit while any are missing."""
        missing = []
        checks = [
            ("Profile photo", bool(self.photo)),
            ("University", bool(self.university)),
            ("Men's or women's team", bool(self.team)),
            ("Class year", bool(self.class_year)),
            ("Position", bool(self.position)),
            ("Roster link", bool(self.roster_url)),
            ("Bio of 50 to 500 characters", 50 <= len(self.bio.strip()) <= 500),
            ("Ages coached", bool(self.age_min and self.age_max)),
            ("Levels coached", bool(self.level_list)),
            ("At least one session type with a 60-minute price", bool(self.session_types)),
            ("Home ZIP code", bool(self.home_zip)),
            ("At least one field or park", self.fields.exists()),
            ("Weekly availability", self.availability_rules.exists()),
        ]
        for label, ok in checks:
            if not ok:
                missing.append(label)
        return missing

    def application_checklist(self):
        """F-13 application steps with who is responsible for each."""
        from core.models import LegalDocument  # local import avoids a cycle

        agreement = LegalDocument.objects.filter(slug="coach-agreement").first()
        agreed = bool(
            agreement
            and self.user.legal_acceptances.filter(document_slug="coach-agreement", version=agreement.version).exists()
        )
        compliance_ok = (
            self.confirms_18_plus
            and (self.school_approval_attested or bool(self.school_approval_file))
            and self.on_f1_visa is False
            and self.no_facilities_attested
        )
        return [
            {"key": "profile", "label": "Complete your profile, rates, fields and availability", "done": not self.missing_profile_fields, "who": "you", "url": "coaches:edit_profile"},
            {"key": "payouts", "label": "Connect your Stripe account (families pay you directly)", "done": self.athlete.can_take_payments, "who": "you", "url": "coaches:payouts"},
            {"key": "compliance", "label": "Confirm age, school approval and visa status", "done": compliance_ok, "who": "you", "url": "coaches:compliance"},
            {"key": "agreement", "label": "Sign the independent contractor agreement", "done": agreed, "who": "you", "url": "coaches:compliance"},
            {"key": "training", "label": "Upload your abuse-prevention training certificate", "done": bool(self.safesport_certificate) or bool(self.safesport_completed_on), "who": "you", "url": "coaches:compliance"},
            {"key": "background", "label": "Background check (we email you a link)", "done": self.bg_in_date, "who": "ConnectMyCoach", "url": None},
            {"key": "roster", "label": "Roster and photo ID check", "done": self.roster_verified and self.id_verified, "who": "ConnectMyCoach", "url": None},
        ]

    @property
    def can_submit(self):
        return self.user.email_verified and all(i["done"] for i in self.application_checklist() if i["who"] == "you")

    @property
    def can_be_approved(self):
        return all(i["done"] for i in self.application_checklist()) and self.on_f1_visa is False and self.athlete.can_take_payments


class Field(models.Model):
    """A park or field where a coach trains (F-04: up to 5)."""

    coach = models.ForeignKey(CoachProfile, on_delete=models.CASCADE, related_name="fields")
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=2, blank=True)
    zip_code = models.CharField("ZIP code", max_length=10)
    county = models.CharField(max_length=80, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.name}, {self.city}" if self.city else self.name

    @property
    def point(self):
        return (self.lat, self.lng) if self.lat is not None else None


class AvailabilityRule(models.Model):
    WEEKDAYS = [(0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"), (4, "Friday"), (5, "Saturday"), (6, "Sunday")]

    coach = models.ForeignKey(CoachProfile, on_delete=models.CASCADE, related_name="availability_rules")
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start_time = models.TimeField()
    end_time = models.TimeField()

    class Meta:
        ordering = ["weekday", "start_time"]

    def __str__(self):
        return f"{self.get_weekday_display()} {self.start_time:%-I:%M %p} to {self.end_time:%-I:%M %p}"


class BlockedDate(models.Model):
    coach = models.ForeignKey(CoachProfile, on_delete=models.CASCADE, related_name="blocked_dates")
    date = models.DateField()
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["date"]
        unique_together = [("coach", "date")]


class CalendarBusy(models.Model):
    """Busy times read from the coach's Google Calendar (free/busy only, never event titles)."""

    coach = models.ForeignKey(CoachProfile, on_delete=models.CASCADE, related_name="busy_blocks")
    start = models.DateTimeField()
    end = models.DateTimeField()
    source = models.CharField(max_length=20, default="google")

    class Meta:
        ordering = ["start"]


class PackageOffer(models.Model):
    """A session pack (F-19). Since Dec 6 packs are built by formula from the player's rate (`bookings.pricing`):
    a small pack and the fixed-price top package. The player can switch each one off but doesn't set its price."""

    class Kind(models.TextChoices):
        SMALL = "small", "Small pack"
        TOP = "top", "Top package"
        CUSTOM = "custom", "Custom pack (before Dec 6)"

    coach = models.ForeignKey(CoachProfile, on_delete=models.CASCADE, related_name="package_offers")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CUSTOM)
    sessions = models.PositiveSmallIntegerField()
    session_type = models.CharField(max_length=12, choices=[("one_on_one", "1-on-1"), ("sibling", "Sibling pair")], default="one_on_one")
    length_minutes = models.PositiveSmallIntegerField(choices=[(n, f"{n} minutes") for n in LENGTHS], default=60)
    total_price_cents = models.PositiveIntegerField(help_text="What the family pays for the pack, all in")
    player_share_cents = models.PositiveIntegerField(default=0, help_text="Sessions x the player's package rate")
    expiry_days = models.PositiveSmallIntegerField(default=90)
    is_active = models.BooleanField(default=True)
    switched_off = models.BooleanField(default=False, help_text="The player turned this pack off")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["session_type", "length_minutes", "sessions"]

    def __str__(self):
        return f"{self.sessions} x {self.length_minutes} min"

    @property
    def per_session_cents(self):
        return self.total_price_cents // self.sessions

    @property
    def single_price_cents(self):
        """The family's single-session price for the same kind of session."""
        from bookings.pricing import family_price
        rate = self.coach.price_for(self.session_type, self.length_minutes)
        return family_price(rate) if rate else 0

    @property
    def per_session_player_cents(self):
        return self.player_share_cents // self.sessions if self.sessions else 0

    @property
    def saving_cents(self):
        return max(self.single_price_cents * self.sessions - self.total_price_cents, 0)

    @property
    def discount_pct(self):
        full = self.single_price_cents * self.sessions
        return round(100 * self.saving_cents / full) if full else 0
