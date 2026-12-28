"""Replies are due within 30 seconds, whatever the model or the database does. No server is needed."""
import time

import pytest

from bot import agent, config, explore, llm
from bot.database import Result

FORM = '{"reasoning": "", "action": "answer", "queries": [], "search_phrases": [], "reply": "Hi"}'


def test_failed_model_calls_share_one_time_limit(monkeypatch):
    given = []

    def slow_failure(model, system, messages, timeout, schema):
        given.append(timeout)
        time.sleep(0.3)
        raise ValueError

    monkeypatch.setattr(llm, "_ask_openai_style", slow_failure)
    monkeypatch.setattr(llm, "_ask_anthropic", slow_failure)
    started = time.monotonic()
    with pytest.raises(llm.ModelError):
        llm.ask("", [], timeout=2.5)
    assert time.monotonic() - started < 3 and given == sorted(given, reverse=True) and len(given) == 2


def test_one_failed_model_call_is_retried(monkeypatch):
    outcomes = ["not json", FORM]
    for name in ("_ask_openai_style", "_ask_anthropic"):
        monkeypatch.setattr(llm, name, lambda *_: outcomes.pop(0))
    assert llm.ask("", [], timeout=10)["reply"] == "Hi"


def test_slow_query_does_not_hold_up_the_others():
    class SlowDatabase:
        def run_model_query(self, sql):
            time.sleep(1.5 if sql == "slow" else 0)
            return Result(["n"], [(7,)])

    started, turn = time.monotonic(), agent.Turn("", "")
    step = {"search_phrases": [], "queries": ["slow", "quick"]}
    text = agent.look_up(SlowDatabase(), None, step, turn, deadline=time.monotonic() + 3.5)
    assert time.monotonic() - started < 1.2
    assert "took too long" in text and turn.queries == ["quick"]


def test_unexpected_error_becomes_a_handoff(monkeypatch):
    monkeypatch.setattr(agent, "work_out_reply", lambda *_, **__: 1 / 0)
    assert agent.respond(None, agent.Session(), "hi").handoff is True


def test_stale_schema_is_refreshed_in_the_background(monkeypatch):
    def slow_explore(db):
        time.sleep(0.3)
        return new

    db = object()
    old, new = (explore.Schema({}, [], [], explored_at=t) for t in (time.time() - config.SCHEMA_TTL - 1, time.time()))
    monkeypatch.setitem(explore._schemas, db, old)
    monkeypatch.setattr(explore, "explore", slow_explore)
    assert explore.get_schema(db) is old
    time.sleep(0.6)
    assert explore.get_schema(db) is new
