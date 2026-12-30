import asyncio

from django.test import TransactionTestCase
from fastmcp import Client

from careplan.mcp_server import mcp
from careplan.models import Order

MRN = "90000001"


class McpServerTests(TransactionTestCase):
    """Calls go through a real MCP client. The tools run in a worker thread with its own
    database connection, which cannot see the open transaction of a normal TestCase."""

    fixtures = ["demo_labs"]

    def call(self, name, **arguments):
        async def run():
            async with Client(mcp) as client:
                return await client.call_tool(name, arguments, raise_on_error=False)

        return asyncio.run(run())

    def order(self, care_plan="", status="succeeded", medication="dapagliflozin"):
        return Order.objects.create(
            patient_name="Test Patient", mrn=MRN, medication=medication, dose="10 mg",
            care_plan=care_plan, generation_status=status,
        )

    def test_only_two_tools_and_both_are_read_only(self):
        async def run():
            async with Client(mcp) as client:
                return await client.list_tools()

        tools = asyncio.run(run())
        self.assertEqual({tool.name for tool in tools}, {"get_care_plan", "get_lab_results"})
        for tool in tools:
            self.assertIn("Use this when", tool.description)
            self.assertIn("Do not use it", tool.description)
            self.assertIs(tool.annotations.model_dump(by_alias=True)["readOnlyHint"], True)

    def test_newest_care_plan(self):
        old, new = self.order("Old plan."), self.order("New plan.")
        failed = self.order(status="api_failed")
        data = self.call("get_care_plan", mrn=MRN).structured_content
        self.assertEqual((data["order_id"], data["care_plan"]), (new.pk, "New plan."))
        self.assertEqual([o["order_id"] for o in data["other_orders"]], [failed.pk, old.pk])
        self.assertEqual(data["other_orders"][0]["generation_status"], "api_failed")

    def test_no_order_and_no_care_plan_are_different_errors(self):
        result = self.call("get_care_plan", mrn=MRN)
        self.assertTrue(result.is_error)
        self.assertIn("No order for MRN", result.content[0].text)
        self.order(status="parse_failed")
        result = self.call("get_care_plan", mrn=MRN)
        self.assertTrue(result.is_error)
        self.assertIn("parse_failed", result.content[0].text)

    def test_lab_history(self):
        def values(**arguments):
            data = self.call("get_lab_results", mrn=MRN, test="egfr", **arguments).structured_content
            return [r["value"] for r in data["results"]]

        self.assertEqual(values(), [38, 42, 46, 52])
        self.assertEqual(values(limit=1), [38])
        self.assertEqual(values(since="2026-06-16"), [38, 42])

    def test_unknown_patient_and_unknown_test(self):
        data = self.call("get_lab_results", mrn="00000000", test="egfr").structured_content
        self.assertEqual(data["results"], [])
        self.assertTrue(self.call("get_lab_results", mrn=MRN, test="sodium").is_error)
