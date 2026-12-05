from django.conf import settings
from django.db import models


class SiteSettings(models.Model):
    """Owner-editable settings (F-10 Settings) and home page copy (F-03). A single row."""

    class FeeMode(models.TextChoices):
        ON_TOP = "on_top", "Added on top of the coach's rate (family pays the fee)"
        FROM_COACH = "from_coach", "Taken out of the coach's rate (coach pays the fee)"
        SPLIT = "split", "Split 50/50 between family and coach"

    platform_fee_pct = models.DecimalField("Platform fee (%)", max_digits=5, decimal_places=2, default=20)
    fee_mode = models.CharField(max_length=20, choices=FeeMode.choices, default=FeeMode.ON_TOP)
    min_rate_dollars = models.PositiveIntegerField("Lowest hourly rate a coach may set ($)", null=True, blank=True)
    max_rate_dollars = models.PositiveIntegerField("Highest hourly rate a coach may set ($)", null=True, blank=True)

    free_cancel_hours = models.PositiveIntegerField("Free cancellation window (hours before)", default=24)
    request_expiry_hours = models.PositiveIntegerField("Hours a coach has to accept a request", default=12)
    default_min_notice_hours = models.PositiveIntegerField("Default minimum notice (hours)", default=24)
    default_buffer_minutes = models.PositiveIntegerField("Default buffer between sessions (minutes)", default=30)
    auto_complete_hours = models.PositiveIntegerField("Auto-complete sessions after (hours)", default=48)
    issue_window_hours = models.PositiveIntegerField("Family can report an issue for (hours)", default=48)
    review_window_days = models.PositiveIntegerField("Families can review for (days)", default=14)
    coach_cancel_flag_count = models.PositiveIntegerField("Flag coaches after this many cancellations in 90 days", default=2)

    package_sizes = models.CharField("Allowed package sizes", max_length=50, default="4,8,12")
    package_default_expiry_days = models.PositiveIntegerField("Package expiry (days)", default=90)
    package_max_discount_pct = models.PositiveIntegerField("Largest package discount allowed (%)", default=25)

    service_area_prefixes = models.TextField(
        "Service area ZIP prefixes",
        default="200,201,202,203,204,205,206,207,208,209,210,211,212,214,217,220,221,222,223",
        help_text="Comma-separated ZIP prefixes the site serves (DMV by default).",
    )

    hero_headline = models.CharField(max_length=120, default="Train with D1 soccer players, near you.")
    hero_subhead = models.CharField(
        max_length=240,
        default="Private sessions with verified NCAA Division I players across Northern Virginia, DC and Maryland. Book and pay in minutes.",
    )
    mission_title = models.CharField(max_length=120, default="Our mission")
    mission_text = models.TextField(
        default=(
            "Every young player deserves a role model who has done the work. ConnectMyCoach connects DMV families "
            "with NCAA Division I soccer players for focused, safe, private training, and gives college athletes a "
            "flexible way to give back to the game that shaped them."
        )
    )
    trust_text = models.CharField(
        max_length=200, default="Every coach is background-checked and verified on their university roster."
    )
    contact_email = models.EmailField(default="hello@connectmycoach.example")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "site settings"

    def __str__(self):
        return "Site settings"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def package_size_list(self):
        out = []
        for part in self.package_sizes.split(","):
            part = part.strip()
            if part.isdigit() and int(part) > 1:
                out.append(int(part))
        return sorted(set(out)) or [4, 8, 12]


class Founder(models.Model):
    name = models.CharField(max_length=100)
    role_title = models.CharField(max_length=100, blank=True)
    photo = models.ImageField(upload_to="founders/", blank=True)
    bio = models.TextField()
    soccer_background = models.CharField(max_length=255, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.name


class FAQ(models.Model):
    class Audience(models.TextChoices):
        FAMILY = "family", "Families"
        COACH = "coach", "Coaches"

    question = models.CharField(max_length=255)
    answer = models.TextField()
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.FAMILY)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["audience", "order", "id"]
        verbose_name = "FAQ"

    def __str__(self):
        return self.question


class LegalDocument(models.Model):
    """Policies, agreements and waivers (F-14, F-23). Raising the version makes people accept again."""

    class Kind(models.TextChoices):
        POLICY = "policy", "Policy"
        AGREEMENT = "agreement", "Agreement"
        WAIVER = "waiver", "Player waiver"

    class Audience(models.TextChoices):
        ALL = "all", "Everyone"
        FAMILY = "family", "Families"
        COACH = "coach", "Coaches"

    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.POLICY)
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.ALL)
    requires_acceptance = models.BooleanField(
        default=False, help_text="Must be accepted at sign-up and again whenever the version goes up."
    )
    summary = models.CharField(max_length=255, blank=True)
    body = models.TextField()
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind", "title"]

    def __str__(self):
        return f"{self.title} (v{self.version})"


class AuditLog(models.Model):
    """Every owner action: who, what and when (F-10)."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=80)
    target_type = models.CharField(max_length=40, blank=True)
    target_id = models.CharField(max_length=40, blank=True)
    target_label = models.CharField(max_length=200, blank=True)
    details = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor} {self.action} {self.target_label}"


class ActivityLog(models.Model):
    """Per-account history shown on family and coach records in the owner area."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="activity")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    verb = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Notification(models.Model):
    """Outbox of every email and text the platform sends (F-17)."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        SMS = "sms", "Text"

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        SIMULATED = "simulated", "Recorded (no SMS provider set)"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    channel = models.CharField(max_length=10, choices=Channel.choices)
    to = models.CharField(max_length=254)
    event = models.CharField(max_length=50)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SENT)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class ConcernReport(models.Model):
    """Safety reports and support requests (F-24)."""

    class Category(models.TextChoices):
        SAFETY = "safety", "Safety concern"
        CONDUCT = "conduct", "Inappropriate behavior"
        PAYMENT = "payment", "Payment or refund"
        BOOKING = "booking", "Booking problem"
        OTHER = "other", "Something else"

    class Status(models.TextChoices):
        NEW = "new", "New"
        IN_REVIEW = "in_review", "In review"
        RESOLVED = "resolved", "Resolved"

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reports_filed")
    name = models.CharField(max_length=120)
    email = models.EmailField()
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    description = models.TextField()
    about_coach = models.ForeignKey("coaches.CoachProfile", null=True, blank=True, on_delete=models.SET_NULL, related_name="reports")
    booking = models.ForeignKey("bookings.Booking", null=True, blank=True, on_delete=models.SET_NULL, related_name="reports")
    thread = models.ForeignKey("messaging.Thread", null=True, blank=True, on_delete=models.SET_NULL, related_name="reports")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    owner_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_urgent(self):
        return self.category in (self.Category.SAFETY, self.Category.CONDUCT)
