from decimal import Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError

from accounts.models import User
from core.models import SiteSettings
from core.timezones import TIMEZONE_CHOICES

from . import uploads
from .models import (
    DIVISIONS, POSITIONS, ActionItem, DevelopmentGoal, MentorAvailabilityRule, MentorBlockedDate, MentorCredential, MentorFeedback,
    MentorPackage, MentorProfile, MentorshipCategory, VideoSubmission,
)

PROFILE_FIELDS = [
    "photo", "headline", "college", "division", "playing_status", "team", "position", "grad_year", "years_playing",
    "city", "state", "bio", "categories", "specialties", "playing_experience", "achievements",
]


class _CategoryField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class MentorProfileForm(forms.ModelForm):
    categories = _CategoryField(
        queryset=MentorshipCategory.objects.filter(is_active=True), widget=forms.CheckboxSelectMultiple, label="Areas of expertise",
    )

    class Meta:
        model = MentorProfile
        fields = PROFILE_FIELDS
        widgets = {
            "bio": forms.Textarea(attrs={"rows": 5, "maxlength": 1200}),
            "playing_experience": forms.Textarea(attrs={"rows": 4, "placeholder": "2022–2026 Example University (NCAA D1), 64 appearances\n2018–2022 Example FC ECNL"}),
            "achievements": forms.Textarea(attrs={"rows": 3, "placeholder": "All-Conference Second Team (2025)\nTeam captain"}),
        }

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo and hasattr(photo, "size") and photo.size > 5 * 1024 * 1024:
            raise ValidationError("Please use a photo under 5 MB.")
        return photo

    def clean_bio(self):
        bio = self.cleaned_data["bio"].strip()
        if len(bio) < 80:
            raise ValidationError("Please write at least 80 characters so players get to know you.")
        return bio


class MentorApplicationForm(MentorProfileForm):
    roster_url = forms.URLField(label="Roster, stats or club page", required=False,
                                help_text="Helps us verify your playing history. Never shown publicly.")
    credential_title = forms.CharField(label="Supporting credential (optional)", required=False, max_length=120,
                                       help_text="For example: 2025 roster screenshot, coach's letter, ID.")
    credential_file = forms.FileField(label="Upload it (PDF, JPG or PNG, up to 10 MB)", required=False)
    agree = forms.BooleanField(label="I agree to the Mentor Agreement and will never promise recruitment, admission, scholarships or roster placement.")

    class Meta(MentorProfileForm.Meta):
        fields = PROFILE_FIELDS + ["timezone"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["photo"].required = True

    def clean_credential_file(self):
        f = self.cleaned_data.get("credential_file")
        return uploads.validate_credential(f) if f else f


class AccountForm(forms.Form):
    """New account details for someone applying who isn't logged in."""

    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), min_length=10, help_text="At least 10 characters.")
    is_adult = forms.BooleanField(label="I am 18 or older")

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email already exists. Please log in first, then apply.")
        return email


class MentorSettingsForm(forms.ModelForm):
    class Meta:
        model = MentorProfile
        fields = ["timezone", "booking_mode", "min_notice_hours", "buffer_minutes", "cancellation_policy", "meeting_link"]
        widgets = {"booking_mode": forms.RadioSelect, "cancellation_policy": forms.RadioSelect}

    def clean_meeting_link(self):
        link = self.cleaned_data.get("meeting_link", "")
        return uploads.validate_private_link(link) if link else link


def _price_cents(value, site):
    try:
        d = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError):
        raise ValidationError("Enter a price in dollars, e.g. 60.")
    cents = int(d * 100)
    if cents < site.mentor_min_price_dollars * 100 or cents > site.mentor_max_price_dollars * 100:
        raise ValidationError(f"Prices must be between ${site.mentor_min_price_dollars} and ${site.mentor_max_price_dollars}.")
    return cents


