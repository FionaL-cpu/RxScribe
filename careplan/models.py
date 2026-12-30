import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class GenerationStatus(models.TextChoices):
    """How generating the care plan went. Not the review state (draft, signed)."""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    PARSE_FAILED = "parse_failed"  # the LLM answered, but never with a valid plan
    API_FAILED = "api_failed"  # the call failed, or the LLM refused
    TOOL_LIMIT = "tool_limit"  # the LLM still asked for tools after the last allowed round
    INTERNAL_ERROR = "internal_error"  # a bug, or the LLM log could not be written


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


class LabResult(models.Model):
    """One past lab result, read by the get_lab_history tool.

    There is no form for these yet. The fixture demo_labs has fictional ones.
    """

    class Test(models.TextChoices):
        EGFR = "egfr"
        POTASSIUM = "potassium"
        WEIGHT_KG = "weight_kg"
        CREATININE = "creatinine"
        HBA1C = "hba1c"

    # One unit per test, so that values of the same test can always be compared.
    UNITS = {
        Test.EGFR: "mL/min/1.73 m2",
        Test.POTASSIUM: "mmol/L",
        Test.WEIGHT_KG: "kg",
        Test.CREATININE: "mg/dL",
        Test.HBA1C: "%",
    }

    mrn = models.CharField(max_length=20)  # there is no patient table to refer to
    test = models.CharField(max_length=20, choices=Test.choices)
    value = models.DecimalField(max_digits=6, decimal_places=2)
    date = models.DateField()
    source = models.CharField(max_length=100)  # where the value came from

    class Meta:
        ordering = ["-date", "-pk"]
        indexes = [models.Index(fields=["mrn", "test", "-date"])]

    @property
    def unit(self):
        return self.UNITS[self.test]

    @classmethod
    def history(cls, mrn, test, since=None, limit=5):
        """Results of one test as plain dicts, newest first."""
        results = cls.objects.filter(mrn=mrn, test=test)
        if since:
            results = results.filter(date__gte=since)
        return [
            {"date": r.date.isoformat(), "value": float(r.value), "unit": r.unit, "source": r.source}
            for r in results[:limit]
        ]


class LLMGeneration(models.Model):
    """One run of generate_care_plan: everything its LLM calls share.

    Append-only, like LLMCall: a Postgres trigger (migration 0006) rejects UPDATE
    and DELETE. Holds the full patient record, inside user_prompt.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="llm_generations")
    prompt_version = models.CharField(max_length=50)
    system_prompt = models.TextField()
    user_prompt = models.TextField()
    retrieval = models.JSONField()  # every query and candidate, see retrieval.trace
    config = models.JSONField()  # config.yaml plus the JSON schema sent to the API
    code_hash = models.CharField(max_length=64)  # says that the code changed, not how
    created_at = models.DateTimeField(auto_now_add=True)


class LLMCall(models.Model):
    """One API call. Written once, when the call has ended. Never updated."""

    class Outcome(models.TextChoices):
        VALID = "valid"
        INVALID = "invalid"  # failed validation
        TOOL_USE = "tool_use"  # asked for tools, which were run
        TOOL_LIMIT = "tool_limit"  # asked for tools once too often; they were not run
        INCOMPLETE = "incomplete"  # cut off or empty
        REFUSED = "refused"
        API_ERROR = "api_error"
        INTERNAL_ERROR = "internal_error"  # our own code failed

    generation = models.ForeignKey(LLMGeneration, on_delete=models.PROTECT, related_name="calls")
    attempt_number = models.PositiveSmallIntegerField()
    outcome = models.CharField(max_length=20, choices=Outcome.choices)

    model_requested = models.CharField(max_length=100)
    model_returned = models.CharField(max_length=100, blank=True)
    request_params = models.JSONField()  # all but the prompt and the schema
    # The message added before this call. The full input of a later call is the
    # generation's prompt plus the earlier responses, tool results and feedback.
    feedback = models.TextField(blank=True)

    message_id = models.CharField(max_length=100, blank=True)
    request_id = models.CharField(max_length=100, blank=True)
    stop_reason = models.CharField(max_length=50, blank=True)
    response = models.JSONField(null=True)  # the whole API response
    validation_errors = models.JSONField(default=list)
    error = models.TextField(blank=True)

    input_tokens = models.PositiveIntegerField(null=True)
    output_tokens = models.PositiveIntegerField(null=True)
    thinking_tokens = models.PositiveIntegerField(null=True)
    cache_read_tokens = models.PositiveIntegerField(null=True)
    cache_write_tokens = models.PositiveIntegerField(null=True)
    prices = models.JSONField(null=True)  # USD per million tokens at the time
    cost_usd = models.DecimalField(max_digits=10, decimal_places=6, null=True)

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    # Retries the SDK made by itself, which make one call look slow.
    sdk_retries = models.PositiveSmallIntegerField(null=True)

    class Meta:
        ordering = ["generation", "attempt_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["generation", "attempt_number"], name="llmcall_one_row_per_attempt"
            )
        ]


class LLMToolCall(models.Model):
    """One tool the LLM called, and what it was told. Append-only, like LLMCall."""

    call = models.ForeignKey(LLMCall, on_delete=models.PROTECT, related_name="tool_calls")
    tool_use_id = models.CharField(max_length=100)
    name = models.CharField(max_length=100)
    input = models.JSONField()
    result = models.TextField()  # exactly what was sent back, the error text included
    is_error = models.BooleanField()
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()

    class Meta:
        ordering = ["call", "pk"]
