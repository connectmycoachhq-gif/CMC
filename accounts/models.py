from datetime import date

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models

from core.timezones import DEFAULT_TZ, TIMEZONE_CHOICES
from django.utils import timezone

from core.crypto import decrypt, encrypt


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("An email address is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.update(is_staff=True, is_superuser=True, role=User.Role.OWNER, email_verified=True)
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    """One login per person. What they see depends on role."""

    class Role(models.TextChoices):
        FAMILY = "family", "Family"
        COACH = "coach", "Coach"
        MENTOR = "mentor", "Mentor"
        OWNER = "owner", "Owner"

    username = None
    email = models.EmailField("email address", unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.FAMILY)
    email_verified = models.BooleanField(default=False)
    phone = models.CharField(max_length=20, blank=True)
    sms_opt_in = models.BooleanField("Text message alerts", default=False)
    totp_secret = models.CharField(max_length=64, blank=True)
    totp_confirmed = models.BooleanField(default=False)
    is_suspended = models.BooleanField(default=False)
    suspended_reason = models.CharField(max_length=255, blank=True)
    owner_notes = models.TextField(blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    timezone = models.CharField("Time zone", max_length=40, choices=TIMEZONE_CHOICES, default=DEFAULT_TZ,
                                help_text="Mentorship times are shown in this time zone.")

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    def __str__(self):
        return self.get_full_name() or self.email

    @property
    def is_family(self):
        return self.role == self.Role.FAMILY

    @property
    def is_coach(self):
        return self.role == self.Role.COACH

    @property
    def is_mentor(self):
        return self.role == self.Role.MENTOR

    @property
    def mentor_profile(self):
        """The mentor profile of a mentor, or of a coach who also mentors; None otherwise."""
        try:
            return self.mentor
        except Exception:
            return None

    @property
    def is_owner(self):
        return self.role == self.Role.OWNER

    @property
    def public_name(self):
        """First name and last initial: what other users see."""
        last = f" {self.last_name[:1]}." if self.last_name else ""
        return f"{self.first_name}{last}".strip() or "Member"


class FamilyProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="family")
    zip_code = models.CharField("ZIP code", max_length=10, blank=True)
    address = models.CharField("Home address (optional)", max_length=255, blank=True)
    credit_cents = models.PositiveIntegerField(default=0)
    # Mirrors the default card saved on the Stripe customer. Never a full card number.
    stripe_customer_id = models.CharField(max_length=64, blank=True)
    saved_card_brand = models.CharField(max_length=20, blank=True)
    saved_card_last4 = models.CharField(max_length=4, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return str(self.user)

    @property
    def active_players(self):
        return self.players.filter(is_active=True)


class Player(models.Model):
    """A child. Children never get a login; the parent manages this record (F-01, F-21)."""

    class Gender(models.TextChoices):
        GIRL = "girl", "Girl"
        BOY = "boy", "Boy"
        UNSPECIFIED = "unspecified", "Prefer not to say"

    class Level(models.TextChoices):
        RECREATIONAL = "recreational", "Recreational"
        TRAVEL = "travel", "Travel / club"
        HIGH_SCHOOL = "high_school", "High school"
        ACADEMY = "academy", "ECNL / MLS NEXT"

    class Position(models.TextChoices):
        GK = "GK", "Goalkeeper"
        DEF = "DEF", "Defender"
        MID = "MID", "Midfielder"
        FWD = "FWD", "Forward"
        ANY = "ANY", "Not sure yet"

    family = models.ForeignKey(FamilyProfile, on_delete=models.CASCADE, related_name="players")
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    birth_year = models.PositiveSmallIntegerField()
    gender = models.CharField(max_length=12, choices=Gender.choices, default=Gender.UNSPECIFIED)
    club = models.CharField("Club or team", max_length=120, blank=True)
    position = models.CharField(max_length=4, choices=Position.choices, default=Position.ANY)
    level = models.CharField(max_length=20, choices=Level.choices, default=Level.RECREATIONAL)
    goals = models.TextField("Goals for training", blank=True)
    medical_notes_encrypted = models.TextField(blank=True)
    emergency_contact_name = models.CharField(max_length=120)
    emergency_contact_phone = models.CharField(max_length=20)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["first_name"]

    def __str__(self):
        return f"{self.first_name} {self.last_name}"

    @property
    def medical_notes(self):
        return decrypt(self.medical_notes_encrypted)

    @medical_notes.setter
    def medical_notes(self, value):
        self.medical_notes_encrypted = encrypt(value or "")

    @property
    def age_group(self):
        """US Youth Soccer age group, e.g. U10. Seasons start in August."""
        today = timezone.localdate() if timezone.is_aware(timezone.now()) else date.today()
        season_year = today.year + 1 if today.month >= 8 else today.year
        return f"U{max(season_year - self.birth_year, 4)}"

    @property
    def age_number(self):
        return int(self.age_group[1:])


class WaiverSignature(models.Model):
    """One e-signature per player per waiver version (F-14)."""

    player = models.ForeignKey(Player, on_delete=models.PROTECT, related_name="waivers")
    signer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    signer_name = models.CharField(max_length=120)
    document_slug = models.SlugField()
    document_version = models.PositiveIntegerField()
    photo_consent = models.BooleanField(null=True, blank=True)
    signed_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-signed_at"]


class LegalAcceptance(models.Model):
    """Proof of when a person accepted which version of a policy or agreement (F-23)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="legal_acceptances")
    document_slug = models.SlugField()
    version = models.PositiveIntegerField()
    accepted_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-accepted_at"]
