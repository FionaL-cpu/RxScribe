import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx2
from django.test import TestCase

from careplan.llm import generate_care_plan
from careplan.llm.render import DISCLAIMER, NO_REFERENCES
from careplan.models import Order

from .test_schema import VALID

GOOD = json.dumps(VALID)
_bad = copy.deepcopy(VALID)
_bad["goals"][0]["description"] = ""
BAD = json.dumps(_bad)


def reply(text, stop_reason="end_turn"):
    return anthropic.types.Message.model_validate({
        "id": "msg_test", "type": "message", "role": "assistant", "model": "model-returned",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {
            "input_tokens": 1000, "output_tokens": 500,
            "output_tokens_details": {"thinking_tokens": 200},
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
        },
    })


class FakeLLM:
    """Stands in for anthropic.Anthropic(); returns or raises the replies in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = SimpleNamespace(
            with_raw_response=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(parse=lambda: result, request_id="req_test", retries_taken=1)


def patched(llm):
    """Replace the LLM and skip retrieval, which needs the knowledge base."""
    return (
        patch("careplan.llm.client.anthropic.Anthropic", return_value=llm),
        patch("careplan.llm.client.gather_evidence", return_value=([], "not run", {}, [])),
    )


class GenerateCarePlanTests(TestCase):
    def generate(self, *replies):
        self.llm = FakeLLM(*replies)
        api, retrieval = patched(self.llm)
        with api, retrieval:
            return generate_care_plan(
                Order.objects.create(
                    patient_name="Test Patient", mrn="00000001", medication="dapagliflozin",
                    egfr=38, potassium=5.2,
                )
            )

    def test_valid_first_answer(self):
        result = self.generate(reply(GOOD))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(len(self.llm.calls), 1)
        self.assertEqual(self.llm.calls[0]["output_config"]["format"]["type"], "json_schema")
        text = result.care_plan
        headings = ["Patient summary\n", "Problem list\n", "Goals\n",
                    "Pharmacist interventions\n", "Monitoring plan\n"]
        positions = [text.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(text.startswith(NO_REFERENCES))
        self.assertTrue(text.endswith(DISCLAIMER))

    def test_patient_values_come_from_the_order(self):
        text = self.generate(reply(GOOD)).care_plan
        self.assertIn("eGFR: 38 mL/min/1.73 m2\nPotassium: 5.2 mmol/L\n", text)
        self.assertIn("Weight: not provided\n", text)

    def test_errors_are_fed_back_and_the_second_answer_is_used(self):
        result = self.generate(reply(BAD), reply(GOOD))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual([bool(a["errors"]) for a in result.attempts], [True, False])
        first, second = (call["messages"] for call in self.llm.calls)
        self.assertEqual(second[:1], first)
        self.assertEqual(second[1]["content"][0].text, BAD)
        self.assertIn("goals[0].description", second[2]["content"])

    def test_three_bad_answers_end_as_parse_failed_with_raw_output(self):
        result = self.generate(reply(BAD), reply("not json"), reply(BAD))
        self.assertEqual((result.status, result.care_plan), ("parse_failed", ""))
        self.assertEqual([a["raw_output"] for a in result.attempts], [BAD, "not json", BAD])

    def test_cut_off_answer_is_asked_again_with_more_tokens(self):
        result = self.generate(reply(GOOD[:50], "max_tokens"), reply(GOOD))
        self.assertEqual(result.status, "succeeded")
        first, second = self.llm.calls
        self.assertEqual(second["messages"], first["messages"])
        self.assertGreater(second["max_tokens"], first["max_tokens"])

    def test_refusal_is_not_retried(self):
        result = self.generate(reply("", "refusal"))
        self.assertEqual((result.status, len(self.llm.calls)), ("api_failed", 1))

    def test_api_error_keeps_the_earlier_raw_output(self):
        error = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://test"))
        result = self.generate(reply(BAD), error)
        self.assertEqual(result.status, "api_failed")
        self.assertEqual(result.attempts[0]["raw_output"], BAD)
        self.assertIn("APIConnectionError", result.attempts[1]["errors"][0])


class OrderPageTests(TestCase):
    def submit(self, *replies):
        api, retrieval = patched(FakeLLM(*replies))
        with api, retrieval:
            return self.client.post("/", {
                "patient_name": "Test Patient", "mrn": "00000001",
                "primary_diagnosis": "E11.22", "medication": "dapagliflozin",
                "dose": "10 mg daily", "medical_record": "Fictional.",
            }, follow=True)

    def test_success_page(self):
        page = self.submit(reply(GOOD))
        self.assertEqual(Order.objects.get().generation_status, "succeeded")
        self.assertContains(page, "Pharmacist interventions")

    def test_parse_failed_page_shows_status_and_raw_output(self):
        page = self.submit(reply(BAD), reply(BAD), reply("not json at all"))
        order = Order.objects.get()
        self.assertEqual((order.generation_status, order.care_plan), ("parse_failed", ""))
        self.assertContains(page, "No care plan was produced (parse_failed)")
        self.assertContains(page, "not json at all")
