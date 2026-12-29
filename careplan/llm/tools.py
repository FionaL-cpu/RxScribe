"""The tools the LLM may call while it writes a care plan.

    toolbox = Toolbox(order, can_search=True)
    toolbox.definitions                  # goes into messages.create(tools=...)
    toolbox.run(block.name, block.input) # -> (text for the tool_result, is_error)

Every tool only reads. None takes a patient or order id: the order is bound here,
so the LLM cannot ask about another patient.
"""

import json
import re
from datetime import date
from typing import Annotated, Literal

import anthropic
from pydantic import BaseModel, ConfigDict, Field

from rag.lexicon import DRUG_CLASS

from ..models import LabResult
from ..retrieval import Evidence, render_passage

KG_PER_LB = 0.45359237
NO_ALLERGY = re.compile(r"(none|no|nil)( known)?( drug)?( allerg(y|ies))?|nkd?a", re.I)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchGuidelines(_Input):
    query: str = Field(min_length=1, description=(
        "One clinical question, in the wording a guideline would use. Do not put a patient's "
        "exact number in it: guidelines write 'eGFR 30-59' or 'moderately reduced kidney "
        "function', so 'eGFR 38' finds nothing. Do not repeat the drug name here."
    ))
    drug: Literal[tuple(sorted(DRUG_CLASS))] = Field(description=(
        "Generic name of the medicine the question is about. Passages about its class are included."
    ))
    k: int = Field(ge=1, le=10, description="How many passages to return. 5 is a good start.")


class GetLabHistory(_Input):
    test: Literal[tuple(LabResult.Test.values)]
    since: date | None = Field(description="Only results from this date on. null for no limit.")
    limit: int = Field(ge=1, le=20, description="How many results, newest first. 5 is a good start.")


Quote = Annotated[str, Field(min_length=1, description=(
    "The words of the patient records that state this value, copied exactly."
))]


class RecordNumber(_Input):
    value: float = Field(description="The most recent value in the patient records.")
    quote: Quote


class RecordWeight(RecordNumber):
    unit: Literal["kg", "lb"] = Field(description="The unit the records use. Do not convert.")


class RecordText(_Input):
    value: str = Field(min_length=1, description="The allergies as the patient records state them.")
    quote: Quote


class CompareOrderToRecords(_Input):
    """What the patient records say. null means the records do not state the value."""

    age: RecordNumber | None
    weight_kg: RecordWeight | None
    egfr: RecordNumber | None
    potassium: RecordNumber | None
    allergies: RecordText | None


def _squash(text):
    return " ".join(text.split()).lower()


def _status(field, form_value, item):
    if item is None:
        return "missing_in_records"
    if form_value in (None, ""):
        return "missing_in_order"
    if field != "allergies":
        value = item.value * KG_PER_LB if getattr(item, "unit", "") == "lb" else item.value
        # Both form fields with a decimal keep one decimal place.
        return "match" if abs(float(form_value) - value) < 0.051 else "differs"

    form, record = (_squash(text).rstrip(".") for text in (form_value, item.value))
    if form == record:
        return "match"
    none_in_form, none_in_record = (bool(NO_ALLERGY.fullmatch(text)) for text in (form, record))
    if none_in_form or none_in_record:
        return "match" if none_in_form and none_in_record else "differs"
    # Code cannot tell whether two descriptions of an allergy mean the same.
    return "needs_judgement"


class Toolbox:
    def __init__(self, order, can_search):
        self.order = order
        self.found = {}  # chunk_id -> Evidence, for the record on the order
        # name -> (input model, function, description)
        self.tools = {
            "get_lab_history": (GetLabHistory, self.get_lab_history, (
                "Earlier lab results of this patient, newest first. Use it when the dose or "
                "the monitoring of a medicine depends on how a value has changed."
            )),
            "compare_order_to_records": (CompareOrderToRecords, self.compare_order_to_records, (
                "Compare the order form with the patient records. You read the values from the "
                "records and quote them; the code checks each quote and does the comparison. "
                "Returns form_value, record_value and status for each field: match, differs, "
                "missing_in_order, missing_in_records, or needs_judgement (two allergy texts "
                "that you must compare by meaning)."
            )),
        }
        if can_search:
            self.tools["search_guidelines"] = (SearchGuidelines, self.search_guidelines, (
                "Search the clinical guidelines and papers. Returns passages, each with the id "
                "to cite in square brackets. If nothing useful comes back, try other wording."
            ))

    @property
    def definitions(self):
        return [
            {"name": name, "description": description, "strict": True,
             "input_schema": anthropic.transform_schema(model)}
            for name, (model, _, description) in self.tools.items()
        ]

    def run(self, name, tool_input):
        """Return (text, is_error). Never raises: the LLM is told what went wrong.

        SystemExit is in the list because rag.step4_search raises it when the
        embeddings are missing, and `except Exception` does not catch it.
        """
        try:
            if name not in self.tools:
                raise ValueError(f"There is no tool named {name!r}.")
            model, function, _ = self.tools[name]
            # strict does not enforce ranges and lengths, so the input is checked again.
            return function(model.model_validate(tool_input)), False
        except (Exception, SystemExit) as exc:
            return f"{type(exc).__name__}: {exc}", True

    def search_guidelines(self, args):
        from rag.step4_search import search  # needs torch, so not at the top

        passages = []
        for row in search(args.query, drug=args.drug, k=args.k):
            passage = Evidence(
                chunk_id=row["chunk_id"], doc_id=row["doc_id"], doc_type=row["doc_type"],
                title=row["title"], section=row["section"],
                paragraph_ids=list(row["paragraph_ids"]), text=row["text"],
                score=float(row["score"]), by_tool=True,
            )
            passages.append(passage)
            topic = f"search_guidelines: {args.query} ({args.drug})"
            topics = self.found.setdefault(passage.chunk_id, passage).topics
            if topic not in topics:
                topics.append(topic)
        if not passages:
            return "No passages matched. Try other wording, or state that this is not covered."
        return "\n\n".join(render_passage(p) for p in passages)

    def get_lab_history(self, args):
        results = LabResult.objects.filter(mrn=self.order.mrn, test=args.test)
        if args.since:
            results = results.filter(date__gte=args.since)
        rows = [
            {"date": r.date.isoformat(), "value": float(r.value), "unit": r.unit, "source": r.source}
            for r in results[:args.limit]
        ]
        if not rows:
            return (
                "No results on file for this request. That does not mean the test was never "
                "done: the patient records may still mention it."
            )
        return json.dumps(rows)

    def compare_order_to_records(self, args):
        records = _squash(self.order.medical_record)
        result = {}
        for field in CompareOrderToRecords.model_fields:
            item = getattr(args, field)
            if item is not None:
                if _squash(item.quote) not in records:
                    raise ValueError(f"{field}: the quote is not in the patient records. Copy it exactly.")
                numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", item.quote)]
                if field != "allergies" and item.value not in numbers:
                    raise ValueError(f"{field}: the quote does not contain {item.value:g}.")
            form_value = getattr(self.order, field)
            result[field] = {
                "form_value": None if form_value in (None, "") else str(form_value),
                "record_value": item and (f"{item.value:g} {item.unit}" if field == "weight_kg"
                                          else item.value),
                "status": _status(field, form_value, item),
            }
        return json.dumps(result)
