"""Turn a validated care plan into the plain text that is shown and stored."""

NO_REFERENCES = (
    "No references were retrieved. Every clinical statement below is unverified "
    "model knowledge and must be checked in full."
)
DISCLAIMER = "For pharmacist review. Not a final clinical judgment."


def _item(text, **details):
    """One bullet, with a line under it for each detail that is not null."""
    lines = [f"- {text}"]
    lines += [f"  {label.capitalize()}: {value}" for label, value in details.items() if value]
    return "\n".join(lines)


def _value(label, value, unit=""):
    return f"{label}: " + ("not provided" if value is None else f"{value}{unit}")


def render_care_plan(plan, grounded):
    """The two warnings are added here so they never depend on the LLM."""
    summary = plan.patient_summary
    sections = [
        ("Patient summary", [
            summary.overview,
            _value("Age", summary.age, " years"),
            _value("Weight", summary.weight_kg, " kg"),
            _value("eGFR", summary.egfr, " mL/min/1.73 m2"),
            _value("Potassium", summary.potassium, " mmol/L"),
            _value("Allergies", summary.allergies),
        ]),
        ("Problem list", [_item(p.description, evidence=p.evidence) for p in plan.problems]),
        ("Goals", [
            _item(g.description, target=g.target, timeframe=g.timeframe) for g in plan.goals
        ]),
        ("Pharmacist interventions", [
            _item(i.action, rationale=i.rationale, frequency=i.frequency)
            for i in plan.interventions
        ]),
        ("Monitoring plan", [
            _item(m.parameter, frequency=m.frequency, threshold=m.threshold, rationale=m.rationale)
            for m in plan.monitoring_plan
        ]),
    ]
    blocks = [f"{title}\n" + "\n".join(lines) for title, lines in sections]
    if not grounded:
        blocks.insert(0, NO_REFERENCES)
    return "\n\n".join([*blocks, DISCLAIMER])
