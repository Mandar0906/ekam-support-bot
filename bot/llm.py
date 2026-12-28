"""One function, `ask`, that returns the model's next step as a dict. Works with several providers.

The model never calls tools directly. It fills in a small JSON form (STEP) and agent.py acts on it,
which keeps the loop identical for every provider.
"""
import functools
import json
import os
import threading
import time
from collections import deque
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
    """Ask for a filled-in form, within `timeout` seconds in total. The first usable form wins.

    One model is asked at a time. If it fails, or is silent for HEDGE_AFTER seconds, the next one is asked as well.
    `not_before` says when each model may be asked again for this same form.
    """
    deadline = time.monotonic() + timeout
    calls, not_before, problem = {}, {}, "no free requests left"
    pool = ThreadPoolExecutor(20)   # calls that lose the race finish unseen; each has its own timeout
    try:
        while (remaining := deadline - time.monotonic()) > 0.5:
            allowed = [model for model in by_preference() if not_before.get(model, 0) <= time.monotonic()]
            model = next((model for model in allowed if traffic(model).take()), None)
            if model:
                calls[pool.submit(_ask_once, model, system, messages, remaining, schema)] = model
                not_before[model] = time.monotonic() + config.HEDGE_AFTER * 0.9
            answered = _wait_for_any(calls, min(remaining, config.HEDGE_AFTER if model else config.RETRY_PAUSE))
            if model and not answered:
                traffic(model).rest(config.COOL_OFF)
                problem = "timeout"
            for call in answered:
                model = calls.pop(call)
                try:
                    return call.result()
                except (anthropic.APIError, openai.OpenAIError, ValueError, TypeError) as error:
                    problem = type(error).__name__   # the message could contain customer data, so keep only the type
                    traffic(model).rest(config.DAY_LIMIT_COOL_OFF if "PerDay" in str(error) else config.COOL_OFF)
                    not_before[model] = time.monotonic() + config.RETRY_PAUSE * 0.9
    finally:
        pool.shutdown(wait=False)
    raise ModelError(f"Model call failed: {problem}")


def _wait_for_any(calls: dict, seconds: float) -> set:
    if not calls:
        time.sleep(seconds)
        return set()
    return wait(calls, seconds, FIRST_COMPLETED).done


# --- Keeping within the free limits ------------------------------------------

class Traffic:
    """What we have asked of one model lately. Shared by all conversations."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.asked_at = deque()
        self.back_at = 0.0   # a model that let us down is asked last until then
        self.lock = threading.Lock()

    def left(self) -> int:
        """Requests still free in the current minute."""
        while self.asked_at and self.asked_at[0] < time.monotonic() - 60:
            self.asked_at.popleft()
        return self.per_minute - len(self.asked_at)

    def take(self) -> bool:
        """Use one request, if there is one."""
        with self.lock:
            if self.left() <= 0:
                return False
            self.asked_at.append(time.monotonic())
            return True

    def rest(self, seconds: float) -> None:
        self.back_at = time.monotonic() + seconds

    def resting(self) -> bool:
        return self.back_at > time.monotonic()


_traffic: dict[config.Model, Traffic] = {}


def traffic(model: config.Model) -> Traffic:
    return _traffic.setdefault(model, Traffic(model.per_minute))


def by_preference() -> list[config.Model]:
    return sorted(config.MODELS, key=lambda model: traffic(model).resting())


def can_afford_extra() -> bool:
    """Whether to spend a request on something optional: the models that are working have over half their minute left."""
    working = [traffic(model) for model in config.MODELS if not traffic(model).resting()]
    left = 0
    for each in working:
        with each.lock:
            left += each.left()
    return left * 2 > sum(each.per_minute for each in working)


# --- The providers -----------------------------------------------------------

def _ask_once(model: config.Model, system, messages, timeout, schema) -> dict:
    call = _ask_anthropic if model.provider == "anthropic" else _ask_openai_style
    form = json.loads(call(model, system, messages, timeout, schema))
    if not all(name in form for name in schema["required"]):
        raise ValueError("incomplete form")
    return form


@functools.cache
def _client(provider: str):
    """One client per provider, so that connections are reused. We do our own retrying."""
    details = config.PROVIDERS[provider]
    options = {"api_key": os.getenv(details.key_name) or "missing", "max_retries": 0}
    return anthropic.Anthropic(**options) if provider == "anthropic" else openai.OpenAI(base_url=details.url, **options)


def _ask_openai_style(model, system, messages, timeout, schema) -> str:
    """OpenAI, and the providers that copy its API."""
    if model.provider == "cohere":   # its copy takes the form in another shape, and has no medium effort
        settings = {"response_format": {"type": "json_object", "schema": schema}, "reasoning_effort": "none"}
    else:
        settings = {"response_format": {"type": "json_schema", "json_schema": {"name": "form", "strict": True, "schema": schema}},
                    "reasoning_effort": config.LLM_EFFORT}
    response = _client(model.provider).with_options(timeout=timeout).chat.completions.create(
        model=model.name, messages=[{"role": "system", "content": system}, *messages], **settings)
    return response.choices[0].message.content


def _ask_anthropic(model, system, messages, timeout, schema) -> str:
    response = _client("anthropic").with_options(timeout=timeout).beta.messages.create(
        model=model.name,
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
