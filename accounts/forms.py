from django import forms
from django.contrib.auth import password_validation
from django.utils import timezone

from core.geo import in_service_area, zip_info
from core.models import SiteSettings

from .models import FamilyProfile, Player, User


class SignupForm(forms.Form):
    role = forms.ChoiceField(choices=[("family", "I'm a parent"), ("coach", "I'm a coach")], widget=forms.RadioSelect)
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), help_text="At least 8 characters.")
    zip_code = forms.CharField(label="ZIP code", max_length=10, required=False)
    phone = forms.CharField(label="Mobile number (optional)", max_length=20, required=False)
    sms_opt_in = forms.BooleanField(label="Text me booking confirmations and reminders. Reply STOP any time.", required=False)
    is_adult = forms.BooleanField(label="I am 18 or older")
    accept_terms = forms.BooleanField(label="I agree to the Terms of Service, Privacy Policy and Community and Safety Guidelines")

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("An account with this email already exists. Try logging in instead.")
        return email

    def clean_zip_code(self):
        z = self.cleaned_data.get("zip_code", "").strip()
        if self.data.get("role") == "family" and self.data.get("purpose") == "mentorship":
            return z  # online mentorship is open to families anywhere; ZIP is optional
        if self.data.get("role") == "family":
            if not z:
                raise forms.ValidationError("Please enter your ZIP code so we can show coaches near you.")
            if not zip_info(z):
                raise forms.ValidationError("We couldn't find that ZIP code.")
            if not in_service_area(z, SiteSettings.get().service_area_prefixes):
                raise forms.ValidationError("We only serve Northern Virginia, DC and Maryland for now.")
        return z

    def clean_phone(self):
        return normalize_phone(self.cleaned_data.get("phone", ""))

    def clean(self):
        data = super().clean()
        if data.get("sms_opt_in") and not data.get("phone"):
            self.add_error("phone", "Add a mobile number to get text messages.")
        pw = data.get("password")
        if pw:
            try:
                password_validation.validate_password(pw, User(email=data.get("email", ""), first_name=data.get("first_name", "")))
            except forms.ValidationError as e:
                self.add_error("password", e)
        return data


def normalize_phone(raw):
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if not digits:
        return ""
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        raise forms.ValidationError("Please enter a 10-digit US mobile number.")
    return f"+1{digits}"


class LoginForm(forms.Form):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))


class CodeForm(forms.Form):
    code = forms.CharField(label="6-digit code", max_length=6, min_length=6,
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "pattern": "[0-9]*"}))


class PlayerForm(forms.ModelForm):
    medical_notes = forms.CharField(
        label="Medical notes (optional)", required=False, widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Allergies, asthma, anything a coach should know. Encrypted, and shown only to coaches with a confirmed session.",
    )

    class Meta:
        model = Player
        fields = ["first_name", "last_name", "birth_year", "gender", "club", "position", "level", "goals",
                  "emergency_contact_name", "emergency_contact_phone"]
        widgets = {"goals": forms.Textarea(attrs={"rows": 2})}
        help_texts = {"birth_year": "Year only. We never ask for a full date of birth."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["medical_notes"].initial = self.instance.medical_notes

    def clean_birth_year(self):
        y = self.cleaned_data["birth_year"]
        this_year = timezone.localdate().year
        if not this_year - 19 <= y <= this_year - 4:
            raise forms.ValidationError("Players should be between 4 and 18 years old.")
        return y

    def clean_emergency_contact_phone(self):
        return normalize_phone(self.cleaned_data["emergency_contact_phone"]) or self.cleaned_data["emergency_contact_phone"]

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.medical_notes = self.cleaned_data.get("medical_notes", "")
        if commit:
            obj.save()
        return obj


class AccountForm(forms.ModelForm):
    zip_code = forms.CharField(label="ZIP code", max_length=10, required=False)
    address = forms.CharField(label="Home address (optional)", max_length=255, required=False)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone", "sms_opt_in"]
        labels = {"sms_opt_in": "Text me booking confirmations and reminders"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        fam = getattr(self.instance, "family", None) if self.instance.is_family else None
        if fam:
            self.fields["zip_code"].initial = fam.zip_code
            self.fields["address"].initial = fam.address
        else:
            del self.fields["zip_code"]
            del self.fields["address"]

    def clean_phone(self):
        return normalize_phone(self.cleaned_data.get("phone", ""))

    def clean(self):
        data = super().clean()
        if data.get("sms_opt_in") and not data.get("phone"):
            self.add_error("phone", "Add a mobile number to get text messages.")
        return data

    def save(self, commit=True):
        user = super().save(commit)
        if user.is_family:
            fam: FamilyProfile = user.family
            fam.zip_code = self.cleaned_data.get("zip_code", fam.zip_code)
            fam.address = self.cleaned_data.get("address", fam.address)
            fam.save()
        return user


from django.contrib.auth.forms import PasswordResetForm  # noqa: E402
from django.template import loader  # noqa: E402


class OutboxPasswordResetForm(PasswordResetForm):
    """Password reset by email link (F-01), recorded in the notification outbox like every other email."""

    def send_mail(self, subject_template_name, email_template_name, context, from_email, to_email, html_email_template_name=None):
        from core.notify import send_plain_email

        subject = "".join(loader.render_to_string(subject_template_name, context).splitlines())
        body = loader.render_to_string(email_template_name, context)
        send_plain_email(to_email, subject, body, user=context.get("user"))
