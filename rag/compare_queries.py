"""How an order should be turned into queries: one, a few, or many.

Throwaway experiment. Four ways to query for the same order, scored the same way,
with the number of chunks each one costs reported next to its score.

Run: docker compose run --rm web python -m rag.compare_queries
     docker compose run --rm web python -m rag.compare_queries --show

Scoring borrows the eval set: a "fact" is one entry under `evidence` in
dapagliflozin_v1.yaml, and it counts as found when a retrieved chunk comes from
a labelled paragraph and contains the labelled quote. Only the dev split is used.

Two caveats. The eval questions were written per care plan section, so they are
closer in shape to the per-section and per-topic queries than to the concatenated
one. And the topic list below was written from the same clinical picture as the
eval questions, so it knows which topics matter, though not which passages answer
them. The last arm uses the eval questions verbatim and is therefore a leaky
upper bound, not a result: it says what this corpus can give at best.
"""

import argparse
from types import SimpleNamespace

from .step4_search import search
from .step5_eval import load_questions, supports

# This experiment decided what careplan/retrieval.py does, so it also measures
# that module's live topic list. rag/ does not otherwise depend on careplan/.
from careplan.retrieval import build_queries

BUDGET = 25  # chunks for the single-query arm, and 5 x 5 for the per-section arm

# A fictional order, the kind the form produces. Not a real patient.
ORDER = {
    "patient_name": "Test Patient",
    "mrn": "00000001",
    "allergies": "",
    "medical_record": "",
    "primary_diagnosis": "type 2 diabetes with chronic kidney disease stage 3b",
    "medication": "dapagliflozin",
    "dose": "10 mg once daily",
    "age": 78,
    "weight_kg": 72,
    "egfr": 38,
    "potassium": 5.2,
    "current_medications": "metformin, lisinopril",
}


def band_egfr(value):
    """Literature states ranges and adjectives, never one patient's number."""
    if value is None:
        return ""
    for low, high, words in [
        (45, 59, "eGFR 45-59 mild to moderate renal impairment"),
        (30, 44, "eGFR 30-44 moderate renal impairment"),
        (20, 29, "eGFR 20-29 severe renal impairment"),
        (0, 19, "eGFR below 20 advanced chronic kidney disease"),
    ]:
        if low <= value <= high:
            return words
    return "normal or mildly reduced kidney function"


def band_potassium(value):
    if value is None:
        return ""
    if value >= 5.5:
        return "hyperkalaemia elevated potassium"
    if value >= 5.0:
        return "potassium at the upper limit of normal"
    if value < 3.5:
        return "hypokalaemia low potassium"
    return ""


def band_age(value):
    return "older adults elderly patients" if value and value >= 75 else ""


def one_query(order):
    """What the order looks like when everything is concatenated."""
    return " ".join(str(v) for v in [
        order["primary_diagnosis"], order["medication"], order["dose"],
        f"eGFR {order['egfr']}", f"potassium {order['potassium']}",
        f"weight {order['weight_kg']} kg", f"age {order['age']}",
        order["current_medications"],
    ])


def section_queries(order):
    """One query per care plan section, with numbers turned into literature wording."""
    return {
        "dose by kidney function":
            f"dose adjustment initiation threshold {band_egfr(order['egfr'])}",
        "monitoring":
            f"monitoring kidney function potassium after starting {band_potassium(order['potassium'])}",
        "contraindications and cautions":
            "contraindications cautions adverse effects ketoacidosis volume depletion "
            + band_age(order["age"]),
        "concomitant medicines":
            f"concomitant use with {order['current_medications']}",
        "treatment goals":
            f"treatment goals cardiorenal outcomes in {order['primary_diagnosis']}",
    }


