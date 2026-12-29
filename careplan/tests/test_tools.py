import json
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
from django.db import DatabaseError, transaction
from django.test import SimpleTestCase, TestCase

from careplan.llm import generate_care_plan
from careplan.llm.tools import Toolbox
from careplan.models import LabResult, LLMCall, LLMToolCall, Order
from careplan.retrieval import Evidence

from .test_generation import BAD, GOOD, FakeLLM, reply

FLOOR = Evidence("S02-c0001", "S02", "guideline", "T", "S", ["S02:p0001"], "Text.")
RECORD = "Labs: eGFR 38 mL/min, potassium 4.6. Weight 181.9 lb. Allergic to\n penicillin (rash)."
QUERY = {"query": "dose in moderately reduced kidney function", "drug": "metformin", "k": 5}


def row(chunk_id):
    return {"chunk_id": chunk_id, "doc_id": "S03", "doc_type": "guideline", "title": "Title",
            "section": "Section", "paragraph_ids": [f"{chunk_id}:p1"], "text": "Passage.", "score": 0.03}


def tool_reply(*calls, stop_reason="tool_use"):
    """A response that asks for tools. Each call is (name, input)."""
    message = reply("", stop_reason).model_dump()
    message["content"] = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        *({"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": tool_input}
          for n, (name, tool_input) in enumerate(calls)),
    ]
    return anthropic.types.Message.model_validate(message)


def searching(result):
    """Replace the search, which needs torch and the knowledge base."""
    def search(query, drug, k):
        if isinstance(result, BaseException):
            raise result
        return result

    return patch.dict("sys.modules", {"rag.step4_search": SimpleNamespace(search=search)})


class LoopTests(TestCase):
    def generate(self, *replies, search_result=(), evidence=(FLOOR,)):
        self.llm = FakeLLM(*replies)
        self.order = Order.objects.create(
            patient_name="Test", mrn="00000001", medication="dapagliflozin",
            egfr=58, medical_record=RECORD,
        )
        with patch("careplan.llm.client.anthropic.Anthropic", return_value=self.llm), \
                patch("careplan.llm.client.gather_evidence", return_value=(list(evidence), "ok", {}, [])), \
                searching(search_result):
            return generate_care_plan(self.order)

    def test_all_tools_are_sent_and_strict(self):
        self.generate(reply(GOOD))
        tools = self.llm.calls[0]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"search_guidelines", "get_lab_history", "compare_order_to_records"})
        for tool in tools:
            self.assertIs(tool["strict"], True)
            self.assertIs(tool["input_schema"]["additionalProperties"], False)
            self.assertEqual(set(tool["input_schema"]["required"]), set(tool["input_schema"]["properties"]))

    def test_parallel_calls_go_back_in_one_message(self):
        answer = tool_reply(("search_guidelines", QUERY), ("get_lab_history", {}), ("search_guidelines", QUERY))
        result = self.generate(answer, reply(GOOD), search_result=[row("S03-c1")])
        self.assertEqual(result.status, "succeeded")
        first, second = (call["messages"] for call in self.llm.calls)
        self.assertEqual(second[:1], first)
        self.assertEqual(second[1], {"role": "assistant", "content": answer.content})
        self.assertEqual(len(second), 3)
        self.assertEqual([r["tool_use_id"] for r in second[2]["content"]], ["toolu_0", "toolu_1", "toolu_2"])
        self.assertEqual([r["is_error"] for r in second[2]["content"]], [False, True, False])
        self.assertIn("[S03-c1:p1] Title", second[2]["content"][0]["content"])

    def test_an_exception_goes_back_to_the_model(self):
        # SystemExit is what step4_search raises when the embeddings are missing.
        for error in (RuntimeError("database down"), SystemExit("no embeddings")):
            with self.subTest(error):
                result = self.generate(tool_reply(("search_guidelines", QUERY)), reply(GOOD), search_result=error)
                self.assertEqual(result.status, "succeeded")
                sent, = self.llm.calls[1]["messages"][2]["content"]
                self.assertTrue(sent["is_error"])
                self.assertIn(str(error), sent["content"])

    def test_eight_rounds_are_allowed(self):
        rounds = [tool_reply(("search_guidelines", QUERY))] * 8
        self.assertEqual(self.generate(*rounds, reply(GOOD)).status, "succeeded")
        self.assertEqual(len(self.llm.calls), 9)

    def test_a_ninth_round_stops_and_is_recorded(self):
        result = self.generate(*[tool_reply(("search_guidelines", QUERY))] * 9)
        self.assertEqual((result.status, result.care_plan), ("tool_limit", ""))
        self.assertIn("after 8 rounds", result.attempts[-1]["errors"][0])
        last = LLMCall.objects.order_by("attempt_number").last()
        self.assertEqual((last.attempt_number, last.outcome), (9, "tool_limit"))
        self.assertEqual(last.tool_calls.count(), 0)
        self.assertEqual(LLMToolCall.objects.count(), 8)

    def test_tool_rounds_and_retries_do_not_use_up_each_other(self):
        tools = tool_reply(("search_guidelines", QUERY))
        result = self.generate(tools, reply(BAD), tools, reply(BAD), tools, reply(GOOD))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(len(result.attempts), 3)

    def test_a_cut_off_tool_call_is_not_run(self):
        self.generate(tool_reply(("search_guidelines", QUERY), stop_reason="max_tokens"), reply(GOOD))
        self.assertEqual(LLMToolCall.objects.count(), 0)

    def test_every_tool_call_is_logged(self):
        self.generate(tool_reply(("search_guidelines", QUERY), ("get_lab_history", {})), reply(GOOD),
                      search_result=[row("S03-c1")])
        first, second = LLMToolCall.objects.all()
        self.assertEqual((first.name, first.input, first.is_error), ("search_guidelines", QUERY, False))
        self.assertIn("Passage.", first.result)
        self.assertTrue(second.is_error)
        self.assertEqual(first.call.outcome, "tool_use")
        for change in (first.save, first.delete):
            with self.assertRaisesMessage(DatabaseError, "append-only"), transaction.atomic():
                change()

        url = f"/api/llm-logs?order_id={self.order.pk}"
        logged = self.client.get(url).json()["generations"][0]["calls"][0]["tool_calls"]
        self.assertEqual([t["name"] for t in logged], ["search_guidelines", "get_lab_history"])
        self.assertNotContains(self.client.get(url), "Passage.")
        self.assertContains(self.client.get(url + "&include=content"), "Passage.")

    def test_found_passages_are_stored_next_to_the_first_search(self):
        result = self.generate(tool_reply(("search_guidelines", QUERY)), reply(GOOD),
                               search_result=[row("S03-c1"), row("S02-c0001")])
        chunks = result.evidence["chunks"]
        self.assertEqual([(c["chunk_id"], c["by_tool"]) for c in chunks],
                         [("S02-c0001", False), ("S03-c1", True)])

    def test_no_search_tool_when_the_plan_will_say_it_has_no_references(self):
        self.generate(reply(GOOD), evidence=())
        self.assertNotIn("search_guidelines", {t["name"] for t in self.llm.calls[0]["tools"]})


