from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx2
from django.db import DatabaseError, transaction
from django.test import SimpleTestCase, TestCase

from careplan.models import LLMCall, LLMGeneration, Order
from careplan.retrieval import gather_evidence, trace

from .test_generation import BAD, GOOD, FakeLLM, patched, reply

FORM = {
    "patient_name": "Test Patient", "mrn": "00000001", "primary_diagnosis": "E11.22",
    "medication": "dapagliflozin", "dose": "10 mg daily",
    "medical_record": "Fictional record text.",
}


class Submit:
    """Post the order form with a fake LLM."""

    def submit(self, *replies):
        self.llm = FakeLLM(*replies)
        api, retrieval = patched(self.llm)
        with api, retrieval:
            return self.client.post("/", FORM, follow=True)


class CallLogTests(Submit, TestCase):
    def test_what_is_logged_for_a_valid_answer(self):
        self.submit(reply(GOOD))
        generation = LLMGeneration.objects.get()
        sent = self.llm.calls[0]
        self.assertEqual(generation.system_prompt, sent["system"])
        self.assertEqual(generation.user_prompt, sent["messages"][0]["content"])
        self.assertIn("Fictional record text.", generation.user_prompt)
        self.assertEqual(generation.config["output_schema"], sent["output_config"]["format"]["schema"])
        self.assertEqual(len(generation.code_hash), 64)

        call = generation.calls.get()
        self.assertEqual((call.attempt_number, call.outcome), (1, "valid"))
        self.assertEqual(call.model_requested, sent["model"])
        self.assertEqual(call.model_returned, "model-returned")
        self.assertEqual((call.message_id, call.request_id, call.sdk_retries), ("msg_test", "req_test", 1))
        self.assertEqual(call.request_params["max_tokens"], sent["max_tokens"])
        self.assertEqual(call.response["content"][0]["text"], GOOD)
        self.assertEqual((call.input_tokens, call.output_tokens, call.thinking_tokens), (1000, 500, 200))
        self.assertLessEqual(call.started_at, call.finished_at)

    def test_cost_uses_the_prices_in_the_config(self):
        self.submit(reply(GOOD))
        call = LLMCall.objects.get()
        expected = (1000 * Decimal(str(call.prices["input"])) + 500 * Decimal(str(call.prices["output"]))) / 1_000_000
        self.assertEqual(call.cost_usd, expected)

    def test_retry_is_a_second_row_of_the_same_generation(self):
        self.submit(reply(BAD), reply(GOOD))
        first, second = LLMGeneration.objects.get().calls.all()
        self.assertEqual((first.outcome, second.outcome), ("invalid", "valid"))
        self.assertEqual(first.validation_errors[0]["field"], "goals[0].description")
        self.assertEqual(first.validation_errors[0]["received"], "")
        self.assertEqual(first.feedback, "")
        self.assertEqual(second.feedback, self.llm.calls[1]["messages"][2]["content"])

    def test_resend_after_a_cut_off_answer_has_no_feedback(self):
        self.submit(reply(BAD), reply(GOOD[:50], "max_tokens"), reply(GOOD))
        _, second, third = LLMCall.objects.all()
        self.assertEqual((second.outcome, third.feedback), ("incomplete", ""))
        self.assertEqual(third.request_params["max_tokens"], 2 * second.request_params["max_tokens"])

    def test_refusal_and_api_error(self):
        self.submit(reply("", "refusal"))
        self.assertEqual(LLMCall.objects.get().outcome, "refused")
        response = httpx2.Response(
            400, headers={"request-id": "req_failed"}, request=httpx2.Request("POST", "http://test")
        )
        self.submit(anthropic.BadRequestError("bad", response=response, body=None))
        call = LLMCall.objects.order_by("pk").last()
        self.assertEqual((call.outcome, call.request_id, call.response), ("api_error", "req_failed", None))
        self.assertIn("BadRequestError", call.error)

    def test_a_bug_after_the_answer_still_leaves_a_row(self):
        with patch("careplan.llm.client.validate_care_plan", side_effect=RuntimeError("bug")):
            with self.assertLogs("careplan.views", "ERROR"):
                page = self.submit(reply(GOOD))
        self.assertContains(page, "No care plan was produced (internal_error)")
        call = LLMCall.objects.get()
        self.assertEqual((call.outcome, call.error), ("internal_error", "RuntimeError: bug"))
        self.assertEqual(call.response["content"][0]["text"], GOOD)

    def test_no_call_and_no_care_plan_when_the_log_cannot_be_written(self):
        with patch.object(LLMGeneration.objects, "create", side_effect=DatabaseError("down")):
            with self.assertLogs("careplan.views", "ERROR"):
                self.submit(reply(GOOD))
        self.assertEqual(self.llm.calls, [])
        with patch.object(LLMCall, "save", side_effect=DatabaseError("down")):
            with self.assertLogs("careplan.views", "ERROR"):
                self.submit(reply(GOOD))
        for order in Order.objects.all():
            self.assertEqual((order.generation_status, order.care_plan), ("internal_error", ""))

    def test_the_database_rejects_update_and_delete(self):
        self.submit(reply(GOOD))
        call = LLMCall.objects.get()
        for change in (
            call.save,
            call.delete,
            lambda: LLMCall.objects.update(outcome="invalid"),
            lambda: LLMGeneration.objects.update(user_prompt=""),
        ):
            with self.assertRaisesMessage(DatabaseError, "append-only"), transaction.atomic():
                change()


