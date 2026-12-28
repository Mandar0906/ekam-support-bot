"""One function, `ask`, that returns the model's next step as a dict. Works with three providers.

The model never calls tools directly. It fills in a small JSON form (STEP) and agent.py acts on it,
which keeps the loop identical for every provider.
"""
import json
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import anthropic
import openai

from . import config

STEP = {
    "type": "object",
    "additionalProperties": False,
    "required": ["question", "reasoning", "action", "queries", "search_phrases", "reply"],
    "properties": {
        "question": {"type": "string", "description": "The customer's message as one complete question in English: spelling "
                     "corrected, Hinglish translated, and every detail still in force from earlier turns filled in."},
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

    Models are tried in the order of config.MODELS. When one fails, or says nothing for HEDGE_AFTER seconds, the
    next is asked as well and the first usable form wins. A model that let us down goes to the back of the queue
    for COOL_OFF seconds, so a busy model costs one customer a short wait and not every step of every chat.
    """
    deadline = time.monotonic() + timeout
    waiting_line, running, error = _in_order(), {}, "timeout"
    pool = ThreadPoolExecutor(20)   # calls that lose the race finish unseen; each has its own timeout
    try:
        while (remaining := deadline - time.monotonic()) > 0.5:
            if not waiting_line:   # everyone has been asked, so go round again, leaving out calls still in progress
                if not running:    # every model refused: rate limited or busy, so pause first
                    time.sleep(min(config.RETRY_PAUSE, remaining))
                waiting_line = [m for m in _in_order() if m not in running.values()]
            if waiting_line:
                model = waiting_line.pop(0)
                running[pool.submit(_ask_once, model, system, messages, remaining, schema)] = model
            done, _ = wait(running, min(remaining, config.HEDGE_AFTER), FIRST_COMPLETED)
            if not done:
                _rest(model, config.COOL_OFF)
            for call in done:
                model = running.pop(call)
                try:
                    return call.result()
                except (anthropic.APIError, openai.OpenAIError, ValueError, TypeError) as failure:
                    error = type(failure).__name__   # the message could contain customer data, so keep only the type
                    _rest(model, config.DAY_LIMIT_COOL_OFF if "PerDay" in str(failure) else config.COOL_OFF)
    finally:
        pool.shutdown(wait=False)
    raise ModelError(f"Model call failed: {error}")


def _in_order() -> list[str]:
    return sorted(config.MODELS, key=lambda model: _resting_until.get(model, 0) > time.monotonic())


_resting_until: dict[str, float] = {}


def _rest(model: str, seconds: float) -> None:
    _resting_until[model] = time.monotonic() + seconds


def _ask_once(model, system, messages, timeout, schema) -> dict:
    call = _ask_anthropic if config.LLM_PROVIDER == "anthropic" else _ask_openai_style
    form = json.loads(call(model, system, messages, timeout, schema))
    if not all(name in form for name in schema["required"]):
        raise ValueError("incomplete form")
    return form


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
