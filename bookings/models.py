from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

SESSION_TYPES = [("one_on_one", "1-on-1"), ("sibling", "Sibling pair")]


class Booking(models.Model):
    """One training session. Stores coach, family, player, date, time, length, location, price, fee and status (F-06)."""

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        CONFIRMED = "confirmed", "Confirmed"
        COMPLETED = "completed", "Completed"
        NO_SHOW = "no_show", "Family no-show"
        ISSUE = "issue_reported", "Issue reported"
        PAID_OUT = "paid_out", "Completed, coach paid"
        DECLINED = "declined", "Declined"
        EXPIRED = "expired", "Request expired"
        CANCELLED = "cancelled", "Cancelled"
        REFUNDED = "refunded", "Refunded"

    class CancelKind(models.TextChoices):
        FAMILY_EARLY = "family_early", "Family cancelled in time"
        FAMILY_LATE = "family_late", "Family cancelled late"
        COACH = "coach", "Coach cancelled"
        WEATHER = "weather", "Weather or field closed"
        OWNER = "owner", "Cancelled by ConnectMyCoach"
        COACH_SUSPENDED = "coach_suspended", "Coach unavailable"

    # Statuses in which the session occupies the coach's time.
    HOLDS_SLOT = (Status.REQUESTED, Status.CONFIRMED, Status.COMPLETED, Status.NO_SHOW, Status.ISSUE, Status.PAID_OUT)
    UPCOMING = (Status.REQUESTED, Status.CONFIRMED)

    coach = models.ForeignKey("coaches.CoachProfile", on_delete=models.PROTECT, related_name="bookings")
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.PROTECT, related_name="bookings")
    player = models.ForeignKey("accounts.Player", on_delete=models.PROTECT, related_name="bookings")
    second_player = models.ForeignKey("accounts.Player", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    start = models.DateTimeField(db_index=True)
    end = models.DateTimeField()
    session_type = models.CharField(max_length=12, choices=SESSION_TYPES, default="one_on_one")
    length_minutes = models.PositiveSmallIntegerField(default=60)
    field = models.ForeignKey("coaches.Field", null=True, blank=True, on_delete=models.SET_NULL, related_name="bookings")
    location_label = models.CharField(max_length=255)
    note = models.TextField("Note for the coach", blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED, db_index=True)

    # Money, all in cents. Paid as a Stripe direct charge on the player's own account:
    # total = player rate + platform fee + Stripe processing (the receipt's three lines).
    price_cents = models.PositiveIntegerField(help_text="Player's rate for the session (what the player receives)")
    fee_cents = models.PositiveIntegerField(help_text="Platform fee shown on the receipt")
    processing_fee_cents = models.PositiveIntegerField(default=0, help_text="Stripe processing, paid out of the platform's cut")
    application_fee_cents = models.PositiveIntegerField(
        default=0, help_text="Application fee actually taken on the charge (platform fee less any processing credit repaid to the player)")
    total_cents = models.PositiveIntegerField(help_text="What the family pays for the session, all in")
    coach_share_cents = models.PositiveIntegerField(help_text="What the player keeps from this booking after any refunds")
    credit_applied_cents = models.PositiveIntegerField(default=0)
    charged_cents = models.PositiveIntegerField(default=0, help_text="Charged to the card for this booking")
    refunded_cents = models.PositiveIntegerField(default=0)
    payment_ref = models.CharField(max_length=64, blank=True, help_text="Stripe charge or authorization ID")

    package = models.ForeignKey("PackagePurchase", null=True, blank=True, on_delete=models.PROTECT, related_name="bookings")
    package_session_consumed = models.BooleanField(default=False)
    is_first_with_coach = models.BooleanField(default=False, help_text="First session this family booked with this coach (F-15 satisfaction credit)")

    request_expires_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancel_kind = models.CharField(max_length=20, choices=CancelKind.choices, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True)
    issue_window_ends_at = models.DateTimeField(null=True, blank=True, help_text="Families can report a problem until then (F-18)")
    paid_out_at = models.DateTimeField(null=True, blank=True, help_text="Before Dec 6 only: when the old payout transfer was sent")
    payout_ref = models.CharField(max_length=64, blank=True)
    issue_description = models.TextField(blank=True)
    issue_reported_at = models.DateTimeField(null=True, blank=True)
    issue_is_satisfaction_claim = models.BooleanField(default=False)
    reminder_sent = models.BooleanField(default=False)
    gcal_event_id = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start"]
        indexes = [models.Index(fields=["coach", "start"])]

    def __str__(self):
        return f"#{self.pk} {self.coach} with {self.player.first_name} on {timezone.localtime(self.start):%b %-d %-I:%M %p}"

    def get_absolute_url(self):
        return reverse("bookings:detail", args=[self.pk])

    @property
    def is_upcoming(self):
        return self.status in self.UPCOMING and self.end > timezone.now()

    @property
    def has_ended(self):
        return self.end <= timezone.now()

    @property
    def players_label(self):
        names = [self.player.first_name]
        if self.second_player_id:
            names.append(self.second_player.first_name)
        return " and ".join(names)

    @property
    def status_tone(self):
        return {
            "requested": "warn", "confirmed": "ok", "completed": "ok", "paid_out": "ok",
            "issue_reported": "bad", "no_show": "muted", "declined": "muted", "expired": "muted",
            "cancelled": "muted", "refunded": "muted",
        }.get(self.status, "muted")

    @property
    def family_fee_cents(self):
        """Platform fee plus processing: everything in the total that isn't the player's rate."""
        return max(self.total_cents - self.price_cents, 0)

    @property
    def receipt_lines(self):
        """F-06: one total at checkout; receipts and school records itemize these three lines."""
        return [("Player rate", self.price_cents), ("Platform fee", self.fee_cents), ("Stripe processing", self.processing_fee_cents)]

    @property
    def refundable_cents(self):
        return max(self.charged_cents - self.refunded_cents, 0)


class PaymentTransaction(models.Model):
    """Every money movement, matched to a booking or package (F-07)."""

    class Kind(models.TextChoices):
        CHARGE = "charge", "Charge"
        AUTHORIZATION = "authorization", "Card hold"
        VOID = "void", "Hold released"
        REFUND = "refund", "Refund"
        TRANSFER = "transfer", "Payout"
        TRANSFER_REVERSAL = "transfer_reversal", "Payout reversed"
        CREDIT_ISSUED = "credit_issued", "Credit issued"
        CREDIT_USED = "credit_used", "Credit used"
        PROCESSING_CREDIT = "processing_credit", "Processing owed to player"
        PLATFORM_PAYMENT = "platform_payment", "Paid by the platform"
        SCREENING_FEE = "screening_fee", "Screening fee"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    booking = models.ForeignKey(Booking, null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    package = models.ForeignKey("PackagePurchase", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    family = models.ForeignKey("accounts.FamilyProfile", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    coach = models.ForeignKey("coaches.CoachProfile", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    mentorship_booking = models.ForeignKey(
        "mentorship.MentorshipBooking", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions"
    )
    mentor = models.ForeignKey("mentorship.MentorProfile", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    mentor_plan = models.ForeignKey("mentorship.MentorPlan", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    athlete = models.ForeignKey("compliance.AthleteRecord", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions",
                                help_text="The D1 player whose Stripe account the money moved on")
    amount_cents = models.IntegerField()
    fee_cents = models.IntegerField(default=0, help_text="Application fee (platform fee) taken, or returned on a refund")
    processing_fee_cents = models.IntegerField(default=0, help_text="Stripe processing on the charge")
    player_cents = models.IntegerField(default=0, help_text="What this movement added to (or took from) the player's Stripe balance")
    processor_ref = models.CharField(max_length=64, blank=True)
    card_last4 = models.CharField(max_length=4, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class PackagePurchase(models.Model):
    """A session pack bought by a family (F-19). Sessions left is always computed from bookings."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        REFUNDED = "refunded", "Unused sessions refunded"
        CLOSED = "closed", "Closed"

    coach = models.ForeignKey("coaches.CoachProfile", on_delete=models.PROTECT, related_name="package_purchases")
    original_coach = models.ForeignKey("coaches.CoachProfile", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.PROTECT, related_name="packages")
    player = models.ForeignKey("accounts.Player", null=True, blank=True, on_delete=models.PROTECT, related_name="packages",
                               help_text="Empty means any player in the family")
    offer = models.ForeignKey("coaches.PackageOffer", null=True, blank=True, on_delete=models.SET_NULL)
    sessions_total = models.PositiveSmallIntegerField()
    session_type = models.CharField(max_length=12, choices=SESSION_TYPES, default="one_on_one")
    length_minutes = models.PositiveSmallIntegerField(default=60)
    price_cents = models.PositiveIntegerField(help_text="Player's share: sessions x package rate")
    fee_cents = models.PositiveIntegerField(help_text="Platform fee shown on the receipt")
    processing_fee_cents = models.PositiveIntegerField(default=0)
    application_fee_cents = models.PositiveIntegerField(default=0)
    family_paid_cents = models.PositiveIntegerField(help_text="Pack price the family paid, all in")
    coach_share_total_cents = models.PositiveIntegerField(help_text="Paid to the player's Stripe account at purchase")
    payment_ref = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    refunded_sessions = models.PositiveSmallIntegerField(default=0)
    refunded_cents = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.sessions_total}-session pack with {self.coach}"

    @property
    def sessions_used(self):
        return self.bookings.filter(package_session_consumed=True).count()

    @property
    def sessions_left(self):
        return max(self.sessions_total - self.sessions_used - self.refunded_sessions, 0)

    @property
    def is_expired(self):
        return self.expires_at <= timezone.now()

    @property
    def is_usable(self):
        return self.status == self.Status.ACTIVE and not self.is_expired and self.sessions_left > 0

    @property
    def per_session_value_cents(self):
        """What one session is worth to the family (used for refunds)."""
        return self.family_paid_cents // self.sessions_total

    @property
    def per_session_price_cents(self):
        return self.price_cents // self.sessions_total

    @property
    def per_session_fee_cents(self):
        return self.fee_cents // self.sessions_total

    @property
    def per_session_coach_share_cents(self):
        return self.coach_share_total_cents // self.sessions_total

    @property
    def per_session_processing_cents(self):
        return self.processing_fee_cents // self.sessions_total

    def covers_player(self, player):
        return self.player_id is None or self.player_id == player.pk


class Review(models.Model):
    """F-09: only after a completed session, once per session, within the review window."""

    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="review")
    coach = models.ForeignKey("coaches.CoachProfile", on_delete=models.CASCADE, related_name="reviews")
    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="reviews")
    stars = models.PositiveSmallIntegerField(choices=[(i, f"{i} star{'s' if i > 1 else ''}") for i in range(1, 6)])
    text = models.TextField(max_length=1000, blank=True)
    coach_reply = models.TextField(max_length=1000, blank=True)
    coach_replied_at = models.DateTimeField(null=True, blank=True)
    is_hidden = models.BooleanField(default=False)
    hidden_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def author_label(self):
        """Parent first name and the player's age group: never the child's name."""
        return f"{self.family.user.first_name}, parent of a {self.booking.player.age_group} player"


class RescheduleProposal(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for reply"
        ACCEPTED = "accepted", "Accepted"
        DECLINED = "declined", "Declined"
        WITHDRAWN = "withdrawn", "Withdrawn"

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="reschedules")
    proposed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    new_start = models.DateTimeField()
    new_end = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
