"""Tests that need no database and no model."""
import pytest

from bot.agent import Session, Turn, faults, handoff, plain_text, similar_values
from bot import prompts
from bot.database import Result, UnsafeQuery, check_select, typed_in_columns
from bot.explore import Column, Schema, Table, names_suggest_link, text_hint, words
from bot.grounding import Evidence, problems



def check(reply, *tables, said="", background=()):
    return problems(reply, Evidence(list(tables), list(background), said, {"price"}))


SHOP = Result(["price", "opens", "delivered", "rating", "phone", "starts", "id"],
              [(71459, "21:00:00", "2026-10-31", 4.6667, "080-4110-2201", "05/01/2027", 7)])


@pytest.mark.parametrize("reply", [
    "It costs Rs 71,459.", "It costs Rs 71,459.00", "We close at 9 PM.", "Delivered on 31 Oct 2026.", "Delivered October 31st.",
    "Rated 4.7", "Call 08041102201", "Starts 5 January 2027", "No figures at all.",
])
def test_supported_figures_pass(reply):
    assert check(reply, SHOP) == []


@pytest.mark.parametrize("reply, wrong", [
    ("It costs Rs 71,499.", "71,499"), ("Delivered on 30 Oct 2026.", "30 Oct"), ("Delivered on 10 Nov.", "10 Nov"),
    ("About 1.2 lakh.", "1.2 lakh"), ("We close at 8 PM.", "8 PM"), ("We close at 9 AM.", "9 AM"),
    ("Only 7 left.", "7"), ("Only seven left.", "seven left"), ("We have 31 in stock.", "31"),   # an id and part of a date
])
def test_invented_figures_are_caught(reply, wrong):
    assert any(problem.startswith(wrong) for problem in check(reply, SHOP))


SLOTS = Result(["name", "city", "fee", "seats_left", "day"], [
    ("Dr Asha Nair", "Kochi", 900, 14, "2027-01-05"), ("Dr Ravi Menon", "Thrissur", 600, 9, "2027-01-09")])


@pytest.mark.parametrize("reply", [
    "Dr Asha Nair charges Rs 900 and Dr Ravi Menon charges Rs 600.", "There are 14 seats with Asha, and 9 seats with Ravi.",
    "Kochi has 14 left but Thrissur has 9 left.", "5 January has 14 seats, 9 January has 9 seats.", "The fee is Rs 900 in Kochi.",
])
def test_figures_beside_their_own_name_pass(reply):
    assert check(reply, SLOTS) == []


@pytest.mark.parametrize("reply", [
    "Dr Asha Nair charges Rs 600 and Dr Ravi Menon charges Rs 900.", "There are 9 seats with Asha, and 14 seats with Ravi.",
    "Kochi has 9 left but Thrissur has 14 left.", "5 January has 9 seats, 9 January has 14 seats.", "The fee is Rs 14 in Kochi.",
    "Asha has 900 seats.",
])
def test_swapped_figures_are_caught(reply):
    assert check(reply, SLOTS)


def test_the_same_number_in_an_unrelated_table_does_not_excuse_a_swap():
    rules = Result(["rule"], [("Cancel 9 hours before.",)])
    assert check("Asha has 9 seats left.", SLOTS, background=[rules])


def test_wrong_names_are_caught():
    assert "Neha" in check("Dr Neha Nair charges Rs 900.", SLOTS)[0]
    assert check("Our Kochi doctor is Dr Asha Nair. Please come on Monday.", SLOTS) == []
    assert check("Yes, Neha, it is Rs 900.", SLOTS, said="I am Neha") == []


def test_a_figure_typed_into_the_query_is_no_evidence():
    sql = "SELECT 500 AS price, fee * 2 AS double, CURRENT_DATE - 3 AS day, count(*) FROM doctors"
    assert typed_in_columns(sql) == {"price"}
    assert check("It is Rs 500.", Result(["price"], [(500,)], typed_in={"price"}))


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


def test_prompt_has_no_examples_from_the_practice_business():
    text = " ".join(v for v in vars(prompts).values() if isinstance(v, str)).lower()
    assert not [w for w in ("furniture", "sofa", "mattress", "wardrobe", "seater", "rug", "warranty", "in blue", "1,08,299") if w in words(text) or f"{w} " in text]


def test_rough_and_exact_matches_are_told_apart():
    schema = Schema({}, [], [("Dermatology", "specialities.title"), ("Python Foundations", "crs.ttl")])
    turn = Turn("dermatolgy ka doctor hai kya")
    assert similar_values(schema, turn) == ["'dermatolgy' is only similar to: specialities.title = 'Dermatology'"]
    assert turn.guesses == {"dermatolgy": "Dermatology"}
    turn = Turn("python foundation kitne ka hai")
    assert "matches" in similar_values(schema, turn)[0] and turn.guesses == {}


