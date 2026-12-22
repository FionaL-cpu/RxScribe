from django import forms

from .models import Order


class OrderForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ["patient_name", "mrn", "primary_diagnosis", "medication", "dose", "medical_record"]
        labels = {
            "mrn": "MRN",
            "primary_diagnosis": "Primary diagnosis (ICD-10)",
            "medical_record": "Patient records (free text)",
        }
        widgets = {"medical_record": forms.Textarea(attrs={"rows": 12})}
