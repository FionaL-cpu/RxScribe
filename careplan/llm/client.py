import anthropic
import yaml
from django.conf import settings

from .prompt_manager import PromptManager


def generate_care_plan(order):
    """Call Claude synchronously and return (care_plan_text, model, prompt_version)."""
    config = yaml.safe_load(settings.CONFIG_FILE.read_text(encoding="utf-8"))
    model = config["llm"]["model"]

    prompt = PromptManager(config["prompts"]).render(
        "care_plan",
        {
            "patient_name": order.patient_name,
            "mrn": order.mrn,
            "primary_diagnosis": order.primary_diagnosis,
            "medication": order.medication,
            "dose": order.dose,
            "medical_record": order.medical_record,
        },
    )

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    message = client.messages.create(
        model=model,
        max_tokens=config["llm"]["max_tokens"],
        system=prompt.system,
        messages=[{"role": "user", "content": prompt.user}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    return text, model, prompt.version
