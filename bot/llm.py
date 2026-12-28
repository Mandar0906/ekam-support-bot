"""One function, `ask`, that returns the model's next step as a dict. Works with several providers.

The model never calls tools directly. It fills in a small JSON form (STEP) and agent.py acts on it,
which keeps the loop identical for every provider.
"""
import json
import os
import threading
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

    Models are tried in the order of config.MODELS, skipping any with no requests left this minute. When one fails,
    or says nothing for HEDGE_AFTER seconds, the next is asked as well and the first usable form wins. A model that
    let us down goes to the back of the queue for a while. When nobody can be asked, wait RETRY_PAUSE and look again.
    """
    deadline = time.monotonic() + timeout
    running, failed, error = {}, set(), "no free requests left"
    pool = ThreadPoolExecutor(20)   # calls that lose the race finish unseen; each has its own timeout
    try:
        while (remaining := deadline - time.monotonic()) > 0.5:
            candidates = [m for m in _in_order() if m not in failed and m not in running.values()]
            model = next((m for m in candidates if _take_request(m)), None)
            if model:
                running[pool.submit(_ask_once, model, system, messages, remaining, schema)] = model
            else:
                failed.clear()   # after the pause, those that failed may be asked again
            pause = min(remaining, config.HEDGE_AFTER if model else config.RETRY_PAUSE)
            if not running:
                time.sleep(pause)
                continue
            done, _ = wait(running, pause, FIRST_COMPLETED)
            if model and not done:
                _rest(model, config.COOL_OFF)
                error = "timeout"
            for call in done:
                name = running.pop(call)
                try:
                    return call.result()
                except (anthropic.APIError, openai.OpenAIError, ValueError, TypeError) as failure:
                    error = type(failure).__name__   # the message could contain customer data, so keep only the type
                    _rest(name, config.DAY_LIMIT_COOL_OFF if "PerDay" in str(failure) else config.COOL_OFF)
                    failed.add(name)
    finally:
        pool.shutdown(wait=False)
    raise ModelError(f"Model call failed: {error}")


# --- Which model to ask, and how often ---------------------------------------

_resting_until: dict[str, float] = {}
_sent: dict[str, list[float]] = {}   # when each model was asked during the last minute
_sent_lock = threading.Lock()


def _resting(model: str) -> bool:
    return _resting_until.get(model, 0) > time.monotonic()


def _rest(model: str, seconds: float) -> None:
    _resting_until[model] = time.monotonic() + seconds


def _in_order() -> list[str]:
    return sorted(config.MODELS, key=_resting)


def _per_minute(model: str) -> int:
    return config.REQUESTS_PER_MINUTE.get(model, config.DEFAULT_PER_MINUTE)


def _used(model: str) -> int:
    """Requests sent in the last 60 seconds. Call it with the lock held."""
    _sent[model] = [sent for sent in _sent.get(model, []) if time.monotonic() - sent < 60]
    return len(_sent[model])


def _take_request(model: str) -> bool:
    """Count one request against the model's limit, or return False if it has none left this minute."""
    with _sent_lock:
        if _used(model) >= _per_minute(model):
            return False
        _sent[model].append(time.monotonic())
        return True


def has_room() -> bool:
    """True while less than half of this minute's requests are used. A model that is resting offers none."""
    ready = [model for model in config.MODELS if not _resting(model)]
    with _sent_lock:
        return sum(map(_used, ready)) < sum(map(_per_minute, ready)) / 2


# --- The providers -----------------------------------------------------------

def _ask_once(model, system, messages, timeout, schema) -> dict:
    call = _ask_anthropic if config.split_model(model)[0] == "anthropic" else _ask_openai_style
    form = json.loads(call(model, system, messages, timeout, schema))
    if not all(name in form for name in schema["required"]):
        raise ValueError("incomplete form")
    return form


_clients: dict = {}


def _client(provider, factory, **options):
    if provider not in _clients:
        key = os.getenv(config.KEY_NAMES[provider]) or "missing"
        _clients[provider] = factory(api_key=key, max_retries=0, **options)
    return _clients[provider]


def _ask_openai_style(model, system, messages, timeout, schema) -> str:
    """OpenAI, and the providers with an OpenAI-compatible endpoint."""
    provider, name = config.split_model(model)
    form, effort = {"type": "json_schema", "json_schema": {"name": "form", "strict": True, "schema": schema}}, config.LLM_EFFORT
    if provider == "cohere":   # spells the form differently, and knows only "none" and "high"
        form, effort = {"type": "json_object", "schema": schema}, "none"
    client = _client(provider, openai.OpenAI, base_url=config.BASE_URLS.get(provider))
    response = client.with_options(timeout=timeout).chat.completions.create(
        model=name,
        messages=[{"role": "system", "content": system}, *messages],
        reasoning_effort=effort,
        response_format=form,
    )
    return response.choices[0].message.content


def _ask_anthropic(model, system, messages, timeout, schema) -> str:
    response = _client("anthropic", anthropic.Anthropic).with_options(timeout=timeout).beta.messages.create(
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