class PackageForm(forms.ModelForm):
    price = forms.DecimalField(label="Price ($)", min_value=Decimal("1"), max_digits=7, decimal_places=2)
    category = forms.ModelChoiceField(queryset=MentorshipCategory.objects.filter(is_active=True), required=False,
                                      label="Service category", empty_label="General mentorship")

    class Meta:
        model = MentorPackage
        fields = ["title", "category", "description", "deliverables", "turnaround_days", "is_active"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "deliverables": forms.Textarea(attrs={"rows": 4, "placeholder": "Written breakdown with timestamps\n3 priority areas to work on\n15-minute follow-up call"}),
            "format": forms.RadioSelect,
        }

    def __init__(self, *args, mentor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.mentor = mentor
        self.site = SiteSettings.get()
        if self.instance.pk:
            self.fields["price"].initial = Decimal(self.instance.price_cents) / 100
        self.fields["turnaround_days"].required = True

    def clean_price(self):
        return self.cleaned_data["price"]

    def clean(self):
        """Dec 6 (F-29): live calls are platform-set plans, so mentors only create written film reviews."""
        data = super().clean()
        if not data.get("turnaround_days"):
            self.add_error("turnaround_days", "Say how many days you need to deliver the review.")
        if data.get("price") is not None:
            try:
                self.price_cents = _price_cents(data["price"], self.site)
            except ValidationError as e:
                self.add_error("price", e)
        return data

    def save(self, commit=True):
        pkg = super().save(commit=False)
        pkg.mentor = self.mentor
        pkg.price_cents = self.price_cents
        pkg.kind, pkg.format, pkg.duration_minutes, pkg.accepts_footage = MentorPackage.Kind.SPECIALIZED, MentorPackage.Format.ASYNC, None, True
        pkg.turnaround_days = self.cleaned_data.get("turnaround_days")
        if commit:
            pkg.save()
        return pkg


class AvailabilityRuleForm(forms.ModelForm):
    class Meta:
        model = MentorAvailabilityRule
        fields = ["weekday", "start_time", "end_time"]
        widgets = {"start_time": forms.TimeInput(attrs={"type": "time"}), "end_time": forms.TimeInput(attrs={"type": "time"})}

    def clean(self):
        data = super().clean()
        if data.get("start_time") and data.get("end_time") and data["end_time"] <= data["start_time"]:
            raise ValidationError("The end time must be after the start time.")
        return data


class BlockedDateForm(forms.ModelForm):
    class Meta:
        model = MentorBlockedDate
        fields = ["date", "reason"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}


class SubmissionForm(forms.ModelForm):
    class Meta:
        model = VideoSubmission
        fields = ["kind", "title", "notes", "file", "link_url"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3, "placeholder": "I'm number 8 in white. Watch my positioning at 12:30 and 34:10."})}
        labels = {"file": "Upload a video (MP4, MOV, M4V or WEBM)", "link_url": "Or share a private link (YouTube unlisted, Hudl, Google Drive, Vimeo…)"}

    def clean(self):
        data = super().clean()
        f, link = data.get("file"), data.get("link_url")
        if bool(f) == bool(link):
            raise ValidationError("Upload one video or share one private link.")
        if f:
            try:
                uploads.validate_video(f, SiteSettings.get().mentor_upload_max_mb)
            except ValidationError as e:
                self.add_error("file", e)
        if link:
            try:
                uploads.validate_private_link(link)
            except ValidationError as e:
                self.add_error("link_url", e)
        return data


class FeedbackForm(forms.ModelForm):
    class Meta:
        model = MentorFeedback
        fields = ["summary", "strengths", "improvements", "timestamps", "recommendations", "media_url", "attachment"]
        widgets = {
            "summary": forms.Textarea(attrs={"rows": 6}),
            "strengths": forms.Textarea(attrs={"rows": 3}),
            "improvements": forms.Textarea(attrs={"rows": 3}),
            "timestamps": forms.Textarea(attrs={"rows": 4, "placeholder": "04:12 Great scan before receiving\n17:40 Drifted too wide, stay connected to the 6"}),
            "recommendations": forms.Textarea(attrs={"rows": 4, "placeholder": "Wall passes with both feet, 3 x 50 a week\nWatch two full games of a top 6 and note their first touch"}),
        }
        labels = {"attachment": "Upload a breakdown (PDF, video or audio)"}

    def clean_attachment(self):
        f = self.cleaned_data.get("attachment")
        if f and hasattr(f, "content_type"):
            original = f.name
            uploads.validate_feedback_file(f, SiteSettings.get().mentor_upload_max_mb)
            self.instance.attachment_name = original[:160]
        return f

    def clean_media_url(self):
        link = self.cleaned_data.get("media_url", "")
        return uploads.validate_private_link(link) if link else link


STAR_CHOICES = [(i, f"{i} star{'s' if i > 1 else ''}") for i in range(5, 0, -1)]
OPTIONAL_STARS = [("", "Skip")] + STAR_CHOICES


