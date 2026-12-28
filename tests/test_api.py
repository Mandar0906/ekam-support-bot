"""End-to-end tests of the API and the agent loop, with a scripted stand-in for the model.

Needs a PostgreSQL server: TEST_DATABASE_SERVER=postgresql://postgres@localhost:5432 pytest
The clinic, tours and courses databases must be loaded first (see evals/README.md).
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from bot import agent, api, explore
from bot.database import connect
from bot.explore import get_schema
from bot.llm import ModelError

SERVER = os.getenv("TEST_DATABASE_SERVER")
pytestmark = pytest.mark.skipif(not SERVER, reason="TEST_DATABASE_SERVER is not set")
client = TestClient(api.app)


def script(monkeypatch, *steps):
    """Make the model return these steps in order, and record what it was shown."""
    shown, remaining = [], list(steps)

    def fake_ask(system, messages, timeout):
        shown.append(messages[-1]["content"])
        step = remaining.pop(0)
        if isinstance(step, Exception):
            raise step
        return {"reasoning": "", "queries": [], "search_phrases": [], "reply": "", **step}

    monkeypatch.setattr(agent, "ask", fake_ask)
    return shown


def say(message, session="s1", source=None):
    source = source or client.post("/connect", json={"db_url": f"{SERVER}/clinic"}).json()["source_id"]
    response = client.post("/chat", json={"source_id": source, "session_id": session, "message": message})
    assert response.status_code == 200 and set(response.json()) == {"answer", "handoff"}
    return response.json()


FEE = {"action": "lookup", "queries": ["SELECT consult_fee FROM doctors WHERE name ILIKE '%kavya%'"]}


def test_lookup_then_reviewed_answer(monkeypatch):
    shown = script(monkeypatch, FEE, *[{"action": "answer", "reply": "Dr Kavya Rao charges Rs 900."}] * 2)
    assert say("kavya rao ki fees?", "a") == {"answer": "Dr Kavya Rao charges Rs 900.", "handoff": False}
    assert "Dr Kavya Rao" in shown[0] and "900" in shown[1] and "check your draft" in shown[2]


def test_invented_price_is_sent_back_then_handed_off(monkeypatch):
    shown = script(monkeypatch, FEE, {"action": "answer", "reply": "It is Rs 950."}, {"action": "handoff", "reply": "A colleague will help."})
    assert say("fees?", "b") == {"answer": "A colleague will help.", "handoff": True}
    assert "950" in shown[2]


def test_follow_up_sees_the_conversation(monkeypatch):
    script(monkeypatch, FEE, *[{"action": "answer", "reply": "Rs 900."}] * 2)
    say("kavya fees?", "c")
    shown = script(monkeypatch, {"action": "answer", "reply": "Still Rs 900."})
    assert say("sure?", "c")["handoff"] is False
    assert "Customer: kavya fees?" in shown[0]
    shown = script(monkeypatch, {"action": "answer", "reply": "Hello!"})
    say("hi", "another session")
    assert "kavya" not in shown[0]


def test_bad_sql_is_explained_to_the_model(monkeypatch):
    shown = script(monkeypatch, {"action": "lookup", "queries": ["SELECT nope FROM doctors", "DROP TABLE doctors"]}, {"action": "handoff"})
    assert say("x", "d")["handoff"] is True
    assert "ERROR" in shown[1] and "REFUSED" in shown[1]


def test_admitting_ignorance_counts_as_a_handoff(monkeypatch):
    script(monkeypatch, {"action": "answer", "reply": "I do not have information about parking."})
    assert say("parking?", "f")["handoff"] is True


def test_model_failure_hands_off(monkeypatch):
    script(monkeypatch, ModelError("down"))
    assert say("x", "e")["handoff"] is True


def test_bad_requests():
    assert client.post("/connect", json={"db_url": "postgresql://nobody@localhost:1/x"}).status_code == 400
    assert client.post("/chat", json={"source_id": "?", "session_id": "s", "message": "hi"}).status_code == 404


@pytest.mark.parametrize("name, expected", [
    ("tours", {("Bookings.Departure", "Departures.DepartureID"), ("Departures.Pkg", "TourPackages.PackageCode"), ("Departures.GuideRef", "Guides.GuideCode")}),
    ("courses", {("batch.crs_id", "crs.cid"), ("batch.tchr_id", "tchr.tid"), ("enrol.stu_id", "stu.sid"), ("enrol.batch_id", "batch.bid")}),
])
def test_undeclared_links_are_found(name, expected):
    links = get_schema(connect(f"{SERVER}/{name}")).links
    assert {(f"{x.table.split('.')[1]}.{x.column}", f"{x.to_table.split('.')[1]}.{x.to_column}") for x in links} == expected


def test_a_table_too_slow_to_read_does_not_block_the_rest(monkeypatch):
    original = explore.profile

    def slow_for_doctors(db, table):
        if table.name == "doctors":
            raise psycopg.errors.QueryCanceled
        original(db, table)

    monkeypatch.setattr(explore, "profile", slow_for_doctors)
    text = explore.explore(connect(f"{SERVER}/clinic")).text
    assert "TABLE doctors (many rows)" in text and "consult_fee" in text and "ALL ROWS" in text
