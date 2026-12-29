from datetime import datetime, timezone
from decimal import Decimal

from django.test import TestCase

from careplan.models import LLMCall, LLMGeneration, Order


class LlmCostsTests(TestCase):
    def setUp(self):
        order = Order.objects.create(patient_name="Test", mrn="1", medical_record="")
        self.generation = LLMGeneration.objects.create(
            order=order, prompt_version="v", system_prompt="", user_prompt="",
            retrieval={}, config={}, code_hash="",
        )
        self.number = 0

    def call(self, *when, input_tokens=100, output_tokens=10, cost="0.5", cached=0):
        self.number += 1
        started = datetime(*when, tzinfo=timezone.utc)
        LLMCall.objects.create(
            generation=self.generation, attempt_number=self.number, outcome="valid",
            model_requested="m", request_params={}, started_at=started, finished_at=started,
            input_tokens=input_tokens, output_tokens=output_tokens, cache_read_tokens=cached,
            cache_write_tokens=None if input_tokens is None else 0,
            cost_usd=cost and Decimal(cost),
        )

    def get(self, start, end):
        return self.client.get("/api/llm-costs", {"start_date": start, "end_date": end})

    def test_totals_and_days(self):
        self.call(2026, 8, 31, 23, 59, 59)  # the day before
        self.call(2026, 9, 1)
        self.call(2026, 9, 3, 23, 59, 59, cached=7, cost="0.25")
        self.call(2026, 9, 3, 12)
        self.call(2026, 9, 4)  # the day after
        data = self.get("2026-09-01", "2026-09-03").json()
        self.assertEqual(data["total"], {
            "calls": 3, "input_tokens": 307, "output_tokens": 30, "cost_usd": 1.25,
            "calls_without_price": 0,
        })
        self.assertEqual([(d["date"], d["calls"], d["cost_usd"]) for d in data["daily"]], [
            ("2026-09-01", 1, 0.5), ("2026-09-02", 0, 0.0), ("2026-09-03", 2, 0.75),
        ])

    def test_a_call_without_a_price_is_reported_and_a_failed_call_is_not(self):
        self.call(2026, 9, 1, cost=None)
        self.call(2026, 9, 1, input_tokens=None, output_tokens=None, cached=None, cost=None)
        total = self.get("2026-09-01", "2026-09-01").json()["total"]
        self.assertEqual((total["calls"], total["calls_without_price"]), (2, 1))
        self.assertEqual((total["input_tokens"], total["cost_usd"]), (100, 0.0))

    def test_no_calls(self):
        data = self.get("2026-09-01", "2026-09-30").json()
        self.assertEqual((data["total"]["calls"], len(data["daily"])), (0, 30))

    def test_bad_dates(self):
        for start, end in (
            ("", ""), ("2026-09-01", ""), ("2026-09-31", "2026-10-01"), ("x", "2026-09-01"),
            ("2026-09-02", "2026-09-01"), ("2025-01-01", "2026-09-01"),
        ):
            with self.subTest(start=start, end=end):
                self.assertEqual(self.get(start, end).status_code, 400)
        self.assertEqual(self.get("9999-12-31", "9999-12-31").status_code, 200)

    def test_only_get_is_allowed(self):
        self.assertEqual(self.client.post("/api/llm-costs").status_code, 405)
