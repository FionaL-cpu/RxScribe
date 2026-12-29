"""GET /api/llm-logs?order_id=123[&include=content]
GET /api/llm-costs?start_date=2026-09-01&end_date=2026-09-30
"""

from datetime import date, timedelta

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .models import LLMCall, LLMGeneration

MAX_DAYS = 366


def _tool_call(tool, content):
    data = {
        "name": tool.name,
        "is_error": tool.is_error,
        "latency_ms": round((tool.finished_at - tool.started_at).total_seconds() * 1000),
    }
    if content:
        data |= {"tool_use_id": tool.tool_use_id, "input": tool.input, "result": tool.result}
    return data


def _call(call, content):
    data = {
        "attempt_number": call.attempt_number,
        "outcome": call.outcome,
        "model_requested": call.model_requested,
        "model_returned": call.model_returned,
        "message_id": call.message_id,
        "request_id": call.request_id,
        "stop_reason": call.stop_reason,
        "request_params": call.request_params,
        "input_tokens": call.input_tokens,
        "output_tokens": call.output_tokens,
        "thinking_tokens": call.thinking_tokens,
        "cache_read_tokens": call.cache_read_tokens,
        "cache_write_tokens": call.cache_write_tokens,
        "cost_usd": call.cost_usd,
        "started_at": call.started_at,
        "finished_at": call.finished_at,
        "latency_ms": round((call.finished_at - call.started_at).total_seconds() * 1000),
        "sdk_retries": call.sdk_retries,
        "error": call.error,
        # "received" is text the LLM wrote about the patient.
        "validation_errors": call.validation_errors if content else [
            {k: v for k, v in error.items() if k != "received"}
            for error in call.validation_errors
        ],
    }
    data["tool_calls"] = [_tool_call(tool, content) for tool in call.tool_calls.all()]
    if content:
        data |= {"feedback": call.feedback, "response": call.response, "prices": call.prices}
    return data


def _generation(generation, content):
    data = {
        "generation_id": generation.pk,
        "order_id": generation.order_id,
        "prompt_version": generation.prompt_version,
        "code_hash": generation.code_hash,
        "retrieval_status": generation.retrieval["status"],
        "created_at": generation.created_at,
        "calls": [_call(call, content) for call in generation.calls.all()],
    }
    if content:
        data |= {
            "system_prompt": generation.system_prompt,
            "user_prompt": generation.user_prompt,
            "retrieval": generation.retrieval,
            "config": generation.config,
        }
    return data


@require_GET
def llm_logs(request):
    """The LLM log of one order, newest generation first.

    Prompts and responses hold the patient record, so they are only included on
    request. There is no access check, as on every page of this project; once
    there are logins, only an admin should be able to read this.
    """
    try:
        order_id = int(request.GET.get("order_id", ""))
    except ValueError:
        return JsonResponse({"error": "order_id must be a number."}, status=400)

    content = request.GET.get("include") == "content"
    generations = (
        LLMGeneration.objects.filter(order_id=order_id)
        .order_by("-created_at").prefetch_related("calls__tool_calls")
    )
    return JsonResponse(
        {"generations": [_generation(g, content) for g in generations]},
        headers={"Cache-Control": "no-store"},
    )


TOTALS = {
    "calls": Count("pk"),
    # The API reports cached input separately; it is still input that was sent.
    "input": Sum(F("input_tokens") + F("cache_read_tokens") + F("cache_write_tokens"), default=0),
    "output": Sum("output_tokens", default=0),
    "cost": Sum("cost_usd", default=0),
}


def _usage(row):
    return {
        "calls": row["calls"],
        "input_tokens": row["input"],
        "output_tokens": row["output"],
        "cost_usd": float(row["cost"]),
    }


@require_GET
def llm_costs(request):
    """Calls, tokens and cost between two dates (UTC, both included), in total and by day.

    The cost is what each call was logged with, so changing a price in config.yaml
    does not change the past. A model without a price has no cost, and
    `calls_without_price` says how many calls that leaves out.
    """
    try:
        start = date.fromisoformat(request.GET.get("start_date", ""))
        end = date.fromisoformat(request.GET.get("end_date", ""))
    except ValueError:
        return JsonResponse({"error": "start_date and end_date must be YYYY-MM-DD."}, status=400)
    if not 0 <= (end - start).days < MAX_DAYS:
        return JsonResponse(
            {"error": f"end_date must not be before start_date, and at most {MAX_DAYS} days are allowed."},
            status=400,
        )

    calls = LLMCall.objects.filter(started_at__date__range=(start, end))
    total = calls.aggregate(
        **TOTALS,
        # A call without tokens failed before an answer, so there is nothing to price.
        no_price=Count("pk", filter=Q(cost_usd=None, output_tokens__isnull=False)),
    )
    by_day = {
        row["date"]: row
        for row in calls.order_by().values(date=TruncDate("started_at")).annotate(**TOTALS)
    }
    # Days without calls are listed too, so that a chart has no gaps.
    empty = {"calls": 0, "input": 0, "output": 0, "cost": 0}
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]

    return JsonResponse({
        "start_date": start,
        "end_date": end,
        "total": {**_usage(total), "calls_without_price": total["no_price"]},
        "daily": [{"date": day, **_usage(by_day.get(day, empty))} for day in days],
    })