# One query per clinical question this order raises. Written from the order and
# from what a pharmacist checks for an SGLT2 inhibitor, not from the eval labels.
TOPIC_QUERIES = {
    "initiation threshold": "initiation dose and eGFR threshold for starting",
    "dose at reduced egfr": "dose adjustment eGFR 30-44 moderate renal impairment",
    "early egfr dip": "expected early fall in eGFR after initiation do not stop",
    "continue how long": "continue until dialysis or transplantation declining eGFR",
    "monitoring interval": "how often to check kidney function and potassium",
    "metformin at low egfr": "metformin dose reduction at reduced eGFR",
    "contrast media": "withhold before iodinated contrast media imaging",
    "sick day rules": "temporary discontinuation during acute illness vomiting dehydration",
    "ketoacidosis": "euglycaemic diabetic ketoacidosis ketone monitoring",
    "genital infection": "genital mycotic infection candidiasis balanitis treatment",
    "fournier": "Fournier gangrene necrotising fasciitis of the perineum warning signs",
    "volume depletion": "volume depletion hypotension with diuretics in older adults",
    "ras blockade": "combination with ACE inhibitor or angiotensin receptor blocker",
    "glycaemic target": "HbA1c target in chronic kidney disease stage 3",
    "diet and fasting": "ketogenic diet fasting advice",
}


def dedupe(runs):
    """Merge several result lists, best rank first, one chunk only once."""
    seen, merged = set(), []
    for rank in range(max(len(r) for r in runs)):
        for results in runs:
            if rank < len(results) and results[rank]["chunk_id"] not in seen:
                seen.add(results[rank]["chunk_id"])
                merged.append(results[rank])
    return merged


def facts_found(chunks):
    """Which labelled facts these chunks support, by question section."""
    found = {}
    for q in load_questions("dev"):
        if q["id"].startswith("u"):  # the not-in-corpus questions are not scored
            continue
        for n, fact in enumerate(q["evidence"]):
            key = (q["section"], q["id"], fact["need"])
            found[key] = any(
                supports(c, p) for c in chunks for p in fact["any_of"]
            )
    return found


def report(name, chunks, found, show):
    total = len(found)
    hits = sum(found.values())
    tokens = sum(len(c["text"]) for c in chunks) // 4
    print(f"\n{name}")
    print(f"  {len(chunks)} chunks, {len({c['doc_id'] for c in chunks})} documents, "
          f"~{tokens:,} tokens, {hits}/{total} facts found ({hits / total:.0%})")
    by_section = {}
    for (section, _, _), ok in found.items():
        got, tot = by_section.get(section, (0, 0))
        by_section[section] = (got + ok, tot + 1)
    for section, (got, tot) in sorted(by_section.items()):
        print(f"    {section:<28} {got}/{tot}")
    missed = [k for k, ok in found.items() if not ok]
    if missed:
        print("    missing:")
        for section, qid, need in sorted(missed):
            print(f"      {qid}  {need}")
    if show:
        for n, c in enumerate(chunks, 1):
            print(f"    {n:>2}. {', '.join(c['paragraph_ids']) or c['chunk_id']:<24} "
                  f"{c['section'][:60]}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--show", action="store_true", help="list every chunk retrieved")
    args = parser.parse_args()

    drug = ORDER["medication"]
    sections = section_queries(ORDER)
    questions = [q["query"] for q in load_questions("dev") if not q["id"].startswith("u")]

    print(f"one query:\n  {one_query(ORDER)}\n")
    print(f"per section ({len(sections)} queries):")
    for name, q in sections.items():
        print(f"  [{name}] {q}")
    live = build_queries(SimpleNamespace(**ORDER))
    print(f"\nper topic: {len(TOPIC_QUERIES)} frozen queries, "
          f"{len(live)} from the live list in careplan/retrieval.py")
    print(f"ceiling:   the {len(questions)} eval questions themselves\n")

    arms = {
        "ONE QUERY": [search(one_query(ORDER), drug=drug, k=BUDGET)],
        "PER SECTION": [search(q, drug=drug, k=5) for q in sections.values()],
        "PER TOPIC k=3 (frozen list)": [search(q, drug=drug, k=3) for q in TOPIC_QUERIES.values()],
        "PER TOPIC k=5 (frozen list)": [search(q, drug=drug, k=5) for q in TOPIC_QUERIES.values()],
        "LIVE LIST k=5": [search(q, drug=drug, k=5) for q in live.values()],
        "CEILING (leaky)": [search(q, drug=drug, k=5) for q in questions],
    }
    for name, runs in arms.items():
        chunks = dedupe(runs)
        report(name, chunks, facts_found(chunks), args.show)


if __name__ == "__main__":
    main()
