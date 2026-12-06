"""Mentorship marketplace: mentors, their packages and availability, bookings, footage, feedback and reviews.

Money is always in cents and always computed on the server (see `pricing.py`). Every money
movement is also written to the shared `bookings.PaymentTransaction` ledger.
"""
import secrets

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from coaches.models import private_storage
from core.timezones import DEFAULT_TZ, TIMEZONE_CHOICES, short_label

DIVISIONS = [
    ("ncaa_d1", "NCAA Division I"),
    ("ncaa_d2", "NCAA Division II"),
    ("ncaa_d3", "NCAA Division III"),
    ("naia", "NAIA"),
    ("juco", "JUCO (NJCAA)"),
    ("pro", "Professional"),
    ("other", "Other"),
]
DIVISION_SHORT = {"ncaa_d1": "D1", "ncaa_d2": "D2", "ncaa_d3": "D3", "naia": "NAIA", "juco": "JUCO", "pro": "Pro", "other": ""}

POSITIONS = [
    ("GK", "Goalkeeper"),
    ("CB", "Center back"),
    ("FB", "Full back / wing back"),
    ("DM", "Defensive midfielder"),
    ("CM", "Center midfielder"),
    ("AM", "Attacking midfielder"),
    ("W", "Winger"),
    ("ST", "Forward / striker"),
]


class MentorshipCategory(models.Model):
    """A service area mentors can offer (A–F in the brief). Editable in Owner > Mentorship > Categories."""

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    tagline = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    topics = models.TextField(blank=True, help_text="What mentors can cover, one per line.")
    disclaimer = models.TextField(blank=True, help_text="Shown wherever this service is sold.")
    icon = models.CharField(max_length=20, blank=True)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]
        verbose_name_plural = "mentorship categories"

    def __str__(self):
        return self.name

    @property
    def topic_list(self):
        return [t.strip() for t in self.topics.splitlines() if t.strip()]


def _new_slug():
    return secrets.token_hex(3)


