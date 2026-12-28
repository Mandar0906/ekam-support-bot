"""Replies are due within 30 seconds, whatever the model or the database does. No server is needed."""
import time
from types import SimpleNamespace

import pytest

from bot import agent, config, explore, llm
from bot.database import Result

FORM = '{"question": "", "reasoning": "", "action": "answer", "queries": [], "search_phrases": [], "reply": "Hi"}'


@pytest.fixture
def model(monkeypatch):
    """Replace the provider with `behave(model_name)`. Returns the list of models that were asked."""
    def install(behave, hedge=0.3, **limits):
        asked = []

        def call(model, *_):
            asked.append(model.name)
            return behave(model.name)

        for provider in ("_ask_openai_style", "_ask_anthropic"):
            monkeypatch.setattr(llm, provider, call)
        models = [config.Model("gemini", name, limit) for name, limit in (limits or {"main": 99, "backup": 99}).items()]
        for setting, value in {"MODELS": models, "HEDGE_AFTER": hedge, "RETRY_PAUSE": 0.2}.items():
            monkeypatch.setattr(config, setting, value)
        monkeypatch.setattr(llm, "_traffic", {})
        return asked
    return install


def test_silent_models_never_pass_the_time_limit(model):
    asked = model(lambda name: time.sleep(3))
    started = time.monotonic()
    with pytest.raises(llm.ModelError):
        llm.ask("", [], timeout=1.5)
    assert time.monotonic() - started < 2 and asked[:3] == ["main", "backup", "main"]


def test_backup_answers_when_the_main_model_is_slow_and_goes_first_next_time(model):
    asked = model(lambda name: time.sleep(2) or FORM if name == "main" else FORM)
    started = time.monotonic()
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"
    assert time.monotonic() - started < 1
    llm.ask("", [], timeout=5)
    assert asked == ["main", "backup", "backup"]


def test_the_only_model_is_asked_once_more_when_it_goes_silent(model):
    outcomes = [3, 0]
    asked = model(lambda name: time.sleep(outcomes.pop(0)) or FORM, only=99)
    started = time.monotonic()
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"
    assert time.monotonic() - started < 1 and asked == ["only", "only"]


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
    assert llm.traffic(config.MODELS[0]).back_at - time.monotonic() > config.COOL_OFF


def test_models_that_refuse_are_asked_again_after_a_pause(model):
    outcomes = ["", "", "", FORM]
    model(lambda name: outcomes.pop(0))
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"


def test_one_unusable_answer_is_retried_without_a_backup(model):
    outcomes = ["not json", FORM]
    model(lambda name: outcomes.pop(0), only=99)
    assert llm.ask("", [], timeout=5)["reply"] == "Hi"


def test_a_model_is_never_asked_beyond_its_limit_per_minute(model):
    asked = model(lambda name: FORM, main=2, backup=1)
    for _ in range(3):
        llm.ask("", [], timeout=2)
    with pytest.raises(llm.ModelError, match="no free requests left"):
        llm.ask("", [], timeout=1)
    assert asked == ["main", "main", "backup"]
    llm.traffic(config.MODELS[0]).asked_at[0] -= 61   # a minute later
    llm.ask("", [], timeout=2)
    assert asked[-1] == "main"


def test_extras_are_affordable_until_half_the_minute_is_used(model):
    model(lambda name: FORM, main=4, backup=4)
    main, backup = map(llm.traffic, config.MODELS)
    assert main.take() and main.take() and main.take() and llm.can_afford_extra()
    assert main.take() and not llm.can_afford_extra()
    main.rest(60)   # only the backup counts now, and it is unused
    assert llm.can_afford_extra()


def test_cohere_gets_the_form_in_its_own_shape(monkeypatch):
    requests = []

    def create(**request):
        requests.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=FORM))])

    fake = SimpleNamespace(with_options=lambda timeout: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(llm, "_client", lambda provider: fake)
    for provider in ("cohere", "gemini"):
        assert llm._ask_once(config.Model(provider, "m", 9), "", [], 5, llm.STEP)["reply"] == "Hi"
    assert [r["response_format"]["type"] for r in requests] == ["json_object", "json_schema"]
    assert [r["reasoning_effort"] for r in requests] == ["none", config.LLM_EFFORT]


@pytest.mark.parametrize("settings, expected", [
    ({"GEMINI_API_KEY": "x"}, ["gemini", "gemini", "gemini"]),
    ({"GEMINI_API_KEY": "x", "COHERE_API_KEY": "x"}, ["gemini", "gemini", "gemini", "cohere"]),
    ({"GEMINI_API_KEY": "x", "COHERE_API_KEY": "x", "LLM_MODELS": "one"}, ["gemini", "cohere"]),
    ({"GEMINI_API_KEY": "x", "COHERE_API_KEY": "x", "LLM_PROVIDER": "cohere"}, ["cohere"]),
    ({}, []),
])
def test_every_provider_with_a_key_takes_part(settings, expected):
    assert [model.provider for model in config.choose_models(settings)] == expected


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
