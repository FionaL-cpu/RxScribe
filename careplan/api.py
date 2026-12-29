"""GET /api/llm-logs?order_id=123[&include=content]"""

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .models import LLMGeneration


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
        .order_by("-created_at").prefetch_related("calls")
    )
    return JsonResponse(
        {"generations": [_generation(g, content) for g in generations]},
        headers={"Cache-Control": "no-store"},
    )
