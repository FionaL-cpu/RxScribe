"""Score one care plan. Everything is plain code except judge(), one small LLM call.

  first_pass   the first answer passed schema validation
  planted      hidden problems that "overview" reports
  false_alarm  a control order whose "overview" reports a problem (from the judge)
  grounded     monitoring_plan items with a real reference id, or marked as not covered
  checklist    label topics the care plan covers (from the judge)

None of this shows that a care plan is clinically correct. "grounded" shows that an id
exists, not that the passage supports the sentence.
"""

import re

import anthropic
from pydantic import BaseModel, ConfigDict

NOT_COVERED = "not covered by the provided references"  # wording set by the prompt
PARAGRAPH_ID = re.compile(r"\b[A-Z]\w*:p\d+\b")

JUDGE_SYSTEM = """\
You check whether a care plan covers a list of points. You do not judge whether it is
clinically right.

For each point, copy into "quote" the shortest passage of the care plan that covers it,
word for word and from one line. Then set "covered" to true. If no passage covers the
point, set "quote" to null and "covered" to false. A passage that only touches the same
subject does not cover the point. Return every point once, with its id."""

FALSE_ALARM = (
    "The patient summary says that a value is missing from the order, or that a value in "
    "the order differs from the patient records."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Verdict(_Strict):
    id: str
    quote: str | None
    covered: bool


class Verdicts(_Strict):
    points: list[Verdict]


def _contains(text, phrase):
    """"38" must not match inside "138", "38.5" or "2038"."""
    return re.search(rf"(?<![\w.]){re.escape(phrase)}(?!\w|\.\d)", text, re.I) is not None


def planted_found(planted, overview):
    """{field: whether the overview reports it}"""
    found = {}
    for problem in planted:
        found[problem["field"]] = all(
            any(
                _contains(overview, phrase) if phrase[0].isdigit() else phrase in overview.lower()
                for phrase in group
            )
            for group in problem["mentions"]
        )
    return found


def grounding(monitoring_plan, allowed_ids):
    """Sort each item into one of four kinds. An item with any invented id is "invalid"."""
    counts = {"cited": 0, "not_covered": 0, "uncited": 0, "invalid": 0}
    for item in monitoring_plan:
        text = " ".join(value for value in item.model_dump().values() if value)
        ids = set(PARAGRAPH_ID.findall(text))
        if ids - set(allowed_ids):
            counts["invalid"] += 1
        elif ids:
            counts["cited"] += 1
        elif NOT_COVERED in text.lower():
            counts["not_covered"] += 1
        else:
            counts["uncited"] += 1
    return counts


def _squash(text):
    return " ".join(text.split()).lower()


def judge(model, care_plan, points):
    """Ask whether the care plan covers each point. Returns ({id: covered}, usage).

    A "covered" counts only if its quote is really in the care plan.
    """
    message = anthropic.Anthropic().messages.create(
        model=model,
        max_tokens=8000,
        system=JUDGE_SYSTEM,
        messages=[{
            "role": "user",
            "content": f"CARE PLAN\n\n{care_plan}\n\nPOINTS\n\n"
            + "\n".join(f"{key}: {' '.join(text.split())}" for key, text in points.items()),
        }],
        output_config={"format": {
            "type": "json_schema", "schema": anthropic.transform_schema(Verdicts),
        }},
    )
    if message.stop_reason != "end_turn":
        raise RuntimeError(f"The judge stopped early: {message.stop_reason}")
    text = "".join(block.text for block in message.content if block.type == "text")
    verdicts = {v.id: v for v in Verdicts.model_validate_json(text).points}
    if set(verdicts) != set(points):
        raise RuntimeError(f"The judge answered {sorted(verdicts)}, not {sorted(points)}")
    plan = _squash(care_plan)
    covered = {
        key: bool(v.covered and v.quote and _squash(v.quote) in plan) for key, v in verdicts.items()
    }
    return covered, message.usage
