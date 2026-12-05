from django import forms
from django.forms import inlineformset_factory

from core.geo import in_service_area, zip_info
from core.models import SiteSettings

from .models import LEVEL_CHOICES, SPECIALTY_CHOICES, AvailabilityRule, CoachProfile, Field, PackageOffer

AGE_CHOICES = [(n, f"U{n}") for n in range(5, 20)]


def dollars_field(label, required=False):
    return forms.DecimalField(label=label, required=required, min_value=0, max_digits=6, decimal_places=2,
                              widget=forms.NumberInput(attrs={"step": "1", "inputmode": "decimal", "placeholder": "$"}))


def to_cents(v):
    return int(round(float(v) * 100)) if v not in (None, "") else None


class ProfileForm(forms.ModelForm):
    levels = forms.MultipleChoiceField(label="Levels you coach", choices=LEVEL_CHOICES, widget=forms.CheckboxSelectMultiple)
    specialties = forms.MultipleChoiceField(label="Specialties", choices=SPECIALTY_CHOICES, widget=forms.CheckboxSelectMultiple, required=False)
    age_min = forms.TypedChoiceField(label="Youngest age group", choices=AGE_CHOICES, coerce=int)
    age_max = forms.TypedChoiceField(label="Oldest age group", choices=AGE_CHOICES, coerce=int)

    class Meta:
        model = CoachProfile
        fields = ["photo", "gender", "university", "team", "class_year", "position", "roster_url", "bio", "highlights",
                  "age_min", "age_max", "levels", "specialties"]
        widgets = {
            "bio": forms.Textarea(attrs={"rows": 4, "maxlength": 500}),
            "highlights": forms.Textarea(attrs={"rows": 4, "placeholder": "2025 All-Conference\nECNL National Finalist\nTeam captain"}),
        }
        help_texts = {
            "photo": "A clear photo of your face. No school logos or uniforms unless your school allows it.",
            "roster_url": "Your page on the official athletics site. We use it to verify you.",
            "bio": "50 to 500 characters.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("levels", self.instance.level_list)
        self.initial.setdefault("specialties", self.instance.specialty_list)
        self.fields["gender"].label = "Gender (families can filter by this)"

    def clean_bio(self):
        bio = self.cleaned_data["bio"].strip()
        if bio and not 50 <= len(bio) <= 500:
            raise forms.ValidationError(f"Your bio needs 50 to 500 characters (it has {len(bio)}).")
        return bio

    def clean_highlights(self):
        lines = [h for h in self.cleaned_data["highlights"].splitlines() if h.strip()]
        if len(lines) > 5:
            raise forms.ValidationError("Please keep it to 5 highlights.")
        return "\n".join(lines)

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo and hasattr(photo, "size") and photo.size > 5 * 1024 * 1024:
            raise forms.ValidationError("Please upload a photo under 5 MB.")
        return photo

    def clean(self):
        data = super().clean()
        if data.get("age_min") and data.get("age_max") and data["age_min"] > data["age_max"]:
            self.add_error("age_max", "The oldest age group must be the same or older than the youngest.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.levels = ",".join(self.cleaned_data["levels"])
        obj.specialties = ",".join(self.cleaned_data.get("specialties") or [])
        if commit:
            obj.save()
        return obj


class RatesForm(forms.ModelForm):
    price_60 = dollars_field("60 minutes")
    price_45 = dollars_field("45 minutes (optional)")
    price_90 = dollars_field("90 minutes (optional)")
    sibling_price_60 = dollars_field("60 minutes")
    sibling_price_45 = dollars_field("45 minutes (optional)")
    sibling_price_90 = dollars_field("90 minutes (optional)")
    PRICE_FIELDS = ["price_60", "price_45", "price_90", "sibling_price_60", "sibling_price_45", "sibling_price_90"]

    class Meta:
        model = CoachProfile
        fields = ["offers_one_on_one", "offers_sibling", "booking_mode"]
        widgets = {"booking_mode": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in self.PRICE_FIELDS:
            v = getattr(self.instance, f)
            self.initial[f] = v / 100 if v else None

    def clean(self):
        data = super().clean()
        site = SiteSettings.get()
        if not data.get("offers_one_on_one") and not data.get("offers_sibling"):
            raise forms.ValidationError("Offer at least one session type.")
        if data.get("offers_one_on_one") and not data.get("price_60"):
            self.add_error("price_60", "Set a 60-minute price for 1-on-1 sessions.")
        if data.get("offers_sibling") and not data.get("sibling_price_60"):
            self.add_error("sibling_price_60", "Set a 60-minute price for sibling sessions.")
        for f in ("price_60", "sibling_price_60"):
            v = data.get(f)
            if v and site.min_rate_dollars and v < site.min_rate_dollars:
                self.add_error(f, f"The lowest hourly rate allowed is ${site.min_rate_dollars}.")
            if v and site.max_rate_dollars and v > site.max_rate_dollars:
                self.add_error(f, f"The highest hourly rate allowed is ${site.max_rate_dollars}.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        for f in self.PRICE_FIELDS:
            setattr(obj, f, to_cents(self.cleaned_data.get(f)) or None)
        if commit:
            obj.save()
        return obj


class TravelForm(forms.ModelForm):
    class Meta:
        model = CoachProfile
        fields = ["home_zip", "travel_radius_miles", "allows_family_location"]
        help_texts = {"home_zip": "Never shown publicly. Used to match you with nearby families."}

    def clean_home_zip(self):
        z = self.cleaned_data["home_zip"].strip()
        if not zip_info(z):
            raise forms.ValidationError("We couldn't find that ZIP code.")
        if not in_service_area(z, SiteSettings.get().service_area_prefixes):
            raise forms.ValidationError("We only serve Northern Virginia, DC and Maryland for now.")
        return z

    def clean_travel_radius_miles(self):
        r = self.cleaned_data["travel_radius_miles"]
        if not 1 <= r <= 50:
            raise forms.ValidationError("Choose a radius between 1 and 50 miles.")
        return r


class FieldForm(forms.ModelForm):
    class Meta:
        model = Field
        fields = ["name", "address", "city", "zip_code"]
        labels = {"name": "Field or park name"}

    def clean_zip_code(self):
        z = self.cleaned_data["zip_code"].strip()
        if not zip_info(z):
            raise forms.ValidationError("We couldn't find that ZIP code.")
        return z

    def save(self, commit=True):
        obj = super().save(commit=False)
        info = zip_info(obj.zip_code)
        if info:
            obj.lat, obj.lng, obj.county, obj.state = info["lat"], info["lng"], info["county"], info["state"]
            obj.city = obj.city or info["city"]
        if commit:
            obj.save()
        return obj


FieldFormSet = inlineformset_factory(CoachProfile, Field, form=FieldForm, extra=1, max_num=5, validate_max=True, can_delete=True)


class AvailabilitySettingsForm(forms.ModelForm):
    class Meta:
        model = CoachProfile
        fields = ["min_notice_hours", "buffer_minutes"]
        help_texts = {
            "min_notice_hours": "Families can't book sooner than this. 24 hours is the default.",
            "buffer_minutes": "Time kept free between sessions for travel. 30 minutes is the default.",
        }


class RuleForm(forms.ModelForm):
    class Meta:
        model = AvailabilityRule
        fields = ["weekday", "start_time", "end_time"]
        widgets = {
            "start_time": forms.TimeInput(attrs={"type": "time", "step": 1800}),
            "end_time": forms.TimeInput(attrs={"type": "time", "step": 1800}),
        }

    def clean(self):
        data = super().clean()
        s, e = data.get("start_time"), data.get("end_time")
        if s and e and e <= s:
            raise forms.ValidationError("The end time must be after the start time.")
        return data


RuleFormSet = inlineformset_factory(CoachProfile, AvailabilityRule, form=RuleForm, extra=2, can_delete=True)


class BlockDateForm(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    note = forms.CharField(max_length=120, required=False, label="Reason (only you see this)")


class PackageOfferForm(forms.ModelForm):
    total_price = dollars_field("Total price for the pack", required=True)
    sessions = forms.TypedChoiceField(coerce=int)

    class Meta:
        model = PackageOffer
        fields = ["sessions", "session_type", "length_minutes", "expiry_days"]
        labels = {"expiry_days": "Sessions expire after (days)"}

    def __init__(self, *args, coach=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.coach = coach
        site = SiteSettings.get()
        self.fields["sessions"].choices = [(n, f"{n} sessions") for n in site.package_size_list]
        self.fields["expiry_days"].initial = site.package_default_expiry_days

    def clean(self):
        data = super().clean()
        site = SiteSettings.get()
        single = self.coach.price_for(data.get("session_type"), data.get("length_minutes") or 60) if self.coach else None
        if not single:
            raise forms.ValidationError("Set a single-session price for that session type and length first.")
        total = to_cents(data.get("total_price"))
        n = data.get("sessions") or 1
        full = single * n
        if total is None or total <= 0:
            self.add_error("total_price", "Enter a price.")
        elif total > full:
            self.add_error("total_price", f"A pack can't cost more than {n} single sessions (${full / 100:,.0f}).")
        elif full and (full - total) * 100 / full > site.package_max_discount_pct:
            self.add_error("total_price", f"The largest discount allowed is {site.package_max_discount_pct}% (at least ${full * (100 - site.package_max_discount_pct) / 10000:,.0f}).")
        if data.get("expiry_days") and not 14 <= data["expiry_days"] <= 365:
            self.add_error("expiry_days", "Choose between 14 and 365 days.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.coach = self.coach
        obj.total_price_cents = to_cents(self.cleaned_data["total_price"])
        if commit:
            obj.save()
        return obj


class ComplianceForm(forms.ModelForm):
    on_f1_visa = forms.TypedChoiceField(
        label="Are you on an F-1 student visa?", choices=[("", "Choose one"), ("no", "No"), ("yes", "Yes")],
        coerce=lambda v: {"yes": True, "no": False}.get(v), empty_value=None,
        help_text="F-1 visa holders generally can't be paid for off-campus coaching, so we can't approve paid sessions.",
    )
    accept_agreement = forms.BooleanField(label="I have read and agree to the Coach Independent Contractor Agreement", required=False)

    class Meta:
        model = CoachProfile
        fields = ["confirms_18_plus", "school_approval_file", "school_approval_attested", "on_f1_visa", "no_facilities_attested", "safesport_certificate"]
        labels = {
            "school_approval_file": "Upload your school's approval (optional if you confirm below)",
            "safesport_certificate": "Abuse-prevention training certificate (SafeSport or similar)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        v = self.instance.on_f1_visa
        self.initial["on_f1_visa"] = "" if v is None else ("yes" if v else "no")

    def _check_file(self, name):
        f = self.cleaned_data.get(name)
        if f and hasattr(f, "size"):
            if f.size > 5 * 1024 * 1024:
                raise forms.ValidationError("Please upload a file under 5 MB.")
            if not f.name.lower().endswith((".pdf", ".png", ".jpg", ".jpeg")):
                raise forms.ValidationError("Please upload a PDF, PNG or JPG.")
        return f

    def clean_school_approval_file(self):
        return self._check_file("school_approval_file")

    def clean_safesport_certificate(self):
        return self._check_file("safesport_certificate")
