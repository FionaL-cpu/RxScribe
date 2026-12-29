"""Measure the active care plan prompt on the fixed cases in careplan/evals/cases.yaml.

python manage.py eval_prompt --case conflict-egfr   one case, about $0.16, not saved
python manage.py eval_prompt                        all cases, about $1, saved
python manage.py eval_prompt --score 12 13 14       score orders that already exist, almost free
python manage.py eval_prompt --history              compare the saved runs

Each case is submitted through the order form, so it follows the same path as a real
order. The orders stay in the database, named "EVAL <case>", with their call logs.
"""

import hashlib
import json
from collections import Counter
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import yaml
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import Client

from careplan.evals import scoring
from careplan.llm.schema import validate_care_plan
from careplan.models import GenerationStatus, LLMCall, Order
from careplan.retrieval import gather_evidence

FOLDER = settings.BASE_DIR / "careplan" / "evals"
RESULTS_FILE = FOLDER / "results.jsonl"
PREFIX = "EVAL "
# Any other status, such as a failed API call, says nothing about the prompt.
SCORED = (GenerationStatus.SUCCEEDED, GenerationStatus.PARSE_FAILED, GenerationStatus.TOOL_LIMIT)
DRUG = {"medication": "dapagliflozin", "dose": "10 mg once daily", "mrn": "00000000"}


def generate(case):
    """Submit the order form and return the saved order."""
    form = {"patient_name": PREFIX + case["id"], **DRUG, **case["order"]}
    page = Client(headers={"host": "localhost"}).post("/", form)
    if page.status_code != 302:
        raise CommandError(f"{case['id']}: the order form rejected the case.")
    return Order.objects.get(pk=page.url.rstrip("/").split("/")[-1])


def score(case, order, checklist, judge_model, prices):
    if order.generation_status not in SCORED:
        raise CommandError(
            f"Order {order.pk} is {order.generation_status}. That says nothing about the "
            "prompt, so this run is not scored."
        )
    if not order.is_grounded:
        raise CommandError(f"Order {order.pk} has no references: {order.evidence_status}")

    generation = order.llm_generations.get()
    calls = list(generation.calls.all())
    first_answer = next(call for call in calls if call.outcome != LLMCall.Outcome.TOOL_USE)
    points = {key: text for key, text in checklist.items() if key not in case["skip"]}
    row = {
        "order": order.pk,
        "first_pass": first_answer.outcome == LLMCall.Outcome.VALID,
        "output_tokens": sum(call.output_tokens or 0 for call in calls),
        "cost_usd": float(sum(call.cost_usd or 0 for call in calls)),
        "false_alarm": False,
        "judge_cost_usd": 0.0,
    }
    if order.generation_status != GenerationStatus.SUCCEEDED:
        # No care plan counts as having found and covered nothing.
        return "", {
            **row, "planted": {p["field"]: False for p in case["planted"]},
            "grounded": {}, "checklist": dict.fromkeys(points, False),
        }

    plan = validate_care_plan(order.attempts[-1]["raw_output"])
    overview = plan.patient_summary.overview
    allowed = {i for chunk in order.evidence["chunks"] for i in chunk["paragraph_ids"]}
    control = not case["planted"]
    asked = {**points, "false_alarm": scoring.FALSE_ALARM} if control else points
    covered, usage = scoring.judge(judge_model, order.care_plan, asked)
    price = prices[judge_model]
    row["false_alarm"] = covered.pop("false_alarm", False)
    row["judge_cost_usd"] = float(
        (usage.input_tokens * Decimal(str(price["input"]))
         + usage.output_tokens * Decimal(str(price["output"]))) / 1_000_000
    )
    return overview, {
        **row,
        "planted": scoring.planted_found(case["planted"], overview),
        "grounded": scoring.grounding(plan.monitoring_plan, allowed),
        "checklist": covered,
    }


def summarize(rows):
    """Each metric as [passed, total], plus tokens and cost per care plan."""
    rows = list(rows)
    kinds = sum((Counter(row["grounded"]) for row in rows), Counter())

    def share(key):
        values = [value for row in rows for value in row[key].values()]
        return [sum(values), len(values)]

    return {
        "first_pass": [sum(row["first_pass"] for row in rows), len(rows)],
        "planted": share("planted"),
        "false_alarms": [sum(row["false_alarm"] for row in rows),
                         sum(not row["planted"] for row in rows)],
        "grounded": [kinds["cited"] + kinds["not_covered"], sum(kinds.values())],
        "grounded_kinds": dict(kinds),
        "checklist": share("checklist"),
        "output_tokens": round(sum(row["output_tokens"] for row in rows) / len(rows)),
        "cost_usd": round(sum(row["cost_usd"] for row in rows) / len(rows), 4),
    }


def setup_id(orders, judge_model):
    """Runs are only comparable when everything but the prompt was the same."""
    parts = [(FOLDER / "cases.yaml").read_text(encoding="utf-8"),
             (FOLDER / "scoring.py").read_text(encoding="utf-8"), judge_model]
    for order in orders:
        parts += [order.model_used, *(
            # What the LLM searched for itself is a result of the prompt, not of the setup.
            c["chunk_id"] for c in order.evidence["chunks"] if not c.get("by_tool")
        )]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:8]


