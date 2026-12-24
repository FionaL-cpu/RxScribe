from dataclasses import dataclass

import anthropic
import yaml
from django.conf import settings

from ..retrieval import gather_evidence, render_references, summarize
from .prompt_manager import PromptManager


@dataclass
class Generation:
    care_plan: str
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


def generate_care_plan(order):
    """Retrieve the evidence, then call Claude once. Returns a Generation."""
    config = yaml.safe_load(settings.CONFIG_FILE.read_text(encoding="utf-8"))
    model = config["llm"]["model"]

    evidence, status, queries = gather_evidence(order)
    prompt = PromptManager(config["prompts"]).render(
        "care_plan", _values(order, render_references(evidence))
    )

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    message = client.messages.create(
        model=model,
        max_tokens=config["llm"]["max_tokens"],
        system=prompt.system,
        messages=[{"role": "user", "content": prompt.user}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    return Generation(text, model, prompt.version, summarize(evidence, status, queries))
