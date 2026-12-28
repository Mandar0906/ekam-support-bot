"""End-to-end tests of the API and the agent loop, with a scripted stand-in for the model.

Needs a PostgreSQL server: TEST_DATABASE_SERVER=postgresql://postgres@localhost:5432 pytest
The four databases in evals/businesses, and an empty one called blank, must be loaded first (see evals/README.md).
"""
import datetime
import json
import os
import pathlib
import time
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient

from bot import agent, api, config, explore, llm, prompts
from bot.database import connect
from bot.explore import get_schema
from bot.llm import ModelError

SERVER = os.getenv("TEST_DATABASE_SERVER")
pytestmark = pytest.mark.skipif(not SERVER, reason="TEST_DATABASE_SERVER is not set")
client = TestClient(api.app)


@pytest.fixture(autouse=True)
def plenty_of_requests(monkeypatch):
    monkeypatch.setattr(agent, "can_afford_extra", lambda: True)


def script(monkeypatch, *steps):
    """Make the model return these steps in order, and record what it was shown."""
    shown, remaining = [], list(steps)

    def fake_ask(system, messages, timeout):
        shown.append(messages[-1]["content"])
        step = remaining.pop(0)
        if isinstance(step, Exception):
            raise step
        return {"question": "", "reasoning": "", "queries": [], "search_phrases": [], "reply": "", **step}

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
    script(monkeypatch, {**FEE, "question": "What does Dr Kavya Rao charge?"}, *[{"action": "answer", "reply": "Dr Kavya Rao charges Rs 900."}] * 2)
    say("kavya fees?", "c")
    shown = script(monkeypatch, *[{"action": "answer", "reply": "Still Rs 900."}] * 2)
    assert say("sure?", "c")["handoff"] is False
    assert "Customer: kavya fees?" in shown[0] and "(meaning: What does Dr Kavya Rao charge?)" in shown[0] and "consult_fee" in shown[0]
    shown = script(monkeypatch, *[{"action": "answer", "reply": "Hello!"}] * 2)
    say("hi", "another session")
    assert "kavya" not in shown[0]


KAVYA = {"action": "answer", "reply": "Dr Kavya Rao charges Rs 900."}


def test_when_requests_run_low_only_doubtful_drafts_are_reviewed(monkeypatch):
    monkeypatch.setattr(agent, "can_afford_extra", lambda: False)
    script(monkeypatch, FEE, KAVYA)
    assert say("kavya rao fees", "g1")["handoff"] is False
    nothing_found = {"action": "lookup", "queries": ["SELECT 1 FROM doctors WHERE name = 'x'"]}
    refused = {"action": "lookup", "queries": ["DROP TABLE doctors"]}
    for number, doubt in enumerate([nothing_found, refused, {"action": "answer", "reply": "Dr Kavya Rao charges Rs 950."}]):
        shown = script(monkeypatch, FEE, doubt, KAVYA, KAVYA)
        assert say("kavya rao fees", f"g2{number}")["handoff"] is False and "check your draft" in shown[3]


def test_a_checked_draft_is_sent_when_its_review_cannot_run(monkeypatch):
    script(monkeypatch, FEE, KAVYA, ModelError("no free requests left"))
    assert say("kavya rao fees", "h1") == {"answer": "Dr Kavya Rao charges Rs 900.", "handoff": False}
    script(monkeypatch, FEE, KAVYA)
    monkeypatch.setattr(config, "MAX_STEPS", 2)
    assert say("kavya rao fees", "h2")["handoff"] is False


def test_a_reply_in_an_indian_script_is_always_reviewed(monkeypatch):
    monkeypatch.setattr(agent, "can_afford_extra", lambda: False)
    marathi = {"action": "answer", "reply": "Dr Kavya Rao यांची फी Rs 900 आहे."}
    shown = script(monkeypatch, FEE, marathi, marathi)
    assert say("kavya rao fees", "m1")["handoff"] is False and "check your draft" in shown[2]


def test_a_review_that_repeats_the_facts_does_not_become_a_handoff(monkeypatch):
    script(monkeypatch, FEE, KAVYA, {"action": "handoff", "reply": "The fee is Rs 900. A team member will help you."})
    assert say("kavya rao fees", "r1") == {"answer": KAVYA["reply"], "handoff": False}
    for doubt in ("A team member will help you.", "The fee is Rs 950. A team member will help you."):
        script(monkeypatch, FEE, KAVYA, {"action": "handoff", "reply": doubt})
        assert say("kavya rao fees", "r2" + doubt)["handoff"] is True
    script(monkeypatch, FEE, {"action": "handoff", "reply": "You paid Rs 900. A team member will refund you."})
    assert say("refund my kavya rao fees", "r3")["handoff"] is True


