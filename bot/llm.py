"""One function, `ask`, that returns the model's next step as a dict. Works with three providers.

The model never calls tools directly. It fills in a small JSON form (STEP) and agent.py acts on it,
which keeps the loop identical for every provider.
"""
import json
import time

import anthropic
import openai

from . import config

STEP = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reasoning", "action", "queries", "search_phrases", "reply"],
    "properties": {
        "reasoning": {"type": "string", "description": "One or two short sentences."},
        "action": {"type": "string", "enum": ["lookup", "answer", "handoff"]},
        "queries": {"type": "array", "items": {"type": "string"}, "description": "SELECT statements, for lookup."},
        "search_phrases": {"type": "array", "items": {"type": "string"},
                           "description": "Names or words to match against stored values, for lookup."},
        "reply": {"type": "string", "description": "Message to the customer, for answer and handoff."},
    },
}


class ModelError(RuntimeError):
    pass


def ask(system: str, messages: list[dict], timeout: float, schema: dict = STEP) -> dict:
    """Ask for a filled-in form, within `timeout` seconds in total.

    A failed call is retried on the backup model if there is one, otherwise on the same model. The SDKs' own
    retries are off, because each one would start the full timeout again and miss the 30 second limit.
    """
    deadline = time.monotonic() + timeout
    call = _ask_anthropic if config.LLM_PROVIDER == "anthropic" else _ask_openai_style
    backup = config.LLM_BACKUP_MODEL or config.LLM_MODEL
    error = None
    for attempt, model in enumerate((config.LLM_MODEL, backup, backup)):
        time.sleep(min(attempt, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining < 1:
            break
        try:
            form = json.loads(call(model, system, messages, remaining, schema))
            if all(name in form for name in schema["required"]):
                return form
            error = "incomplete form"
        except (anthropic.APIError, openai.OpenAIError, ValueError, TypeError) as failure:
            error = type(failure).__name__  # the message could contain customer data, so keep only the type
    raise ModelError(f"Model call failed: {error}")


_clients: dict = {}


def _client(factory, **options):
    if factory not in _clients:
        _clients[factory] = factory(api_key=config.LLM_API_KEY or "missing", max_retries=0, **options)
    return _clients[factory]


def _ask_openai_style(model, system, messages, timeout, schema) -> str:
    """OpenAI, and Gemini through its OpenAI-compatible endpoint."""
    base_url = "https://generativelanguage.googleapis.com/v1beta/openai/" if config.LLM_PROVIDER == "gemini" else None
    response = _client(openai.OpenAI, base_url=base_url).with_options(timeout=timeout).chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, *messages],
        reasoning_effort=config.LLM_EFFORT,
        response_format={"type": "json_schema", "json_schema": {"name": "form", "strict": True, "schema": schema}},
    )
    return response.choices[0].message.content


def _ask_anthropic(model, system, messages, timeout, schema) -> str:
    response = _client(anthropic.Anthropic).with_options(timeout=timeout).beta.messages.create(
        model=model,
        max_tokens=8000,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=messages,
        output_config={"effort": config.LLM_EFFORT, "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason != "end_turn":
        raise ValueError(f"no usable output: {response.stop_reason}")
    return next(block.text for block in response.content if block.type == "text")
