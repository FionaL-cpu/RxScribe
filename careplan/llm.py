import os

import anthropic

SYSTEM_PROMPT = """You are a clinical pharmacist at a specialty pharmacy.
Write a pharmacist care plan for the patient described by the user.

Output plain text with exactly these four sections, in this order:
Problem list
Goals
Pharmacist interventions
Monitoring plan

In the Monitoring plan, point out any drug-renal, drug-electrolyte, or drug-allergy
concerns you see. End with the line:
"For pharmacist review. Not a final clinical judgment."
"""


def build_user_prompt(order):
    return f"""Patient name: {order.patient_name}
MRN: {order.mrn}
Primary diagnosis: {order.primary_diagnosis}
Medication: {order.medication}
Dose: {order.dose}

Patient records:
{order.medical_record}
"""


def generate_care_plan(order):
    """Call Claude synchronously and return (care_plan_text, model_name)."""
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    message = client.messages.create(
        model=model,
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": build_user_prompt(order)}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    return text, model