def test_a_guessed_name_must_be_said():
    schema = Schema({}, [], [])
    turn = Turn("dermatolgy fees", queries=["SELECT fee FROM d WHERE title = 'Dermatology'"], guesses={"dermatolgy": "Dermatology"},
                results=[Result(["fee"], [(900,)])])
    assert "took it to mean 'Dermatology'" in faults("It is Rs 900.", schema, Session(), turn)[0]
    assert faults("A Dermatology visit is Rs 900.", schema, Session(), turn) == []


def test_cheapest_must_come_from_sql():
    turn = Turn("sabse sasta test?", queries=["SELECT name, price FROM tests"], results=[Result(["name", "price"], [("Sugar", 100)])])
    assert "ORDER BY" in faults("Sugar at Rs 100.", Schema({}, [], []), Session(), turn)[0]
    turn.queries = ["SELECT name, price FROM tests ORDER BY price LIMIT 1"]
    assert faults("Sugar at Rs 100.", Schema({}, [], []), Session(), turn) == []


def test_counting_and_adding_must_come_from_sql():
    rows = Result(["name", "price"], [("Sugar", 100), ("Iron", 250), ("Zinc", 300)])
    assert check("We have 3 tests.", rows) and check("Together that is Rs 350.", rows)
    assert check("Together that is Rs 350.", rows, Result(["total"], [(350,)])) == []


def test_the_rule_about_cheapest_never_costs_a_good_answer():
    schema = Schema({}, [], [])
    assert faults("You can cancel a day before.", schema, Session(), Turn("sabse pehle yeh batao cancellation policy kya hai")) == []
    turn = Turn("you guys are the cheapest, thanks!")
    assert "ORDER BY" in faults("You're welcome!", schema, Session(), turn)[0]
    assert faults("You're welcome!", schema, Session(), turn) == []   # said once, then dropped


@pytest.mark.parametrize("reply, supported", [
    ("Subah 10 baje khulta hai.", True), ("10 se 7 baje tak khula hai.", True), ("Saade 5 baje last slot hai.", True),
    ("Subah 9 baje khulta hai.", False), ("Saade 7 baje band hota hai.", False), ("10 se 8 baje tak.", False),
])
def test_hinglish_times_are_read(reply, supported):
    hours = Result(["opens", "closes", "last_slot"], [("10:00:00", "19:00:00", "17:30:00")])
    assert (check(reply, hours) == []) is supported


@pytest.mark.parametrize("column, counts", [
    ("paid", True), ("fee_paid", True), ("feePaid", True), ("id", False), ("order_id", False), ("orderID", False), ("cid", False)])
def test_paid_is_not_an_id(column, counts):
    assert (check("You paid Rs 900.", Result([column], [(900,)])) == []) is counts


def test_close_forms_of_a_name_are_the_same_name():
    schema = Schema({}, [], [])
    found = Result(["title", "price"], [("Mattress", 900)])
    turn = Turn("matress price", queries=["SELECT * FROM p WHERE title = 'Mattress'"], results=[found], guesses={"matress": "Mattress"})
    assert faults("Our mattresses cost Rs 900.", schema, Session(), turn) == []
    assert faults("It costs Rs 900.", schema, Session(), turn)
    skin = Result(["title"], [("Dermatology",), ("Sunita",)])
    assert check("Our Dermatologists are in, Sir. Ma'am, the MRP is on the bill. Milte hain Somvar ko.", skin) == []
    assert "Sunil" in check("Please ask for Sunil today.", skin)[0]


def test_ordinary_words_are_not_guesses():
    schema = Schema({}, [], [("Tier Bookshelf", "p.name"), ("Andheri West", "b.area"), ("Noor", "f.name"), ("Kapoor", "c.name")])
    turn = Turn("delivery time for noor under 5 days, noor sofa")
    similar_values(schema, turn)
    assert turn.guesses == {}


def test_plus_separates_two_items():
    tests = Result(["name", "price"], [("Lipid Profile", 800), ("Vitamin D", 1400)])
    assert check("Lipid Profile Rs 800 plus Vitamin D Rs 1,400.", tests) == []
    assert check("Lipid Profile Rs 1,400 plus Vitamin D Rs 800.", tests)


def test_swaps_are_caught_in_replies_in_an_indian_script():
    assert check("Dr Asha Nair यांची फी Rs 900 आहे आणि Dr Ravi Menon यांची Rs 600 आहे.", SLOTS) == []
    assert check("Dr Asha Nair यांची फी Rs 600 आहे आणि Dr Ravi Menon यांची Rs 900 आहे.", SLOTS)
    assert check("Dr Asha Nair की फीस Rs 600 है और Dr Ravi Menon की Rs 900 है.", SLOTS)
    assert check("Dr Asha Nair chi fee Rs 600 ani Dr Ravi Menon chi Rs 900.", SLOTS)
    assert check("Dr Neha Rao यांची फी Rs 900 आहे.", SLOTS)


def test_the_bot_may_say_what_it_is_and_which_languages_it_speaks():
    assert check("I am an AI assistant. I can chat in English, Hindi, Hinglish and Marathi.", SLOTS) == []