class LabHistoryTests(TestCase):
    fixtures = ["demo_labs"]

    def history(self, mrn="90000001", **changes):
        tool_input = {"test": "egfr", "since": None, "limit": 5, **changes}
        text, is_error = Toolbox(SimpleNamespace(mrn=mrn), True).run("get_lab_history", tool_input)
        self.assertFalse(is_error, text)
        return text

    def test_newest_first_and_only_this_patient_and_test(self):
        rows = json.loads(self.history())
        self.assertEqual([r["value"] for r in rows], [38, 42, 46, 52])
        self.assertEqual(rows[0], {"date": "2026-12-15", "value": 38, "unit": "mL/min/1.73 m2",
                                   "source": "Fictional lab report"})

    def test_limit_and_since(self):
        self.assertEqual(len(json.loads(self.history(limit=2))), 2)
        self.assertEqual(len(json.loads(self.history(since="2026-06-16"))), 2)

    def test_no_results_is_not_an_error(self):
        self.assertIn("No results on file", self.history(mrn="00000000"))

    def test_every_test_has_a_unit(self):
        self.assertEqual(set(LabResult.UNITS), set(LabResult.Test))


class ToolTests(SimpleTestCase):
    NOTHING = dict.fromkeys(("age", "weight_kg", "egfr", "potassium", "allergies"))

    def compare(self, form, records):
        order = SimpleNamespace(**{**self.NOTHING, "medical_record": RECORD, **form})
        text, is_error = Toolbox(order, True).run("compare_order_to_records", {**self.NOTHING, **records})
        return text if is_error else json.loads(text)

    def status(self, field, form_value, record):
        return self.compare({field: form_value}, {field: record})[field]["status"]

    def test_numbers(self):
        egfr = {"value": 38, "quote": "eGFR 38 mL/min"}
        self.assertEqual(self.compare({"egfr": 58}, {"egfr": egfr})["egfr"],
                         {"form_value": "58", "record_value": 38, "status": "differs"})
        self.assertEqual(self.status("egfr", 38, egfr), "match")
        self.assertEqual(self.status("egfr", None, egfr), "missing_in_order")
        self.assertEqual(self.status("egfr", 38, None), "missing_in_records")
        pounds = {"value": 181.9, "unit": "lb", "quote": "Weight 181.9 lb"}
        self.assertEqual(self.status("weight_kg", 82.5, pounds), "match")
        self.assertEqual(self.status("weight_kg", 92.5, pounds), "differs")

    def test_allergies(self):
        rash = {"value": "Penicillin (rash)", "quote": "Allergic to penicillin (rash)"}
        self.assertEqual(self.status("allergies", "penicillin (rash)", rash), "match")
        self.assertEqual(self.status("allergies", "None known", rash), "differs")
        self.assertEqual(self.status("allergies", "", rash), "missing_in_order")
        self.assertEqual(self.status("allergies", "Beta-lactams", rash), "needs_judgement")

    def test_two_ways_to_say_no_allergies(self):
        text = self.compare({"allergies": "None known", "medical_record": "No known allergies."},
                            {"allergies": {"value": "No known allergies", "quote": "No known allergies."}})
        self.assertEqual(text["allergies"]["status"], "match")

    def test_an_invented_quote_or_number_is_rejected(self):
        self.assertIn("not in the patient records",
                      self.compare({}, {"egfr": {"value": 45, "quote": "eGFR 45"}}))
        self.assertIn("does not contain 45",
                      self.compare({}, {"egfr": {"value": 45, "quote": "eGFR 38"}}))

    def test_bad_input_is_an_error_not_a_crash(self):
        toolbox = Toolbox(SimpleNamespace(), True)
        for name, tool_input in (("search_guidelines", {**QUERY, "k": 50}),
                                 ("search_guidelines", {**QUERY, "drug": "aspirin"}), ("other", {})):
            with self.subTest(name):
                self.assertTrue(toolbox.run(name, tool_input)[1])