class Command(BaseCommand):
    help = "Measure the active care plan prompt on fixed cases. Calls the paid API."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--case", help="run one case and do not save the result")
        group.add_argument("--score", nargs="+", type=int, metavar="ORDER_ID",
                           help="score existing EVAL orders instead of generating new ones")
        group.add_argument("--history", action="store_true", help="compare the saved runs")

    def handle(self, **options):
        if options["history"]:
            return self.history()
        config = yaml.safe_load(settings.CONFIG_FILE.read_text(encoding="utf-8"))
        data = yaml.safe_load((FOLDER / "cases.yaml").read_text(encoding="utf-8"))
        judge_model = config["eval"]["judge_model"]
        cases = {case["id"]: case for case in data["cases"]}

        if options["score"]:
            pairs = [self.existing(pk, cases) for pk in options["score"]]
        else:
            if options["case"] and options["case"] not in cases:
                raise CommandError(f"No such case. Choose from: {', '.join(cases)}")
            chosen = [cases[options["case"]]] if options["case"] else list(cases.values())
            pairs = self.generate_all(chosen)

        rows = {}
        for case, order in pairs:
            overview, row = score(case, order, data["checklist"], judge_model, config["prices"])
            rows[case["id"]] = row
            self.show(case, order, overview, row)

        summary = summarize(rows.values())
        self.stdout.write(f"\nPrompt {pairs[0][1].prompt_version}, {len(rows)} care plans")
        self.show_summary(summary)
        if set(rows) != set(cases):
            self.stdout.write("\nNot saved: this was not the full set of cases.")
            return
        run = {
            "date": date.today().isoformat(), "prompt_version": pairs[0][1].prompt_version,
            "model": pairs[0][1].model_used, "judge_model": judge_model,
            "setup": setup_id([order for _, order in pairs], judge_model),
            "summary": summary, "cases": rows,
        }
        with RESULTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(run) + "\n")
        self.stdout.write(f"\nSaved to {RESULTS_FILE.relative_to(settings.BASE_DIR)}")

    def existing(self, pk, cases):
        order = Order.objects.filter(pk=pk).first()
        case = cases.get(order.patient_name.removeprefix(PREFIX)) if order else None
        if not case:
            raise CommandError(f"Order {pk} is not one of the EVAL orders.")
        return case, order

    def generate_all(self, chosen):
        # Free check first: without references the run would be paid for and useless.
        blank = {"egfr": None, "potassium": None, "age": None, "current_medications": ""}
        _, status, _, _ = gather_evidence(SimpleNamespace(**{**blank, **DRUG, **chosen[0]["order"]}))
        if status != "ok":
            raise CommandError(f"Retrieval does not work, so nothing was sent: {status}")
        pairs = []
        for case in chosen:
            self.stdout.write(f"Generating {case['id']} ...")
            self.stdout.flush()
            pairs.append((case, generate(case)))
            order = pairs[-1][1]
            self.stdout.write(f"  order {order.pk}: {order.generation_status}")
            if order.generation_status not in SCORED:
                raise CommandError("Stopped, to avoid paying for more failing calls. See the call log.")
        ids = " ".join(str(order.pk) for _, order in pairs)
        self.stdout.write(f"If scoring fails, repeat only that part with: --score {ids}")
        return pairs

    def show(self, case, order, overview, row):
        def listed(results):
            return ", ".join(f"{'yes' if ok else 'NO'} {key}" for key, ok in results.items())

        self.stdout.write(f"\n== {case['id']}  http://localhost:8000/orders/{order.pk}/")
        self.stdout.write(f"  overview     {overview}")
        self.stdout.write(f"  planted      {listed(row['planted']) or 'none (control)'}")
        if not case["planted"]:
            self.stdout.write(f"  false alarm  {'YES' if row['false_alarm'] else 'no'}")
        self.stdout.write(f"  monitoring   {row['grounded']}")
        self.stdout.write(f"  checklist    {listed(row['checklist'])}")
        self.stdout.write(
            f"  first pass   {'yes' if row['first_pass'] else 'NO'}, "
            f"{row['output_tokens']:,} output tokens, ${row['cost_usd']:.4f} "
            f"+ judge ${row['judge_cost_usd']:.4f}"
        )

    def show_summary(self, summary):
        names = {
            "first_pass": "First-pass validation", "planted": "Planted problems found",
            "false_alarms": "False alarms (controls)", "grounded": "Grounded monitoring items",
            "checklist": "Checklist coverage",
        }
        for key, name in names.items():
            passed, total = summary[key]
            percent = f"  {passed / total:.0%}" if total else ""
            self.stdout.write(f"  {name:<27} {passed}/{total}{percent}")
        self.stdout.write(f"  {'Output tokens per plan':<27} {summary['output_tokens']:,}")
        self.stdout.write(f"  {'Cost per plan':<27} ${summary['cost_usd']:.4f}")

    def history(self):
        if not RESULTS_FILE.exists():
            raise CommandError("No saved runs yet.")
        for line in RESULTS_FILE.read_text(encoding="utf-8").splitlines():
            run = json.loads(line)
            self.stdout.write(f"\n{run['date']}  {run['prompt_version']}  setup {run['setup']}")
            self.show_summary(run["summary"])
        self.stdout.write("\nCompare only runs with the same setup id.")