class ReviewForm(forms.Form):
    rating = forms.TypedChoiceField(choices=STAR_CHOICES, coerce=int, widget=forms.RadioSelect, label="Overall rating")
    communication = forms.TypedChoiceField(choices=OPTIONAL_STARS, coerce=int, empty_value=None, required=False, label="Communication (optional)")
    advice_quality = forms.TypedChoiceField(choices=OPTIONAL_STARS, coerce=int, empty_value=None, required=False, label="Quality of advice (optional)")
    value = forms.TypedChoiceField(choices=OPTIONAL_STARS, coerce=int, empty_value=None, required=False, label="Overall value (optional)")
    text = forms.CharField(widget=forms.Textarea(attrs={"rows": 4, "maxlength": 1500}), min_length=20, label="Your review",
                           help_text="What did you work on, and what difference did it make?")


class GoalForm(forms.ModelForm):
    class Meta:
        model = DevelopmentGoal
        fields = ["title", "player", "target_date", "detail"]
        widgets = {"target_date": forms.DateInput(attrs={"type": "date"}), "detail": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, family=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["player"].queryset = family.players.filter(is_active=True) if family else self.fields["player"].queryset.none()
        self.fields["player"].required = False
        self.fields["player"].empty_label = "Whole family"


class ActionItemForm(forms.ModelForm):
    class Meta:
        model = ActionItem
        fields = ["text"]
        labels = {"text": "Add an action item"}


class OwnerMentorForm(forms.ModelForm):
    """Owner edits: verification, background check and any profile field."""

    categories = _CategoryField(queryset=MentorshipCategory.objects.all(), widget=forms.CheckboxSelectMultiple, label="Areas of expertise")

    class Meta:
        model = MentorProfile
        fields = ["credentials_verified", "bg_status", "bg_completed_on", "featured", "owner_note"] + PROFILE_FIELDS + ["roster_url"]
        widgets = {"bg_completed_on": forms.DateInput(attrs={"type": "date"}), "bio": forms.Textarea(attrs={"rows": 4}),
                   "owner_note": forms.Textarea(attrs={"rows": 2})}


class CommissionForm(forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = ["mentor_commission_pct", "mentor_processing_from", "mentor_call_minutes",
                  "mentor_plan_small_calls", "mentor_plan_small_price_cents", "mentor_plan_large_calls", "mentor_plan_large_price_cents",
                  "mentor_plan_expiry_days", "mentor_intro_enabled", "mentor_intro_minutes", "mentor_intro_pay_cents",
                  "mentor_film_reviews_enabled", "mentor_min_price_dollars", "mentor_max_price_dollars", "mentor_request_expiry_hours",
                  "mentor_upload_max_mb", "mentor_requires_background_check"]

    def clean(self):
        data = super().clean()
        lo, hi = data.get("mentor_min_price_dollars"), data.get("mentor_max_price_dollars")
        if lo is not None and hi is not None and lo >= hi:
            self.add_error("mentor_max_price_dollars", "The highest price must be above the lowest.")
        small, large = data.get("mentor_plan_small_calls"), data.get("mentor_plan_large_calls")
        if small is not None and large is not None:
            if small < 2:
                self.add_error("mentor_plan_small_calls", "A plan needs at least 2 calls.")
            if large <= small:
                self.add_error("mentor_plan_large_calls", "The larger plan needs more calls than the smaller one.")
        for f in ("mentor_plan_small_price_cents", "mentor_plan_large_price_cents"):
            if data.get(f) is not None and data[f] < 100:
                self.add_error(f, "Enter the price in cents, e.g. 19900 for $199.")
        return data


class CategoryForm(forms.ModelForm):
    class Meta:
        model = MentorshipCategory
        fields = ["name", "slug", "tagline", "description", "topics", "disclaimer", "icon", "order", "is_active"]
        widgets = {"topics": forms.Textarea(attrs={"rows": 6}), "description": forms.Textarea(attrs={"rows": 3}),
                   "disclaimer": forms.Textarea(attrs={"rows": 2})}


class CredentialForm(forms.ModelForm):
    class Meta:
        model = MentorCredential
        fields = ["kind", "title", "file", "url"]

    def clean(self):
        data = super().clean()
        if not data.get("file") and not data.get("url"):
            raise ValidationError("Upload a file or add a link.")
        if data.get("file"):
            uploads.validate_credential(data["file"])
        return data


TZ_CHOICES = TIMEZONE_CHOICES
DIVISION_CHOICES = [("", "Any division")] + DIVISIONS
POSITION_CHOICES = [("", "Any position")] + POSITIONS
