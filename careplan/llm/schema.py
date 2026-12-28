"""The structure of a care plan as JSON, and the check that LLM output matches it.

    try:
        plan = validate_care_plan(llm_text)
    except CarePlanValidationError as exc:
        exc.errors  # one FieldError per problem: which field, what went wrong

This checks structure only. A plan that passes can still be clinically wrong.
"""

import re
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError


def _reject_bool(value):
    # Python treats True as 1, so without this `"age": true` would become age 1.
    if isinstance(value, bool):
        raise ValueError("expected a number, got a boolean")
    return value


Text = Annotated[str, Field(min_length=1)]
NotBool = BeforeValidator(_reject_bool)


class _Section(BaseModel):
    model_config = ConfigDict(
        # An unknown key is an error, not ignored: silently dropping a section
        # the LLM wrote would lose clinical content.
        extra="forbid",
        str_strip_whitespace=True,
        coerce_numbers_to_str=True,
        allow_inf_nan=False,
    )


# No field has a default, so every key must be present; null means "nothing to
# say" or "not provided". That separates a value nobody measured from one the
# LLM forgot.


class Problem(_Section):
    description: Text
    evidence: Text | None  # what in the patient record supports it


class Goal(_Section):
    description: Text
    target: Text | None  # measurable, e.g. "HbA1c < 7%"
    timeframe: Text | None  # e.g. "12 weeks"


class Intervention(_Section):
    action: Text
    rationale: Text | None
    frequency: Text | None


class MonitoringItem(_Section):
    parameter: Text  # what to check, e.g. "Serum potassium"
    frequency: Text | None
    threshold: Text | None  # when to act, e.g. "> 5.5 mmol/L"
    rationale: Text | None  # e.g. the drug-renal concern behind it


class PatientSummary(_Section):
    overview: Text
    # Ranges match the Order model.
    age: Annotated[int, Field(ge=0, le=120), NotBool] | None
    weight_kg: Annotated[float, Field(ge=1, le=400), NotBool] | None
    egfr: Annotated[int, Field(ge=0, le=200), NotBool] | None
    potassium: Annotated[float, Field(ge=1.0, le=9.9), NotBool] | None
    allergies: Text | None


class CarePlan(_Section):
    problems: list[Problem] = Field(min_length=1)
    goals: list[Goal] = Field(min_length=1)
    interventions: list[Intervention] = Field(min_length=1)
    monitoring_plan: list[MonitoringItem] = Field(min_length=1)
    patient_summary: PatientSummary


@dataclass(frozen=True)
class FieldError:
    field: str  # e.g. "goals[0].description"; "(root)" for the whole document
    code: str  # pydantic's error type, e.g. "missing", "int_parsing"
    message: str
    received: Any = None  # the offending value; None when the field is missing

    def __str__(self):
        if self.code in ("missing", "json_invalid"):
            return f"{self.field}: {self.message}"
        return f"{self.field}: {self.message} (received {self.received!r:.100})"


class CarePlanValidationError(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__(
            f"{len(errors)} invalid field(s) in care plan:\n"
            + "\n".join(f"- {error}" for error in errors)
        )


def _path(loc):
    path = ""
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path.lstrip(".") or "(root)"


def _field_error(error):
    code = error["type"]
    # For these two, pydantic's input is the whole parent object or document.
    received = None if code in ("missing", "json_invalid") else error["input"]
    return FieldError(_path(error["loc"]), code, error["msg"], received)


def _strip_code_fence(text):
    """LLMs often wrap JSON in ```json ... ``` even when told not to."""
    match = re.fullmatch(r"\s*```(?:json)?\s*\n(.*)\n\s*```\s*", text, re.DOTALL | re.IGNORECASE)
    return match.group(1) if match else text


def validate_care_plan(raw: str | dict) -> CarePlan:
    """Check LLM output, given as JSON text or as an already parsed dict.

    Safe conversions are applied ("58" becomes 58). Raises
    CarePlanValidationError listing every bad field, not just the first.
    """
    try:
        if isinstance(raw, str):
            return CarePlan.model_validate_json(_strip_code_fence(raw))
        return CarePlan.model_validate(raw)
    except ValidationError as exc:
        raise CarePlanValidationError([_field_error(e) for e in exc.errors()]) from exc