class MentorProfile(models.Model):
    """A mentor. One per account; an approved coach can also be a mentor."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        SUSPENDED = "suspended", "Suspended"

    class PlayingStatus(models.TextChoices):
        CURRENT = "current", "Current college player"
        FORMER = "former", "Former college player"
        MENTOR = "mentor", "Experienced mentor"

    class BookingMode(models.TextChoices):
        INSTANT = "instant", "Instant booking: paid bookings are confirmed right away"
        REQUEST = "request", "Approve each request: the card is held until I accept"

    class CancellationPolicy(models.TextChoices):
        FLEXIBLE = "flexible", "Flexible: full refund up to 12 hours before"
        STANDARD = "standard", "Standard: full refund up to 24 hours before"
        FIRM = "firm", "Firm: full refund up to 48 hours before, 50% up to 24 hours before"

    class BackgroundCheck(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        PENDING = "pending", "In progress"
        CLEAR = "clear", "Clear"
        CONSIDER = "consider", "Needs review"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mentor")
    slug = models.SlugField(max_length=80, unique=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    status_reason = models.TextField(blank=True, help_text="Shown to the mentor when an application is rejected or suspended.")
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    # Public profile
    photo = models.ImageField("Profile picture", upload_to="mentors/", blank=True)
    headline = models.CharField(max_length=120, blank=True, help_text="One line under your name, e.g. 'D1 center midfielder · recruiting and film'.")
    college = models.CharField("Current or former college", max_length=120)
    division = models.CharField("College division", max_length=10, choices=DIVISIONS)
    playing_status = models.CharField(max_length=10, choices=PlayingStatus.choices, default=PlayingStatus.CURRENT)
    team = models.CharField("Current or previous team", max_length=120)
    position = models.CharField(max_length=3, choices=POSITIONS)
    grad_year = models.PositiveSmallIntegerField(
        "Graduation year", validators=[MinValueValidator(1970), MaxValueValidator(2040)]
    )
    years_playing = models.PositiveSmallIntegerField(
        "Years of playing experience", default=10, validators=[MinValueValidator(0), MaxValueValidator(60)]
    )
    playing_experience = models.TextField(blank=True, help_text="Clubs, academies, college seasons, honours: one per line.")
    achievements = models.TextField("Personal soccer achievements", blank=True, help_text="One per line.")
    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=40, blank=True)
    bio = models.TextField("Short biography")
    categories = models.ManyToManyField(MentorshipCategory, related_name="mentors", verbose_name="Areas of expertise")
    specialties = models.CharField("Other specialties", max_length=255, blank=True, help_text="Comma separated, e.g. 'first touch, goalkeeper distribution'.")

    # Private (owner only)
    roster_url = models.URLField("Roster or stats page", blank=True, help_text="Used only to verify you. Never shown publicly.")
    credentials_verified = models.BooleanField(default=False)
    credentials_verified_at = models.DateTimeField(null=True, blank=True)
    owner_note = models.TextField(blank=True)
    bg_status = models.CharField("Background check", max_length=12, choices=BackgroundCheck.choices, default=BackgroundCheck.NOT_STARTED)
    bg_completed_on = models.DateField(null=True, blank=True)
    featured = models.BooleanField(default=False)

    # Booking settings
    timezone = models.CharField("Your time zone", max_length=40, choices=TIMEZONE_CHOICES, default=DEFAULT_TZ)
    booking_mode = models.CharField(max_length=10, choices=BookingMode.choices, default=BookingMode.INSTANT)
    min_notice_hours = models.PositiveSmallIntegerField(
        "Minimum notice (hours)", default=24, validators=[MinValueValidator(1), MaxValueValidator(336)]
    )
    buffer_minutes = models.PositiveSmallIntegerField(
        "Break between sessions (minutes)", default=15, validators=[MaxValueValidator(120)]
    )
    cancellation_policy = models.CharField(max_length=10, choices=CancellationPolicy.choices, default=CancellationPolicy.STANDARD)
    meeting_link = models.URLField(
        "Your personal video meeting link", blank=True,
        help_text="Your Zoom or Google Meet room. Only players with a confirmed booking can see it.",
    )

    # Payouts (Stripe Connect Express account in production)
    stripe_account_id = models.CharField(max_length=64, blank=True)
    payouts_enabled = models.BooleanField(default=False)

    # Kept up to date by services.refresh_stats()
    rating_avg = models.DecimalField(max_digits=3, decimal_places=2, null=True, blank=True)
    rating_count = models.PositiveIntegerField(default=0)
    sessions_completed = models.PositiveIntegerField(default=0)
    min_price_cents = models.PositiveIntegerField(null=True, blank=True)
    profile_views = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-featured", "-rating_avg", "id"]
        indexes = [models.Index(fields=["status", "division"]), models.Index(fields=["status", "min_price_cents"])]

    def __str__(self):
        return self.display_name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.user.get_full_name()) or "mentor"
            self.slug = f"{base[:60]}-{_new_slug()}"
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("mentorship:profile", args=[self.slug])

    @property
    def display_name(self):
        return self.user.get_full_name() or self.user.public_name

    @property
    def first_name(self):
        return self.user.first_name

    @property
    def is_public(self):
        return self.status == self.Status.APPROVED and self.user.is_active and not self.user.deleted_at

    @property
    def division_short(self):
        return DIVISION_SHORT.get(self.division, "")

    @property
    def location(self):
        return ", ".join(p for p in [self.city, self.state] if p)

    @property
    def achievement_list(self):
        return [a.strip() for a in self.achievements.splitlines() if a.strip()]

    @property
    def experience_list(self):
        return [a.strip() for a in self.playing_experience.splitlines() if a.strip()]

    @property
    def specialty_list(self):
        return [a.strip() for a in self.specialties.split(",") if a.strip()]

    @property
    def tz_label(self):
        return short_label(self.timezone)

    @property
    def initials(self):
        return ((self.user.first_name[:1] + self.user.last_name[:1]) or "M").upper()

    @property
    def can_be_paid(self):
        return bool(self.payouts_enabled and self.stripe_account_id)

    @property
    def free_cancel_hours(self):
        return {"flexible": 12, "standard": 24, "firm": 48}[self.cancellation_policy]


class MentorCredential(models.Model):
    """Proof of playing history uploaded with an application. Private: owners only."""

    class Kind(models.TextChoices):
        ROSTER = "roster", "Roster or stats page"
        LETTER = "letter", "Letter from a coach or club"
        ID = "id", "Student or photo ID"
        CERT = "cert", "Coaching or safety certificate"
        OTHER = "other", "Other"

    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="credentials")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    title = models.CharField(max_length=120)
    file = models.FileField(storage=private_storage, upload_to="mentor_credentials/", blank=True)
    url = models.URLField(blank=True)
    verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    verified_at = models.DateTimeField(null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]

    def __str__(self):
        return self.title


class MentorPackage(models.Model):
    """Something a mentor sells: a 30 or 60 minute live session, or a specialized package (live or async)."""

    class Kind(models.TextChoices):
        LIVE_30 = "live_30", "30-Minute Mentorship Session"
        LIVE_60 = "live_60", "60-Minute Mentorship Session"
        SPECIALIZED = "specialized", "Specialized package"

    class Format(models.TextChoices):
        LIVE = "live", "Live video session"
        ASYNC = "async", "Video or written review (no meeting)"

    DURATIONS = [(30, "30 minutes"), (45, "45 minutes"), (60, "60 minutes"), (90, "90 minutes")]

    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="packages")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.SPECIALIZED)
    title = models.CharField(max_length=100)
    category = models.ForeignKey(MentorshipCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="packages",
                                 verbose_name="Service category")
    description = models.TextField()
    deliverables = models.TextField(blank=True, help_text="What the player gets, one per line.")
    format = models.CharField(max_length=6, choices=Format.choices, default=Format.LIVE)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True, choices=DURATIONS)
    turnaround_days = models.PositiveSmallIntegerField(
        "Turnaround (days)", null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(30)],
        help_text="For reviews: how many days after the footage arrives you will deliver.",
    )
    accepts_footage = models.BooleanField("Player sends footage", default=False)
    price_cents = models.PositiveIntegerField()
    is_active = models.BooleanField("Available to book", default=True)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "price_cents", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(price_cents__gt=0), name="mentor_package_price_positive"),
            models.CheckConstraint(
                condition=Q(format="async", turnaround_days__isnull=False) | Q(format="live", duration_minutes__isnull=False),
                name="mentor_package_format_fields",
            ),
            models.UniqueConstraint(fields=["mentor", "kind"], condition=~Q(kind="specialized"), name="mentor_one_core_session_each"),
        ]

    def __str__(self):
        return f"{self.title} ({self.mentor})"

    @property
    def is_live(self):
        return self.format == self.Format.LIVE

    @property
    def deliverable_list(self):
        return [d.strip() for d in self.deliverables.splitlines() if d.strip()]

    @property
    def length_label(self):
        if self.is_live:
            return f"{self.duration_minutes} min live"
        return f"{self.turnaround_days}-day turnaround"


class MentorAvailabilityRule(models.Model):
    """A weekly window, in the mentor's own time zone."""

    WEEKDAYS = [(0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"), (4, "Friday"), (5, "Saturday"), (6, "Sunday")]
    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="availability_rules")
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start_time = models.TimeField()
    end_time = models.TimeField()

    class Meta:
        ordering = ["weekday", "start_time"]
        constraints = [models.CheckConstraint(condition=Q(end_time__gt=F("start_time")), name="mentor_rule_end_after_start")]


class MentorBlockedDate(models.Model):
    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="blocked_dates")
    date = models.DateField()
    reason = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["date"]
        constraints = [models.UniqueConstraint(fields=["mentor", "date"], name="mentor_blocked_date_unique")]


