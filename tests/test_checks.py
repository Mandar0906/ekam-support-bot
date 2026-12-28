"""Tests that need no database and no model."""
import pytest

from bot.agent import handoff, plain_text
from bot.database import UnsafeQuery, check_select
from bot.explore import Column, Table, names_suggest_link, text_hint, words
from bot.grounding import unsupported

EVIDENCE = "price | opens | delivered\n71459 | 21:00:00 | 2026-10-31\n4.6667 | 080-4110-2201 | 05/01/2027"


@pytest.mark.parametrize("reply", [
    "It costs Rs 71,459.", "It costs Rs 71,459.00", "We close at 9 PM.", "Delivered on 31 Oct 2026.", "Delivered October 31st.",
    "Rated 4.7", "Call 08041102201", "Starts 5 January 2027", "No figures at all.",
])
def test_supported_figures_pass(reply):
    assert unsupported(reply, EVIDENCE) == []


@pytest.mark.parametrize("reply, wrong", [
    ("It costs Rs 71,499.", "71,499"), ("Delivered on 30 Oct 2026.", "30"), ("Delivered on 10 Nov.", "10 Nov"),
    ("About 1.2 lakh.", "1.2 lakh"), ("We close at 8 PM.", "8"),
])
def test_invented_figures_are_caught(reply, wrong):
    assert wrong in unsupported(reply, EVIDENCE)


@pytest.mark.parametrize("sql", [
    "SELECT 1", "WITH a AS (SELECT 1 AS x) SELECT * FROM a", "SELECT 1 UNION SELECT 2", "SELECT 'drop table x';",
    "SELECT sum(qty) FILTER (WHERE ok), CURRENT_DATE - interval '3 days' FROM \"My Table\"",
])
def test_reading_is_allowed(sql):
    check_select(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM a", "SELECT 1; DROP TABLE a", "WITH x AS (DELETE FROM a RETURNING *) SELECT * FROM x", "SELECT * INTO b FROM a",
    "SELECT pg_sleep(20)", "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM pg_catalog.pg_user", "SELECT * FROM pg_shadow",
    "SELECT * FROM dblink('x', 'y')", "COPY a TO '/tmp/a'", "SELECT * FROM a FOR UPDATE", "SELECT set_config('a', 'b', false)", "nonsense",
])
def test_everything_else_is_refused(sql):
    with pytest.raises(UnsafeQuery):
        check_select(sql)


def test_names():
    assert words("CustomerIDs") == ["customer", "id"] and words("order_items") == ["order", "item"]

    def link(source, table, key):
        return names_suggest_link(Column(source, "integer"), Table("public", table), Column(key, "integer"))

    assert link("customer_id", "Customers", "id") and link("crs_id", "crs", "cid") and link("StoreNo", "stores", "StoreNo")
    assert not link("id", "stores", "id") and not link("qty", "stores", "id") and not link("customer_id", "stores", "id")


def test_text_hints():
    assert "formatted" in text_hint(["₹24,500", "Rs 900"]) and "DD/MM" in text_hint(["19/01/2027"])
    assert text_hint(["KER5", "D-101"]) == "" and text_hint(["9876543210"]) == ""


def test_replies_follow_the_contract():
    assert plain_text("**Rs 500** for:\n- one\n- two") == "Rs 500 for:\none\ntwo"
    assert len(plain_text("A sentence. " * 200)) <= 1000
    assert "2 hours" not in handoff("Someone will call in 2 hours.").answer and handoff("x").handoff is True