def test_a_figure_the_reply_skips_forces_a_review(monkeypatch):
    monkeypatch.setattr(agent, "can_afford_extra", lambda: False)
    shown = script(monkeypatch, FEE, KAVYA, {"action": "handoff"})
    assert say("fees of kavya rao clinic 2.0", "g3")["handoff"] is True and "check your draft" in shown[2]
    script(monkeypatch, FEE, KAVYA)
    assert say("is kavya rao under rs 900", "g4")["handoff"] is False


@pytest.mark.parametrize("reply", ["Dr Sunita Verma charges Rs 900.", "Dr Kavya Rao charges Rs 950."])
def test_a_draft_that_failed_the_check_in_code_is_never_sent(monkeypatch, reply):
    script(monkeypatch, FEE, {"action": "answer", "reply": reply}, ModelError("no free requests left"))
    assert say("kavya rao fees", "h3") == {"answer": prompts.HANDOFF_REPLY, "handoff": True}


def test_a_draft_the_review_rejected_is_not_sent_later(monkeypatch):
    script(monkeypatch, FEE, KAVYA, FEE, ModelError("no free requests left"))
    assert say("kavya rao fees", "h4")["handoff"] is True


def test_a_draft_changed_after_the_review_is_reviewed_again(monkeypatch):
    good, bad = ({"action": "answer", "reply": f"Dr Kavya Rao charges Rs {fee}."} for fee in (900, 950))
    shown = script(monkeypatch, FEE, good, bad, good, good)
    assert say("kavya rao fees", "j")["handoff"] is False
    assert ["check your draft" in text for text in shown] == [False, False, True, False, True]


def test_swapped_fees_never_reach_the_customer(monkeypatch):
    both = {"action": "lookup", "queries": ["SELECT name, consult_fee FROM doctors WHERE spec_id = 1"]}
    shown = script(monkeypatch, both, {"action": "answer", "reply": "Dr Kavya Rao is Rs 600 and Dr Arjun Pillai is Rs 900."}, {"action": "handoff"})
    assert say("skin doctor fees", "k")["handoff"] is True and "600 is not in the row for Dr Kavya Rao" in shown[2]


def test_bad_sql_is_explained_to_the_model(monkeypatch):
    shown = script(monkeypatch, {"action": "lookup", "queries": ["SELECT nope FROM doctors", "DROP TABLE doctors"]}, {"action": "handoff"})
    assert say("x", "d")["handoff"] is True
    assert "ERROR" in shown[1] and "REFUSED" in shown[1]


def test_admitting_ignorance_counts_as_a_handoff(monkeypatch):
    script(monkeypatch, {"action": "answer", "reply": "I do not have information about parking."})
    assert say("parking?", "f")["handoff"] is True
    assert agent.admits_ignorance("For order 88 I don't have details.", "where is order 88")
    assert not agent.admits_ignorance("The fee is Rs 900. I don't have details on parking, so a team member can confirm.", "fee? parking?")


def test_health_reports_whether_a_key_is_set(monkeypatch):
    monkeypatch.setattr(config, "MODELS", [])
    assert client.get("/health").json()["key_set"] is False


def test_model_failure_hands_off(monkeypatch):
    script(monkeypatch, ModelError("down"))
    assert say("x", "e")["handoff"] is True


def test_bad_requests():
    assert client.post("/connect", json={"db_url": "postgresql://nobody@localhost:1/x"}).status_code == 400
    assert client.post("/chat", json={"source_id": "?", "session_id": "s", "message": "hi"}).status_code == 404


@pytest.mark.parametrize("name, expected", [
    ("tours", {("Bookings.Departure", "Departures.DepartureID"), ("Departures.Pkg", "TourPackages.PackageCode"), ("Departures.GuideRef", "Guides.GuideCode"),
               ("Add-On Extras (2027) %.For Package", "TourPackages.PackageCode")}),
    ("courses", {("batch.crs_id", "crs.cid"), ("batch.tchr_id", "tchr.tid"), ("enrol.stu_id", "stu.sid"), ("enrol.batch_id", "batch.bid"),
                 ("v_fee.ttl", "crs.ttl"), ("crs.ttl", "v_fee.ttl")}),
])
def test_undeclared_links_are_found(name, expected):
    links = get_schema(connect(f"{SERVER}/{name}")).links
    assert {(f"{x.table.split('.')[1]}.{x.column}", f"{x.to_table.split('.')[1]}.{x.to_column}") for x in links} == expected


def explored(name):
    return explore.explore(connect(f"{SERVER}/{name}"))


