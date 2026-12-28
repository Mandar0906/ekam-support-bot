"""Replies are due within 30 seconds, whatever the model or the database does. No server is needed."""
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from bot import agent, config, explore, llm
from bot.database import Result

FORM = '{"question": "", "reasoning": "", "action": "answer", "queries": [], "search_phrases": [], "reply": "Hi"}'


@pytest.fixture
def model(monkeypatch):
    """Replace the provider with `behave(model_name)`. Returns the list of models that were asked."""
    def install(behave, models=("main", "backup"), hedge=0.3):
        asked = []

        def call(name, *_):
            asked.append(name)
            return behave(name)

        for provider in ("_ask_openai_style", "_ask_anthropic"):
            monkeypatch.setattr(llm, provider, call)
        for setting, value in {"MODELS": models, "HEDGE_AFTER": hedge, "RETRY_PAUSE": 0.2}.items():
            monkeypatch.setattr(config, setting, value)
        monkeypatch.setattr(llm, "_resting_until", {})
        monkeypatch.setattr(llm, "_sent", {})
        return asked
    return install


def test_silent_models_never_pass_the_time_limit(model):
    asked = model(lambda name: time.sleep(3))
    started = time.monotonic()
    with pytest.raises(llm.ModelError):
        llm.ask("", [], timeout=1.5)
    assert time.monotonic() - started < 2 and asked[:2] == ["main", "backup"]


def test_backup_answers_when_the_main_model_is_slow_and_goes_first_next_time(model):
    asked = model(lambda name: time.sleep(2) or FORM if name == "main" else FORM)
    started = time.monotonic()
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"
    assert time.monotonic() - started < 1
    llm.ask("", [], timeout=5)
    assert asked == ["main", "backup", "backup"]


def test_a_silent_backup_does_not_stop_the_main_model_being_asked_again(model):
    main_outcomes = ["", FORM]
    model(lambda name: main_outcomes.pop(0) if name == "main" else time.sleep(3))
    started = time.monotonic()
    assert llm.ask("", [], timeout=5)["reply"] == "Hi" and time.monotonic() - started < 1


def test_a_model_out_of_daily_requests_rests_for_longer(model):
    def behave(name):
        if name == "main":
            raise ValueError("quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        return FORM

    model(behave)
    llm.ask("", [], timeout=5)
    assert llm._resting_until["main"] - time.monotonic() > config.COOL_OFF


def test_models_that_refuse_are_asked_again_after_a_pause(model):
    outcomes = ["", "", "", FORM]
    model(lambda name: outcomes.pop(0))
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"


def test_one_unusable_answer_is_retried_without_a_backup(model):
    outcomes = ["not json", FORM]
    model(lambda name: outcomes.pop(0), models=["only"])
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"


def test_a_model_is_never_asked_beyond_its_limit_per_minute(model, monkeypatch):
    asked = model(lambda name: FORM)
    monkeypatch.setattr(config, "REQUESTS_PER_MINUTE", {"main": 2, "backup": 1})
    for _ in range(3):
        llm.ask("", [], timeout=2)
    with pytest.raises(llm.ModelError, match="no free requests left"):
        llm.ask("", [], timeout=1)
    assert asked == ["main", "main", "backup"]
    monkeypatch.setitem(llm._sent, "main", [time.monotonic() - 61] * 2)   # a minute later
    assert llm.ask("", [], timeout=2)["reply"] == "Hi"


def test_there_is_room_until_half_the_requests_are_used(model, monkeypatch):
    model(lambda name: FORM)
    monkeypatch.setattr(config, "REQUESTS_PER_MINUTE", {"main": 4, "backup": 4})
    for expected in (True, True, True, True, False):
        assert llm.has_room() is expected
        llm.ask("", [], timeout=2)
    monkeypatch.setattr(llm, "_sent", {"main": [time.monotonic()] * 2})
    assert llm.has_room()
    llm._rest("backup", 60)   # its unused requests no longer count
    assert not llm.has_room()


def test_cohere_is_asked_in_its_own_way(monkeypatch):
    sent = {}

    class FakeClient:
        def __init__(self, **options):
            sent.update(options)
            self.chat = self.completions = self

        def with_options(self, **_):
            return self

        def create(self, **request):
            sent.update(request)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=FORM))])

    monkeypatch.setattr(llm.openai, "OpenAI", FakeClient)
    monkeypatch.setattr(llm, "_clients", {})
    monkeypatch.setenv("COHERE_API_KEY", "test")
    llm._ask_once(f"cohere:{config.COHERE_MODEL}", "", [], 5, llm.STEP)
    assert sent["base_url"] == config.BASE_URLS["cohere"] and sent["api_key"] == "test" and sent["model"] == config.COHERE_MODEL
    assert sent["reasoning_effort"] == "none" and sent["response_format"]["type"] == "json_object"


@pytest.mark.parametrize("key, last", [("", "gemini-3-flash-preview"), ("test", f"cohere:{config.COHERE_MODEL}")])
def test_cohere_joins_last_and_only_with_a_key(key, last):
    settings = {"PATH": os.environ["PATH"], "GEMINI_API_KEY": "test", "COHERE_API_KEY": key}
    command = [sys.executable, "-c", "from bot import config; print(config.MODELS[-1])"]
    assert subprocess.run(command, env=settings, capture_output=True, text=True, check=True).stdout.strip() == last


def test_slow_query_does_not_hold_up_the_others():
    class SlowDatabase:
        def run_model_query(self, sql):
            time.sleep(1.5 if sql == "slow" else 0)
            return Result(["n"], [(7,)])

    started, turn = time.monotonic(), agent.Turn("")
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