def _reference():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "M-" + "".join(secrets.choice(alphabet) for _ in range(6))


class MentorshipBooking(models.Model):
    """One purchase of one package. Live sessions have a start and end; reviews have a due date."""

    class Status(models.TextChoices):
        PENDING_PAYMENT = "pending_payment", "Waiting for payment"
        PAYMENT_FAILED = "payment_failed", "Payment failed"
        REQUESTED = "requested", "Waiting for mentor"
        CONFIRMED = "confirmed", "Confirmed"
        SUBMITTED = "submitted", "Footage submitted"
        IN_REVIEW = "in_review", "In review"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        DECLINED = "declined", "Declined"
        EXPIRED = "expired", "Expired"
        REFUNDED = "refunded", "Refunded"

    class PaymentStatus(models.TextChoices):
        UNPAID = "unpaid", "Not paid"
        AUTHORIZED = "authorized", "Card held"
        PAID = "paid", "Paid"
        PARTIALLY_REFUNDED = "partially_refunded", "Partly refunded"
        REFUNDED = "refunded", "Refunded"
        VOIDED = "voided", "Hold released"
        FAILED = "failed", "Failed"

    class PayoutStatus(models.TextChoices):
        NOT_DUE = "not_due", "Not due yet"
        PENDING = "pending", "Pending"
        ON_HOLD = "on_hold", "On hold (dispute)"
        PAID = "paid", "Paid out"
        NONE = "none", "Nothing to pay"

    class DisputeStatus(models.TextChoices):
        NONE = "", "None"
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Resolved"

    class CancelKind(models.TextChoices):
        FAMILY = "family", "Cancelled by the family"
        MENTOR = "mentor", "Cancelled by the mentor"
        OWNER = "owner", "Cancelled by ConnectMyCoach"

    # Statuses that keep a time slot taken
    HOLDS_SLOT = ["pending_payment", "requested", "confirmed"]
    ACTIVE = ["requested", "confirmed", "submitted", "in_review"]
    PAID_STATES = ["paid", "partially_refunded"]

    reference = models.CharField(max_length=10, unique=True, default=_reference, editable=False)
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.PROTECT, related_name="mentorship_bookings")
    player = models.ForeignKey("accounts.Player", on_delete=models.PROTECT, related_name="mentorship_bookings")
    booked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    mentor = models.ForeignKey(MentorProfile, on_delete=models.PROTECT, related_name="bookings")
    package = models.ForeignKey(MentorPackage, on_delete=models.PROTECT, related_name="bookings")

    # Snapshot of the package at the time of booking
    title = models.CharField(max_length=100)
    category = models.ForeignKey(MentorshipCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="bookings")
    format = models.CharField(max_length=6, choices=MentorPackage.Format.choices)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    turnaround_days = models.PositiveSmallIntegerField(null=True, blank=True)
    start = models.DateTimeField(null=True, blank=True, db_index=True)
    end = models.DateTimeField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    customer_timezone = models.CharField(max_length=40, default=DEFAULT_TZ)
    goals = models.TextField("What would you like to work on?", blank=True)
    questions = models.TextField("Questions for your mentor", blank=True)

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING_PAYMENT, db_index=True)

    # Money (cents). Computed on the server from the package and the commission in force at booking time.
    price_cents = models.PositiveIntegerField()
    commission_pct = models.DecimalField(max_digits=4, decimal_places=2)
    commission_cents = models.PositiveIntegerField()
    mentor_earnings_cents = models.PositiveIntegerField()
    processing_fee_cents = models.PositiveIntegerField(default=0)
    refunded_cents = models.PositiveIntegerField(default=0)
    commission_refunded_cents = models.PositiveIntegerField(default=0)
    mentor_refunded_cents = models.PositiveIntegerField(default=0)

    payment_status = models.CharField(max_length=20, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID)
    payment_ref = models.CharField(max_length=64, blank=True)
    payment_expires_at = models.DateTimeField(null=True, blank=True)
    card_last4 = models.CharField(max_length=4, blank=True)
    card_brand = models.CharField(max_length=20, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    payout_status = models.CharField(max_length=10, choices=PayoutStatus.choices, default=PayoutStatus.NOT_DUE)
    payout_hold_until = models.DateTimeField(null=True, blank=True)
    payout_ref = models.CharField(max_length=64, blank=True)
    paid_out_cents = models.PositiveIntegerField(default=0)
    paid_out_at = models.DateTimeField(null=True, blank=True)
    payout_reversed_cents = models.PositiveIntegerField(default=0)

    meeting_provider = models.CharField(max_length=20, blank=True)
    meeting_url = models.URLField(max_length=500, blank=True)
    meeting_ref = models.CharField(max_length=120, blank=True)

    request_expires_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancel_kind = models.CharField(max_length=10, choices=CancelKind.choices, blank=True)
    cancel_reason = models.TextField(blank=True)
    reminder_sent = models.BooleanField(default=False)

    dispute_status = models.CharField(max_length=10, choices=DisputeStatus.choices, blank=True, default="")
    dispute_reason = models.TextField(blank=True)
    dispute_opened_at = models.DateTimeField(null=True, blank=True)
    dispute_resolved_at = models.DateTimeField(null=True, blank=True)
    dispute_resolution = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["mentor", "status", "start"]),
            models.Index(fields=["family", "status"]),
            models.Index(fields=["payout_status", "payout_hold_until"]),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(price_cents__gt=0), name="mb_price_positive"),
            models.CheckConstraint(condition=Q(price_cents=F("commission_cents") + F("mentor_earnings_cents")), name="mb_split_adds_up"),
            models.CheckConstraint(condition=Q(refunded_cents__lte=F("price_cents")), name="mb_refund_not_above_price"),
            models.CheckConstraint(
                condition=Q(refunded_cents=F("commission_refunded_cents") + F("mentor_refunded_cents")), name="mb_refund_split_adds_up"
            ),
            models.CheckConstraint(condition=Q(format="async") | Q(start__isnull=False, end__isnull=False), name="mb_live_has_time"),
            models.CheckConstraint(condition=Q(commission_pct__gte=0) & Q(commission_pct__lte=100), name="mb_commission_pct_range"),
        ]

    def __str__(self):
        return f"{self.reference} {self.title}"

    def get_absolute_url(self):
        return reverse("mentorship:booking", args=[self.reference])

    @property
    def is_live(self):
        return self.format == MentorPackage.Format.LIVE

    @property
    def is_paid(self):
        return self.payment_status in self.PAID_STATES

    @property
    def status_tone(self):
        """Badge colour for the status: ok, warn, bad or muted."""
        if self.has_open_dispute:
            return "bad"
        return {
            "requested": "warn", "pending_payment": "warn", "submitted": "warn", "in_review": "warn",
            "confirmed": "ok", "completed": "ok", "payment_failed": "bad",
        }.get(self.status, "muted")

    @property
    def net_price_cents(self):
        return self.price_cents - self.refunded_cents

    @property
    def mentor_net_cents(self):
        """What the mentor is owed for this booking after refunds."""
        return self.mentor_earnings_cents - self.mentor_refunded_cents

    @property
    def platform_net_cents(self):
        """Commission kept after refunds, less the card processing cost the platform pays."""
        return self.commission_cents - self.commission_refunded_cents - self.processing_fee_cents

    @property
    def is_upcoming(self):
        return self.is_live and self.status in ("requested", "confirmed") and self.end and self.end > timezone.now()

    @property
    def meeting_is_open(self):
        """Participants can see the meeting link while the booking is confirmed."""
        return self.is_live and self.status == self.Status.CONFIRMED

    @property
    def has_open_dispute(self):
        return self.dispute_status == self.DisputeStatus.OPEN

    @property
    def transaction_state(self):
        """Owner reporting bucket: completed, pending, refunded or disputed."""
        if self.has_open_dispute:
            return "disputed"
        if self.payment_status == self.PaymentStatus.REFUNDED or self.status == self.Status.REFUNDED:
            return "refunded"
        if self.status == self.Status.COMPLETED:
            return "completed"
        if self.status in (self.Status.PAYMENT_FAILED, self.Status.DECLINED, self.Status.EXPIRED, self.Status.CANCELLED):
            return "closed" if not self.is_paid else "refunded"
        return "pending"