def test_a_table_too_slow_to_read_does_not_block_the_rest(monkeypatch):
    original = explore.profile

    def slow_for_doctors(db, table):
        if table.name == "doctors":
            raise psycopg.errors.QueryCanceled
        original(db, table)

    monkeypatch.setattr(explore, "profile", slow_for_doctors)
    monkeypatch.setattr(explore, "try_to", lambda work, *args: work(*args))
    text = explored("clinic").text
    assert "TABLE doctors (many rows)" in text and "consult_fee" in text and "ALL ROWS" in text


def test_odd_columns_are_described_and_broken_parts_are_skipped():
    schema = explored("clinic")
    tables = {table.name: table for table in schema.tables.values()}
    assert tables["visitor_log"].rows == 0
    assert list(tables["doctor_ratio"].columns) == ["name"]   # its other column divides by zero
    assert "dead_feed" not in tables                          # nothing in it can be read
    rooms = tables["Ward-Rooms"]
    assert len(rooms.columns) == 9 and rooms.columns["kind"].values == ["private", "general", "intensive care"]
    assert "infinity" in schema.text and "attendant_bed" in schema.text
    assert ("private", 'Ward-Rooms.kind') in [(value, column.replace('"', "")) for value, column in schema.index]


def test_unusual_table_names_and_an_empty_database():
    assert 'TABLE "Add-On Extras (2027) %" (4 rows)' in explored("tours").text and "₹4,500" in explored("tours").text
    assert "broken" not in explored("courses").tables["academy.v_fee"].columns
    assert explored("blank").tables == {}


def test_losing_the_connection_is_not_mistaken_for_a_broken_table(monkeypatch):
    def lost(db, table):
        raise psycopg.OperationalError("connection lost")

    monkeypatch.setattr(explore, "profile", lost)
    with pytest.raises(psycopg.OperationalError):
        explored("clinic")


def test_results_are_cut_off_inside_the_database(monkeypatch):
    db = connect(f"{SERVER}/clinic")
    result = db.run_model_query("SELECT repeat('x', 100000) AS big, n FROM generate_series(1, 2000) n ORDER BY n DESC")
    assert result.truncated and result.rows[0][1] == 2000 and len(result.rows[0][0]) == config.MAX_CELL_CHARS
    assert sum(len(row[0]) for row in result.rows) <= config.MAX_RESULT_CHARS and "MORE ROWS EXIST" in result.as_text()
    assert len(db.run_model_query("SELECT n FROM generate_series(1, 200) n").rows) == config.MAX_ROWS


def test_queries_with_repeated_names_comments_and_odd_types_work():
    db = connect(f"{SERVER}/clinic")
    query = """SELECT kind, kind, spot, bookable, extras, valid_to, "₹/night" FROM "Ward-Rooms" ORDER BY "₹/night" DESC -- dearest first"""
    result = db.run_model_query(query)
    assert result.columns[:2] == ["kind", "kind"] and result.rows[0][0] == "intensive care" and result.rows[0][5] == "infinity"
    assert db.run_model_query("SELECT current_setting FROM (SELECT 1 AS current_setting) x").rows == [(1,)]


def test_today_is_the_customers_today():
    db = connect(f"{SERVER}/clinic")
    today = datetime.datetime.now(ZoneInfo(config.TIMEZONE)).date().isoformat()
    assert db.run_model_query("SELECT CURRENT_DATE").rows == [(today,)]


@pytest.mark.parametrize("name", ["clinic", "tours", "courses", "salon"])
def test_eval_businesses_have_well_formed_questions(name):
    cases = json.loads((pathlib.Path(__file__).parent.parent / f"evals/businesses/{name}.json").read_text())
    assert [case["no"] for case in cases] == list(range(1, len(cases) + 1))
    assert sum(case["handoff"] for case in cases) >= 5 and all(case["expected_answer"] for case in cases)


@pytest.mark.parametrize("name, sql, expected", [   # the expected answers to the newer questions, worked out by the database
    ("clinic", """SELECT "₹/night", beds_free FROM "Ward-Rooms" WHERE kind = 'private' AND branch = 'BR-IND'""", (4500, 2)),
    ("clinic", """SELECT sum(beds_free) FROM "Ward-Rooms" WHERE kind = 'intensive care'""", (1,)),
    ("tours", """SELECT 3 * replace(replace("Rate, per head", '₹', ''), ',', '')::int FROM "Add-On Extras (2027) %" WHERE "Extra" ILIKE '%scuba%'""", (13500,)),
    ("courses", "SELECT tot - tkn FROM academy.x_fclt WHERE f_typ = 'Reading desk'", (7,)),
    ("courses", "SELECT fee_inr * (100 - disc_pct) / 100 FROM academy.crs WHERE ttl ILIKE '%full stack%'", (46750,)),
])
def test_expected_answers_match_the_data(name, sql, expected):
    assert connect(f"{SERVER}/{name}").run_model_query(sql).rows == [expected]
