from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from mentorship.uploads import DOC_EXT, IMAGE_EXT, validate_file

from .models import AthleteRecord, Reference


class ReferenceForm(forms.ModelForm):
    class Meta:
        model = Reference
        fields = ["name", "relationship", "organization", "email", "phone"]
        labels = {"name": "Full name", "organization": "Team, school or company"}
        help_texts = {"relationship": "Not a family member."}


class TrainingForm(forms.Form):
    completed_on = forms.DateField(label="Completed on", widget=forms.DateInput(attrs={"type": "date"}))
    certificate = forms.FileField(label="Certificate (PDF, JPG or PNG, up to 10 MB)")

    def clean_completed_on(self):
        d = self.cleaned_data["completed_on"]
        if d > timezone.localdate():
            raise ValidationError("That date is in the future.")
        if (timezone.localdate() - d).days > 365:
            raise ValidationError("Training must have been completed in the last 12 months.")
        return d

    def clean_certificate(self):
        return validate_file(self.cleaned_data["certificate"], DOC_EXT | IMAGE_EXT, 10, "certificate")


class ClearanceForm(forms.ModelForm):
    """F-04, F-13, F-30: what the owner has cleared this player for."""

    class Meta:
        model = AthleteRecord
        fields = ["playing_status", "school", "conference", "school_clearance", "school_contact", "school_confirmation_on",
                  "school_confirmation_file", "named_profile", "cleared_training", "cleared_mentorship", "bg_provider",
                  "clearance_notes"]
        widgets = {"school_confirmation_on": forms.DateInput(attrs={"type": "date"}), "clearance_notes": forms.Textarea(attrs={"rows": 3})}

    def clean_school_confirmation_file(self):
        f = self.cleaned_data.get("school_confirmation_file")
        if f and f is not self.instance.school_confirmation_file and hasattr(f, "size"):
            return validate_file(f, DOC_EXT | IMAGE_EXT, 10, "document")
        return f

    def clean(self):
        d = super().clean()
        current = d.get("playing_status") == AthleteRecord.PlayingStatus.CURRENT
        cleared = d.get("school_clearance") == AthleteRecord.SchoolClearance.CLEARED
        if cleared and not d.get("school_confirmation_on"):
            self.add_error("school_confirmation_on", "Enter the date the school confirmed in writing.")
        if current and d.get("named_profile") and not cleared:
            self.add_error("named_profile", "A current player can only have a named profile once the school has confirmed in writing.")
        if current and d.get("school_clearance") == AthleteRecord.SchoolClearance.DECLINED and (d.get("cleared_training") or d.get("cleared_mentorship")):
            self.add_error(None, "The school said no: clear this player for nothing, or record why in the notes and change the school status.")
        return d


class RosterForm(forms.ModelForm):
    class Meta:
        model = AthleteRecord
        fields = ["roster_verified_on", "roster_notes"]
        widgets = {"roster_verified_on": forms.DateInput(attrs={"type": "date"}), "roster_notes": forms.Textarea(attrs={"rows": 2})}
