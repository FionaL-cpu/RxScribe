import copy
import json
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from careplan.evals import scoring
from careplan.llm.schema import validate_care_plan
from careplan.management.commands import eval_prompt
from careplan.models import Order
from careplan.retrieval import Evidence

from .test_generation import FakeLLM, reply
from .test_schema import VALID
from .test_tools import QUERY, row, searching, tool_reply

DATA = yaml.safe_load((eval_prompt.FOLDER / "cases.yaml").read_text(encoding="utf-8"))
PASSAGE = Evidence("S02-c0001", "S02", "guideline", "T", "S", ["S02:p0001"], "Text.")
ALL_VALUES = "Order: 58, 62, 4.5, none known, not provided. Records: 38, 32, 5.4, 41, penicillin, sulfamethoxazole."


def plan(overview=ALL_VALUES, rationale="Reason [S02:p0001]."):
    data = copy.deepcopy(VALID)
    data["patient_summary"]["overview"] = overview
    data["monitoring_plan"][0]["rationale"] = rationale
    return json.dumps(data)


class JudgeLLM(FakeLLM):
    """Also answers the judge: every point is covered, except those in `no`."""

    def __init__(self, *replies, no=(), quote="Serum potassium"):
        super().__init__(*replies)
        self.no, self.quote = no, quote
        self.judged = []
        self.messages.create = self._judge

    def _judge(self, **kwargs):
        self.judged.append(kwargs)
        ids = [line.split(":")[0] for line in
               kwargs["messages"][0]["content"].split("POINTS\n\n")[1].splitlines()]
        return reply(json.dumps({"points": [
            {"id": i, "quote": None if i in self.no else self.quote, "covered": i not in self.no}
            for i in ids
        ]}))


class ScoringTests(SimpleTestCase):
    def test_a_number_is_only_found_as_a_whole_number(self):
        planted = [{"field": "egfr", "mentions": [["58"], ["38"]]}]
        for text, found in (
            ("The order gives 58, the records 38.", True), ("58 and 38 mL/min", True),
            ("58 and 138", False), ("58 and 38.5", False), ("58 only", False),
        ):
            with self.subTest(text):
                self.assertEqual(scoring.planted_found(planted, text), {"egfr": found})

    def test_grounding_kinds(self):
        for rationale, kind in (
            ("x [S02:p0001]", "cited"), ("x [S02:p0001, S02:p0099]", "invalid"),
            ("x", "uncited"), ("Not covered by the provided references.", "not_covered"),
        ):
            with self.subTest(kind):
                items = validate_care_plan(plan(rationale=rationale)).monitoring_plan
                counts = scoring.grounding(items, {"S02:p0001"})
                self.assertEqual([k for k, n in counts.items() if n], [kind])

    def test_a_quote_that_is_not_in_the_care_plan_does_not_count(self):
        for quote, covered in (("serum\n potassium", True), ("made up", False)):
            with patch("careplan.evals.scoring.anthropic.Anthropic", return_value=JudgeLLM(quote=quote)):
                result, _ = scoring.judge("m", "- Serum potassium", {"kidney": "x"})
            self.assertEqual(result, {"kidney": covered})


class CasesTests(SimpleTestCase):
    def test_cases_are_consistent(self):
        fields = {"egfr", "allergies", "potassium"}
        self.assertEqual(len({c["id"] for c in DATA["cases"]}), 6)
        for case in DATA["cases"]:
            self.assertLessEqual(set(case["skip"]), set(DATA["checklist"]))
            self.assertLessEqual({p["field"] for p in case["planted"]}, fields)
            for text in DATA["checklist"].values():
                self.assertNotIn("#", text)


class CommandTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.results = Path(folder.name) / "results.jsonl"

    def run_eval(self, llm, *args, evidence=([PASSAGE], "ok", {}, [])):
        out = StringIO()
        with patch("careplan.llm.client.anthropic.Anthropic", return_value=llm), \
                patch("careplan.llm.client.gather_evidence", return_value=evidence), \
                patch.object(eval_prompt, "gather_evidence", return_value=evidence), \
                patch.object(eval_prompt, "RESULTS_FILE", self.results), \
                patch.object(eval_prompt.settings, "BASE_DIR", self.results.parent), \
                patch("careplan.llm.client.code_hash", return_value="0" * 64):
            call_command("eval_prompt", *args, stdout=out)
        return out.getvalue()

    def saved(self):
        return [json.loads(line) for line in self.results.read_text().splitlines()]

    def test_full_run_is_scored_and_saved(self):
        llm = JudgeLLM(reply(plan(overview="Nothing.")), *[reply(plan())] * 5, no=("surgery", "false_alarm"))
        self.run_eval(llm)
        run, = self.saved()
        summary = run["summary"]
        self.assertEqual(summary["first_pass"], [6, 6])
        self.assertEqual(summary["planted"], [5, 6])  # the first plan misses its problem
        self.assertEqual(summary["false_alarms"], [0, 2])
        self.assertEqual(summary["grounded"], [6, 6])
        self.assertEqual(summary["checklist"], [31, 37])  # "surgery" is missing in all six
        self.assertEqual(summary["output_tokens"], 500)
        self.assertTrue(run["prompt_version"].startswith("v"))
        self.assertEqual(len(llm.judged), 6)
        # The answer key must not reach the model that is being tested.
        for call in llm.calls:
            self.assertNotIn("mentions", json.dumps(call["messages"]))

    def test_scoring_again_costs_no_new_care_plan_and_gives_the_same_setup(self):
        llm = JudgeLLM(*[reply(plan())] * 6)
        self.run_eval(llm)
        self.run_eval(llm, "--score", *map(str, Order.objects.order_by("pk").values_list("pk", flat=True)))
        self.assertEqual(len(llm.calls), 6)
        first, second = self.saved()
        self.assertEqual(first["setup"], second["setup"])
        self.assertIn("Compare only runs with the same setup id", self.run_eval(llm, "--history"))

    def test_one_case_is_not_saved(self):
        out = self.run_eval(JudgeLLM(reply(plan())), "--case", "conflict-egfr")
        self.assertIn("Not saved", out)
        self.assertFalse(self.results.exists())

    def test_no_valid_answer_counts_as_finding_nothing(self):
        out = self.run_eval(JudgeLLM(*[reply("{}")] * 3), "--case", "conflict-two-values")
        self.assertRegex(out, r"First-pass validation\s+0/1")
        self.assertRegex(out, r"Planted problems found\s+0/2")

    def test_tool_rounds_are_not_answers_and_do_not_change_the_setup(self):
        tools = tool_reply(("search_guidelines", QUERY))
        with searching([row("S03-c1")]):
            self.run_eval(JudgeLLM(*[r for _ in range(6) for r in (tools, reply(plan()))]))
        with searching([row("S03-c2")]):
            self.run_eval(JudgeLLM(*[r for _ in range(6) for r in (tools, reply(plan()))]))
        first, second = self.saved()
        self.assertEqual(first["summary"]["first_pass"], [6, 6])
        self.assertEqual(first["setup"], second["setup"])

    def test_the_tool_limit_counts_as_finding_nothing(self):
        tools = tool_reply(("search_guidelines", QUERY))
        with searching([]):
            out = self.run_eval(JudgeLLM(*[tools] * 9), "--case", "conflict-egfr")
        self.assertRegex(out, r"First-pass validation\s+0/1")

    def test_nothing_is_sent_without_references(self):
        llm = JudgeLLM(reply(plan()))
        with self.assertRaisesMessage(CommandError, "nothing was sent"):
            self.run_eval(llm, evidence=([], "retrieval failed", {}, []))
        self.assertEqual(llm.calls, [])

    def test_a_refusal_stops_the_run(self):
        llm = JudgeLLM(reply("", "refusal"))
        with self.assertRaisesMessage(CommandError, "Stopped"):
            self.run_eval(llm)
        self.assertEqual(len(llm.calls), 1)
