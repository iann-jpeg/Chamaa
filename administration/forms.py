from django import forms
from finance.models import Cycle


class OrganizationCycleForm(forms.ModelForm):
    class Meta:
        model = Cycle
        fields = (
            "name",
            "reference",
            "contribution_amount",
            "frequency",
            "target_participants",
            "payout_amount",
            "starts_on",
            "ends_on",
        )
        widgets = {
            "starts_on": forms.DateInput(attrs={"type": "date"}),
            "ends_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        self.fields["reference"].help_text = "Must be unique within your organization."
        self.fields["frequency"].initial = "weekly"
        self.fields["frequency"].help_text = "For example: weekly or monthly."

    def clean_reference(self):
        reference = self.cleaned_data["reference"].strip()
        if Cycle.objects.filter(organization=self.organization, reference=reference).exists():
            raise forms.ValidationError("This cycle reference is already used by your organization.")
        return reference

    def clean(self):
        cleaned_data = super().clean()
        starts_on = cleaned_data.get("starts_on")
        ends_on = cleaned_data.get("ends_on")
        if starts_on and ends_on and ends_on < starts_on:
            self.add_error("ends_on", "The end date must be on or after the start date.")
        return cleaned_data

    def save(self, commit=True):
        cycle = super().save(commit=False)
        cycle.organization = self.organization
        cycle.status = Cycle.Status.RECRUITING
        if commit:
            cycle.save()
            self.save_m2m()
        return cycle
