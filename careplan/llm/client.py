from dataclasses import asdict, dataclass

import anthropic
import yaml
from django.conf import settings

from ..models import GenerationStatus, LLMCall, LLMGeneration
from ..retrieval import gather_evidence, render_references, summarize, trace
from .call_log import add_response, code_hash, record_call
from .prompt_manager import PromptManager
from .render import render_care_plan
from .schema import CarePlan, CarePlanValidationError, validate_care_plan

# The API constrains the answer to this schema while the LLM writes it. It does
# not enforce text length, so the answer is validated as well.
SCHEMA = anthropic.transform_schema(CarePlan)

MAX_TOKENS_CEILING = 32000  # how far a cut-off answer may raise max_tokens
REQUEST_TIMEOUT = 600  # seconds; the SDK wants it explicit for a large max_tokens


@dataclass
class Generation:
    care_plan: str  # plain text; empty unless status is "succeeded"
    status: str
    attempts: list
    model: str
    prompt_version: str
    evidence: dict


def _values(order, references):
    """Prompt variables. Empty optional fields are stated, not left blank, so the
    model can tell "not measured" apart from "measured and normal"."""
    def shown(value, unit=""):
        return f"{value}{unit}" if value not in (None, "") else "not provided"

    return {
        "patient_name": order.patient_name,
        "mrn": order.mrn,
        "primary_diagnosis": order.primary_diagnosis,
        "medication": order.medication,
        "dose": order.dose,
        "age": shown(order.age, " years"),
        "weight_kg": shown(order.weight_kg, " kg"),
        "egfr": shown(order.egfr, " mL/min/1.73 m2"),
        "potassium": shown(order.potassium, " mmol/L"),
        "allergies": shown(order.allergies),
        "current_medications": shown(order.current_medications),
        "medical_record": order.medical_record,
        "references": references,
    }


def _feedback(errors):
    return (
        "Your JSON failed these checks:\n"
        + "\n".join(f"- {error}" for error in errors)
        + "\n\nReturn the complete corrected JSON. Change only what these errors require. "
        "If the record does not contain a value, use null where the schema allows it. "
        "Do not invent a value to pass a check."
    )


def _generate_valid_plan(client, config, prompt, generation):
    """Call the LLM until its answer is a valid CarePlan or the retries run out.

    Returns (plan or None, status, attempts). Network errors and rate limits are
    retried inside the SDK and do not use up these retries. Every call is logged.
    """
    llm = config["llm"]
    max_tokens = llm["max_tokens"]
    messages = [{"role": "user", "content": prompt.user}]
    feedback = ""
    attempts = []

    def record(raw_output, stop_reason, errors):
        attempts.append(
            {"raw_output": raw_output, "stop_reason": stop_reason, "errors": errors}
        )

    for number in range(1, 2 + llm["max_retries"]):
        params = {"max_tokens": max_tokens, "timeout": REQUEST_TIMEOUT}
        with record_call(generation, number, llm["model"], params, feedback) as call:
            feedback = ""
            try:
                # The raw response also says how often the SDK retried.
                raw = client.messages.with_raw_response.create(
                    model=llm["model"],
                    system=prompt.system,
                    messages=messages,
                    output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                    **params,
                )
            except anthropic.APIError as exc:
                error = f"{type(exc).__name__}: {exc}"
                call.outcome = LLMCall.Outcome.API_ERROR
                call.error = error
                call.request_id = getattr(exc, "request_id", None) or ""
                record("", None, [error])
                return None, GenerationStatus.API_FAILED, attempts

            message = raw.parse()
            add_response(call, raw, message, config.get("prices", {}).get(llm["model"]))
            text = "".join(block.text for block in message.content if block.type == "text")

            if message.stop_reason == "refusal":
                call.outcome = LLMCall.Outcome.REFUSED
                record(text, message.stop_reason, ["The model refused to answer."])
                return None, GenerationStatus.API_FAILED, attempts

            if message.stop_reason != "end_turn" or not text:
                # Cut off or empty: there is nothing to correct, so ask again from
                # the same messages instead of sending feedback.
                call.outcome = LLMCall.Outcome.INCOMPLETE
                record(text, message.stop_reason, [f"Incomplete answer ({message.stop_reason})."])
                if message.stop_reason == "max_tokens":
                    max_tokens = min(max_tokens * 2, max(max_tokens, MAX_TOKENS_CEILING))
                continue

            try:
                plan = validate_care_plan(text)
            except CarePlanValidationError as exc:
                call.outcome = LLMCall.Outcome.INVALID
                call.validation_errors = [asdict(error) for error in exc.errors]
                errors = [str(error) for error in exc.errors]
                record(text, message.stop_reason, errors)
                feedback = _feedback(errors)
                messages = [
                    *messages,
                    # The whole content, thinking blocks included: the API requires
                    # them back unchanged.
                    {"role": "assistant", "content": message.content},
                    {"role": "user", "content": feedback},
                ]
                continue

            call.outcome = LLMCall.Outcome.VALID
            record(text, message.stop_reason, [])
            return plan, GenerationStatus.SUCCEEDED, attempts

    return None, GenerationStatus.PARSE_FAILED, attempts


def generate_care_plan(order):
    """Retrieve the evidence, then generate a validated care plan.

    A failed generation is returned, not raised: `status` says what happened,
    `care_plan` is empty and `attempts` holds every raw output. Bugs and a log
    that cannot be written do raise: a care plan without a log cannot be audited.
    """
    config = yaml.safe_load(settings.CONFIG_FILE.read_text(encoding="utf-8"))

    evidence, evidence_status, queries, dropped = gather_evidence(order)
    values = _values(order, render_references(evidence))
    prompt = PromptManager(config["prompts"]).render("care_plan", values)
    generation = LLMGeneration.objects.create(
        order=order,
        prompt_version=prompt.version,
        system_prompt=prompt.system,
        user_prompt=prompt.user,
        retrieval=trace(evidence, evidence_status, queries, dropped),
        config={**config, "output_schema": SCHEMA},
        code_hash=code_hash(),
    )

    plan, status, attempts = _generate_valid_plan(
        anthropic.Anthropic(),  # reads ANTHROPIC_API_KEY from env
        config, prompt, generation,
    )
    return Generation(
        care_plan=render_care_plan(plan, values, grounded=bool(evidence)) if plan else "",
        status=status,
        attempts=attempts,
        model=config["llm"]["model"],
        prompt_version=prompt.version,
        evidence=summarize(evidence, evidence_status, queries),
    )
