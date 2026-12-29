"""Record every LLM call. The tables are LLMGeneration and LLMCall in models.py."""

import hashlib
from contextlib import contextmanager
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from ..models import LLMCall, LLMToolCall

# The code that decides what the LLM is sent and how its answer is treated.
CODE = ("careplan/llm/*.py", "careplan/retrieval.py", "rag/*.py")


def code_hash():
    """Changes when that code changes, committed or not."""
    digest = hashlib.sha256()
    for path in sorted(p for pattern in CODE for p in settings.BASE_DIR.glob(pattern)):
        digest.update(f"{path.relative_to(settings.BASE_DIR)}\0".encode())
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


@contextmanager
def record_call(generation, attempt_number, model, request_params, feedback):
    """Yield an unsaved LLMCall to fill in, and save it however the block ends.

    The row is written once, at the end, because the table is append-only. The
    outcome stays internal_error unless the block sets another one.
    """
    call = LLMCall(
        generation=generation, attempt_number=attempt_number,
        outcome=LLMCall.Outcome.INTERNAL_ERROR, model_requested=model,
        request_params=request_params, feedback=feedback, started_at=timezone.now(),
    )
    try:
        yield call
    except BaseException as exc:
        call.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        call.finished_at = call.finished_at or timezone.now()
        call.save(force_insert=True)


def run_and_log(toolbox, call, block):
    """Run one tool_use block, log it, and return its tool_result block."""
    started_at = timezone.now()
    result, is_error = toolbox.run(block.name, block.input)
    LLMToolCall.objects.create(
        call=call, tool_use_id=block.id, name=block.name, input=block.input,
        result=result, is_error=is_error, started_at=started_at, finished_at=timezone.now(),
    )
    return {"type": "tool_result", "tool_use_id": block.id, "content": result, "is_error": is_error}


def add_response(call, raw, message, prices):
    """Copy the API response onto the call. `prices` is None for an unpriced model."""
    call.finished_at = timezone.now()
    call.response = message.model_dump(mode="json")
    call.message_id = message.id
    call.request_id = raw.request_id or ""
    call.model_returned = message.model
    call.stop_reason = message.stop_reason or ""
    call.sdk_retries = raw.retries_taken

    usage = message.usage
    call.input_tokens = usage.input_tokens  # does not include the cached tokens
    call.output_tokens = usage.output_tokens  # includes thinking
    details = usage.output_tokens_details
    call.thinking_tokens = details.thinking_tokens if details else None
    call.cache_read_tokens = usage.cache_read_input_tokens or 0
    call.cache_write_tokens = usage.cache_creation_input_tokens or 0
    if prices:
        call.prices = prices
        call.cost_usd = _cost(call, prices)


def _cost(call, prices):
    tokens = {
        "input": call.input_tokens,
        "output": call.output_tokens,
        "cache_read": call.cache_read_tokens,
        "cache_write": call.cache_write_tokens,
    }
    return sum(n * Decimal(str(prices[kind])) for kind, n in tokens.items()) / 1_000_000
