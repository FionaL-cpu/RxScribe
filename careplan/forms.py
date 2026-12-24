from django import forms

from .models import Order

STRUCTURED = ["age", "weight_kg", "egfr", "potassium", "allergies", "current_medications"]


class OrderForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = [
            "patient_name", "mrn", "primary_diagnosis", "medication", "dose",
            *STRUCTURED, "medical_record",
        ]
        labels = {
            "mrn": "MRN",
            "primary_diagnosis": "Primary diagnosis (ICD-10)",
            "medication": "Medication ordered",
            "current_medications": "Other current medications",
            "medical_record": "Patient records (free text)",
        }
        help_texts = {
            "medication": "Used to filter the knowledge base, so spell it as the generic name.",
        }
        widgets = {
            "current_medications": forms.Textarea(attrs={"rows": 3}),
            "medical_record": forms.Textarea(attrs={"rows": 12}),
        }
