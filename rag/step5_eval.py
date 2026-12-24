"""Step 5: measure retrieval against the eval set.

Run: python -m rag.step5_eval --check               verify that every label exists in the corpus
     python -m rag.step5_eval                       score the default retriever on the dev questions
     python -m rag.step5_eval --retriever bm25      one named retriever (see RETRIEVERS below)
     python -m rag.step5_eval --compare             every retriever, one line each
     python -m rag.step5_eval --save "hybrid, MiniLM"   also add the scores to results.jsonl
     python -m rag.step5_eval --history             show all saved runs and the change between them
     python -m rag.step5_eval --split test          held-out questions: use once, at the end

Metrics, averaged over questions:
  recall@k   share of the needed facts found in the first k results (main metric: recall@10)
  MRR        1 / rank of the first useful result; 1.0 means it is always first
"""

import argparse
import json
import re
from datetime import date

import yaml

from .settings import CHUNKS_FILE, ROOT

EVAL_FILE = ROOT / "rag" / "eval" / "dapagliflozin_v1.yaml"
RESULTS_FILE = ROOT / "rag" / "eval" / "results.jsonl"
DEPTH = 50  # how far down to look when reporting ranks

# The named variants compared in the thread. Each one is a set of arguments to
# step4_search.search, so adding a variant is one line.
RETRIEVERS = {
    "bm25": {"retriever": "bm25"},
    "bm25-keep-drug-name": {"retriever": "bm25", "keep_drug_name": True},
    "dense": {"retriever": "dense"},
    "dense-keep-drug-name": {"retriever": "dense", "keep_drug_name": True},
    "hybrid": {"retriever": "hybrid"},
    "hybrid-keep-drug-name": {"retriever": "hybrid", "keep_drug_name": True},
}


def squash(text):
    return re.sub(r"\s+", " ", text)


def supports(chunk, passage):
    """True if the chunk comes from a labelled paragraph AND contains the quote."""
    return bool(set(passage["paragraphs"]) & set(chunk["paragraph_ids"])) and (
        squash(passage["quote"]) in squash(chunk["text"])
    )


def first_rank(results, fact):
    for rank, chunk in enumerate(results, 1):
        if any(supports(chunk, p) for p in fact["any_of"]):
            return rank
    return None


def load_questions(split=None):
    questions = yaml.safe_load(EVAL_FILE.read_text(encoding="utf-8"))["questions"]
    return [q for q in questions if split in (None, q["split"])]


def check():
    """Every (paragraph, quote) pair must be found in at least one chunk."""
    with CHUNKS_FILE.open(encoding="utf-8") as f:
        chunks = [json.loads(line) for line in f]
    total, bad = 0, 0
    for q in load_questions():
        for fact in q["evidence"]:
            for passage in fact["any_of"]:
                for pid in passage["paragraphs"]:
                    total += 1
                    one = {**passage, "paragraphs": [pid]}
                    if not any(supports(c, one) for c in chunks):
                        bad += 1
                        print(f"NOT FOUND {q['id']} {pid}: {passage['quote']}")
    questions = load_questions()
    reviewed = sum(q["reviewed"] for q in questions)
    print(f"{total - bad}/{total} labels found in the corpus. {reviewed}/{len(questions)} questions reviewed.")
    return bad == 0


def evaluate(retriever, split, guidelines_only=False):
    from .step4_search import search  # imported here so --check needs no database

    rows = []
    for q in load_questions(split):
        if not q["evidence"]:
            continue
        results = search(q["query"], drug=q["drug"], guidelines_only=guidelines_only,
                         k=DEPTH, **RETRIEVERS[retriever])
        rows.append({"id": q["id"], "query": q["query"],
                     "ranks": [first_rank(results, fact) for fact in q["evidence"]]})

    def mean(values):
        values = list(values)
        return round(sum(values) / len(values), 3)

    def recall(k):
        return mean(sum(r is not None and r <= k for r in row["ranks"]) / len(row["ranks"]) for row in rows)

    best = [min((r for r in row["ranks"] if r), default=None) for row in rows]
    scores = {"recall@5": recall(5), "recall@10": recall(10), "recall@20": recall(20),
              "MRR": mean(1 / b if b else 0 for b in best)}
    return scores, rows


def history():
    if not RESULTS_FILE.exists():
        raise SystemExit("No saved runs yet. Use --save.")
    runs = [json.loads(line) for line in RESULTS_FILE.read_text(encoding="utf-8").splitlines()]
    first = {}  # the first run of each split is the baseline
    for run in runs:
        base = first.setdefault(run["split"], run)["scores"]
        parts = [f"{m} {v:.3f} ({v - base[m]:+.3f})" for m, v in run["scores"].items()]
        print(f"{run['date']}  {run['split']:<4}  {run['label']:<28} " + "  ".join(parts))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--retriever", choices=RETRIEVERS, default="hybrid")
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--guidelines", action="store_true")
    parser.add_argument("--save", metavar="LABEL")
    args = parser.parse_args()
    if args.history:
        return history()
    if args.check:
        raise SystemExit(0 if check() else 1)
    if args.compare:
        print(f"{args.split} split\n")
        for name in RETRIEVERS:
            scores, rows = evaluate(name, args.split, args.guidelines)
            print(f"  {name:<22} " + "   ".join(f"{m} {v:.3f}" for m, v in scores.items()))
        return

    scores, rows = evaluate(args.retriever, args.split, args.guidelines)
    print(f"{args.retriever}, {args.split}, {len(rows)} questions; rank of each needed fact (- = not in top {DEPTH})\n")
    for row in rows:
        ranks = ", ".join(str(r) if r else "-" for r in row["ranks"])
        flag = "  " if all(r and r <= 10 for r in row["ranks"]) else "! "
        print(f"{flag}{row['id']}  {ranks:<10} {row['query']}")
    print("\n" + "   ".join(f"{m} {v:.3f}" for m, v in scores.items()))
    if args.save:
        run = {"date": date.today().isoformat(), "label": args.save, "retriever": args.retriever,
               "split": args.split, "guidelines_only": args.guidelines, "scores": scores,
               "ranks": {row["id"]: row["ranks"] for row in rows}}
        with RESULTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(run) + "\n")
        print(f"saved to {RESULTS_FILE}")


if __name__ == "__main__":
    main()
