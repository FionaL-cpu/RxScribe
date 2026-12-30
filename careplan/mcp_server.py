"""Two read-only tools for other AI apps, such as Claude Desktop, over MCP.

Start it with `python manage.py mcp_server`. The app starts that command itself and
talks to it over stdin and stdout, so nothing here may print to stdout.

The docstrings are what the AI reads to decide when to call a tool.
"""

from contextlib import contextmanager
from datetime import date
from typing import Annotated, Literal

from django.db import connection
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .models import LabResult, Order

mcp = FastMCP(
    "RxScribe",
    instructions="Care plans and lab results of a specialty pharmacy. Fictional patients only.",
)

READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
Mrn = Annotated[str, Field(description=(
    "The patient's medical record number, 8 digits, e.g. 90000001. Keep leading zeros. "
    "Ask the user for it if you do not have it; never guess one."
))]


@contextmanager
def _database():
    """Each call runs in a worker thread, where Django would leave its connection open."""
    try:
        yield
    finally:
        connection.close()


def _summary(order):
    return {
        "order_id": order.pk,
        "ordered_at": order.created_at.isoformat(timespec="seconds"),
        "medication": f"{order.medication} {order.dose}",
        "generation_status": order.generation_status,
    }


@mcp.tool(annotations=READ_ONLY)
def get_care_plan(mrn: Mrn) -> dict:
    """Read the newest care plan that exists for a patient.

    Use this when the user wants to see, summarize, explain or question a patient's care
    plan, or asks what was ordered for the patient.
    Do not use it for lab values or trends: use get_lab_results. A care plan repeats the
    values of the order form, which can be old or wrong.
    It cannot create or change a care plan. For that, send the user to the RxScribe web form.

    The result has the full text, and "other_orders" lists this patient's other orders. If
    one of those is newer, tell the user that its care plan failed or is not finished.
    Every care plan is a draft that a pharmacist has to review: say so when you use it. The
    ids in square brackets are citations; keep them when you quote a statement.
    """
    with _database():
        orders = list(Order.objects.filter(mrn=mrn))  # newest first
        if not orders:
            raise ToolError(f"No order for MRN {mrn}. Check the number with the user.")
        newest = next((order for order in orders if order.care_plan), None)
        if newest is None:
            raise ToolError(
                f"MRN {mrn} has {len(orders)} order(s) but no care plan. "
                f"The newest order is {orders[0].generation_status}."
            )
        return {
            **_summary(newest),
            "patient_name": newest.patient_name,
            "care_plan": newest.care_plan,
            "other_orders": [_summary(order) for order in orders if order != newest],
        }


@mcp.tool(annotations=READ_ONLY)
def get_lab_results(
    mrn: Mrn,
    test: Annotated[Literal[tuple(LabResult.Test.values)], Field(description=(
        "One test per call. egfr and creatinine are kidney function, hba1c is long-term "
        "blood sugar. For several tests, call this once for each."
    ))],
    since: Annotated[date | None, Field(description="Only results from this date on.")] = None,
    limit: Annotated[int, Field(ge=1, le=20, description="How many results, newest first.")] = 5,
) -> dict:
    """Look up one lab test of a patient: the latest value, or how it changed over time.

    Use this when the user asks for a lab value or a trend, or wants to check whether a care
    plan fits the patient's current labs.
    Do not use it to find out what the care plan says: use get_care_plan.

    An empty list means that nothing is on file, not that the test was never done or was normal.
    """
    with _database():
        return {"mrn": mrn, "test": test, "results": LabResult.history(mrn, test, since, limit)}