class LogApiTests(Submit, TestCase):
    def get(self, query=""):
        return self.client.get(f"/api/llm-logs{query}")

    def test_metadata_only_by_default(self):
        self.submit(reply(BAD), reply(GOOD))
        page = self.get(f"?order_id={Order.objects.get().pk}")
        generation, = page.json()["generations"]
        self.assertEqual([c["outcome"] for c in generation["calls"]], ["invalid", "valid"])
        self.assertNotContains(page, "Fictional record text.")
        self.assertNotIn("received", generation["calls"][0]["validation_errors"][0])

    def test_include_content(self):
        self.submit(reply(GOOD))
        page = self.get(f"?order_id={Order.objects.get().pk}&include=content")
        generation, = page.json()["generations"]
        self.assertIn("Fictional record text.", generation["user_prompt"])
        self.assertEqual(generation["calls"][0]["response"]["content"][0]["text"], GOOD)

    def test_newest_generation_first(self):
        self.submit(reply(GOOD))
        old = LLMGeneration.objects.get()
        new = LLMGeneration.objects.create(
            order=old.order, prompt_version="v", system_prompt="", user_prompt="",
            retrieval={"status": "ok"}, config={}, code_hash="",
        )
        ids = [g["generation_id"] for g in self.get(f"?order_id={old.order_id}").json()["generations"]]
        self.assertEqual(ids, [str(new.pk), str(old.pk)])

    def test_bad_and_unknown_order_ids(self):
        for query in ("", "?order_id=", "?order_id=abc"):
            self.assertEqual(self.get(query).status_code, 400)
        for order_id in (999999, 10**30):
            self.assertEqual(self.get(f"?order_id={order_id}").json(), {"generations": []})

    def test_only_get_is_allowed(self):
        self.assertEqual(self.client.post("/api/llm-logs").status_code, 405)


class RetrievalTraceTests(SimpleTestCase):
    def test_passages_over_the_budget_are_kept_as_not_included(self):
        def search(query, drug, k):
            return [
                {"chunk_id": f"S01-c000{n}", "doc_id": "S01", "doc_type": "guideline", "title": "T",
                 "section": "S", "paragraph_ids": [f"S01:p000{n}"], "text": "x" * 400}
                for n in (1, 2, 3)
            ]

        order = SimpleNamespace(
            medication="dapagliflozin", current_medications="", primary_diagnosis="",
            egfr=None, potassium=None, age=None,
        )
        # 1,224 characters: enough for the three texts (1,200), but not with their headings.
        limits = {"chunks_per_query": 3, "max_chunks": 80, "max_tokens": 510}
        # A stand-in module, so the test does not need the knowledge base packages.
        with patch.dict("sys.modules", {"rag.step4_search": SimpleNamespace(search=search)}), \
                patch("careplan.retrieval.retrieval_config", return_value=limits):
            evidence, status, queries, dropped = gather_evidence(order)
        candidates = trace(evidence, status, queries, dropped)["candidates"]
        self.assertEqual([c["included"] for c in candidates], [True, True, False])
        self.assertEqual(set(candidates[2]["ranks"].values()), {3})
        self.assertEqual(set(candidates[2]["ranks"]), set(queries))
