from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class GenerationStatus(models.TextChoices):
    """How generating the care plan went. Not the review state (draft, signed)."""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    PARSE_FAILED = "parse_failed"  # the LLM answered, but never with a valid plan
    API_FAILED = "api_failed"  # the call failed, or the LLM refused


class Order(models.Model):
    patient_name = models.CharField(max_length=200)
    mrn = models.CharField(max_length=20)
    primary_diagnosis = models.CharField(max_length=200)
    medication = models.CharField(max_length=200)
    dose = models.CharField(max_length=100)

    # Optional structured values. They are optional because a pharmacy does not
    # always have them, and the prompt has to work without them. They are
    # separate fields rather than free text because retrieval reads them: an
    # eGFR parsed out of a paragraph by a regular expression is a silent error
    # that points the search at the wrong band.
    age = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MaxValueValidator(120)], help_text="years"
    )
    weight_kg = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(400)], help_text="kg",
    )
    egfr = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MaxValueValidator(200)],
        verbose_name="eGFR", help_text="mL/min/1.73 m²",
    )
    potassium = models.DecimalField(
        max_digits=3, decimal_places=1, null=True, blank=True,
        validators=[MinValueValidator(1.0), MaxValueValidator(9.9)], help_text="mmol/L",
    )
    allergies = models.CharField(max_length=300, blank=True)
    current_medications = models.TextField(blank=True, help_text="one per line, or comma separated")

    medical_record = models.TextField()

    care_plan = models.TextField(blank=True)
    generation_status = models.CharField(
        max_length=20, choices=GenerationStatus.choices, default=GenerationStatus.PENDING
    )
    # One entry per LLM call: raw output, stop reason and errors. All are kept,
    # including the failed ones, so a parse_failed order can be investigated.
    attempts = models.JSONField(default=list, blank=True)
    model_used = models.CharField(max_length=100, blank=True)
    prompt_version = models.CharField(max_length=50, blank=True, default="")
    # Which queries ran and which passages came back. Without this a care plan
    # cannot be explained after the fact, and citations cannot be checked.
    evidence = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.mrn} {self.medication}"

    @property
    def evidence_status(self):
        return self.evidence.get("status", "")

    @property
    def is_grounded(self):
        return self.evidence_status == "ok"