class BookingEvent(models.Model):
    """The history of a booking: who did what, when. Doubles as the audit trail behind every money movement."""

    booking = models.ForeignKey(MentorshipBooking, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=30)
    message = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class VideoSubmission(models.Model):
    """Footage or a question a family sends for one booking. Visible only to that family, that mentor and owners."""

    class Kind(models.TextChoices):
        GAME = "game", "Game footage"
        HIGHLIGHT = "highlight", "Highlight video"
        TRAINING = "training", "Training footage"
        CLIP = "clip", "Specific clips"

    booking = models.ForeignKey(MentorshipBooking, on_delete=models.CASCADE, related_name="submissions")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.GAME)
    title = models.CharField(max_length=120)
    notes = models.TextField("What should the mentor look for?", blank=True)
    file = models.FileField(storage=private_storage, upload_to="mentorship_footage/%Y/%m/", blank=True)
    link_url = models.URLField("Private video link", max_length=500, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    content_type = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(condition=~Q(file="") | ~Q(link_url=""), name="submission_has_file_or_link"),
        ]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("mentorship:submission_file", args=[self.pk])


class MentorFeedback(models.Model):
    """What the mentor delivers: a written breakdown, timestamps, recommendations and an optional file."""

    booking = models.OneToOneField(MentorshipBooking, on_delete=models.CASCADE, related_name="feedback")
    summary = models.TextField("Overall feedback")
    strengths = models.TextField(blank=True)
    improvements = models.TextField("Areas to improve", blank=True)
    timestamps = models.TextField(blank=True, help_text="One per line: 12:30 Good scan before receiving")
    recommendations = models.TextField(blank=True, help_text="One per line. Players can save these to their development plan.")
    media_url = models.URLField("Video or audio breakdown link", max_length=500, blank=True)
    attachment = models.FileField("Breakdown file", storage=private_storage, upload_to="mentorship_feedback/%Y/%m/", blank=True)
    attachment_name = models.CharField(max_length=160, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def timestamp_list(self):
        out = []
        for line in self.timestamps.splitlines():
            line = line.strip()
            if not line:
                continue
            head, _, rest = line.partition(" ")
            if head.replace(":", "").isdigit() and ":" in head:
                out.append((head, rest.strip(" -–—")))
            else:
                out.append(("", line))
        return out

    @property
    def recommendation_list(self):
        return [r.strip() for r in self.recommendations.splitlines() if r.strip()]


class DevelopmentGoal(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "In progress"
        ACHIEVED = "achieved", "Achieved"

    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="development_goals")
    player = models.ForeignKey("accounts.Player", null=True, blank=True, on_delete=models.CASCADE, related_name="development_goals")
    title = models.CharField(max_length=160)
    detail = models.TextField(blank=True)
    target_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "target_date", "-created_at"]


class ActionItem(models.Model):
    """A saved mentor recommendation or a to-do in the player's development plan."""

    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="action_items")
    player = models.ForeignKey("accounts.Player", null=True, blank=True, on_delete=models.CASCADE, related_name="action_items")
    booking = models.ForeignKey(MentorshipBooking, null=True, blank=True, on_delete=models.SET_NULL, related_name="action_items")
    goal = models.ForeignKey(DevelopmentGoal, null=True, blank=True, on_delete=models.SET_NULL, related_name="action_items")
    text = models.CharField(max_length=300)
    from_mentor = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["done_at", "-created_at"]


class MentorReview(models.Model):
    booking = models.OneToOneField(MentorshipBooking, on_delete=models.PROTECT, related_name="review")
    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="reviews")
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="mentor_reviews")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    communication = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    advice_quality = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    value = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    text = models.TextField()
    reply = models.TextField(blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    is_hidden = models.BooleanField(default=False)
    hidden_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(rating__gte=1, rating__lte=5), name="mentor_review_rating_range"),
            models.CheckConstraint(
                condition=(Q(communication__isnull=True) | Q(communication__gte=1, communication__lte=5))
                & (Q(advice_quality__isnull=True) | Q(advice_quality__gte=1, advice_quality__lte=5))
                & (Q(value__isnull=True) | Q(value__gte=1, value__lte=5)),
                name="mentor_review_subratings_range",
            ),
        ]

    @property
    def reviewer_label(self):
        u = self.family.user
        return f"{u.first_name} {u.last_name[:1]}." if u.last_name else u.first_name


class FavoriteMentor(models.Model):
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="favorite_mentors")
    mentor = models.ForeignKey(MentorProfile, on_delete=models.CASCADE, related_name="favorited_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["family", "mentor"], name="favorite_mentor_unique")]
