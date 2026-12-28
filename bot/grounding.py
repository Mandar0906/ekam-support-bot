"""The made-up-fact check. Plain code, not a model, so it cannot be talked round.

Three questions are asked about every reply:
1. Is each number, date and time in it somewhere in the evidence?
2. Does it sit next to the right name? "Asha 14, Ravi 9" is wrong if the rows say Asha 9 and Ravi 14.
3. Is each proper name in it real?

Evidence is the rows that came back from the database, the small tables shown in full, and the customer's own words.
"""
import os
import re
from dataclasses import dataclass

from .database import Result

# --- Reading figures out of text --------------------------------------------

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
ISO_DATE = re.compile(r"\b(\d{4})-(\d\d)-(\d\d)")
SLASH_DATE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
A_DATE = re.compile(r"\d{4}-\d\d-\d\d|\d{1,2}[/.-]\d{1,2}[/.-]\d{4}$")
DAY_MONTH = re.compile(rf"\b{DAY}\s*(?:of\s+)?[- ]?{MONTH}\b|\b{MONTH}\.?\s+{DAY}\b", re.I)
TIME = re.compile(r"\b(\d{1,2})(?::(\d\d))?(?::\d\d(?:\.\d+)?)?\s*([ap])\.?m\b|\b(\d{1,2}):(\d\d)(?::\d\d(?:\.\d+)?)?", re.I)
# "subah 10 baje", "saade 10 baje" (10:30), and both ends of "10 se 1 baje"
BAJE = re.compile(r"(?:\b(saade|sadhe|sava|sawa|paune)\s+)?\b(\d{1,2})(?::(\d\d))?(?=\s*(?:(?:se|to|-|–)\s*\d{1,2}(?::\d\d)?\s*)?(?:baje|बजे))", re.I)
QUARTERS = {"saade": 30, "sadhe": 30, "sava": 15, "sawa": 15, "paune": -15}
SCALED = re.compile(r"(\d+(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?|crores?|cr|million|mn)\b", re.I)
SCALES = {"k": 1e3, "t": 1e3, "l": 1e5, "c": 1e7, "m": 1e6}
NUMBER = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")
CODE = re.compile(r"\b(?!rs|inr)[a-z]+-?\d[\w-]*", re.I)
SPELT = {word: n for n, word in enumerate("two three four five six seven eight nine ten eleven twelve".split(), start=2)}
SPELT_QUANTITY = re.compile(rf"\b({'|'.join(SPELT)})\s+(?:left|remaining|in stock|units?|pieces?|seats?|slots?|copies|rooms?)\b", re.I)


@dataclass(frozen=True)
class Figure:
    text: str
    start: int
    meanings: frozenset   # it is supported if the evidence has any of these, e.g. ("day", (1, 5)) or ("number", 900.0)


def figures_in(text: str, stored: bool = False) -> list[Figure]:
    """Every date, time and number. `stored` means a database cell, where 09:00 is certainly morning."""
    found = []

    def take(pattern, meanings_of):
        nonlocal text
        for match in pattern.finditer(text):
            found.append(Figure(match.group().strip(), match.start(), frozenset(meanings_of(match))))
        text = pattern.sub(lambda m: " " * len(m.group()), text)   # so that 5 January is not also a plain 5

    def slash_date(match):   # could be either order, so accept both
        a, b, year = map(int, match.groups())
        return [("day", (a, b)), ("day", (b, a))] + ([("number", float(year))] if stored else [])

    def day_month(match):
        day, month = match[1] or match[4], match[2] or match[3]
        return [("day", (MONTHS.index(month[:3].lower()) + 1, int(day)))]

    def time_of_day(match):
        if match[3]:
            minutes = (int(match[1]) % 12 + (12 if match[3].lower() == "p" else 0)) * 60 + int(match[2] or 0)
        else:
            minutes = int(match[4]) * 60 + int(match[5])
        exact, either_half = ("time", minutes), ("clock", minutes % 720)
        if stored:
            return [exact, either_half]
        return [exact] if match[3] or minutes >= 780 else [either_half]

    def baje(match):   # morning or evening is not checked
        return [("clock", (int(match[2]) * 60 + int(match[3] or 0) + QUARTERS.get((match[1] or "").lower(), 0)) % 720)]

    def number(match):
        value = float(match.group().replace(",", ""))
        return [("number", value)] + ([("number", round(value, places)) for places in (0, 1, 2)] if stored else [])

    take(ISO_DATE, lambda m: [("day", (int(m[2]), int(m[3])))] + ([("number", float(m[1]))] if stored else []))
    take(SLASH_DATE, slash_date)
    take(DAY_MONTH, day_month)
    take(BAJE, baje)
    take(TIME, time_of_day)
    take(CODE, lambda m: [("code", m.group().lower())])   # G-11 is not eleven of anything
    take(SPELT_QUANTITY, lambda m: [("number", float(SPELT[m[1].lower()]))])
    take(SCALED, lambda m: [("number", round(float(m[1]) * SCALES[m[2][0].lower()], 2))])
    take(NUMBER, number)
    return found


def meanings_in(text: str) -> set:
    return {meaning for figure in figures_in(text, stored=True) for meaning in figure.meanings}


def same_word(a: str, b: str) -> bool:
    """mattress and mattresses, or dermatology and dermatologists. Not Sunita and Sunil."""
    shorter, longer = sorted((a, b), key=len)
    shared = len(os.path.commonprefix([a, b]))
    return longer in (shorter, shorter + "s", shorter + "es") or shared >= max(6, len(shorter) - 2)


# --- The evidence -----------------------------------------------------------

# "Rs 14" must not be supported by a stock count, nor "14 left" by a price.
MONEY_BEFORE = re.compile(r"(?:\brs\.?|\binr|₹|\$|€|£)\s*$", re.I)
QUANTITY_AFTER = re.compile(r"\s*(?:left|remaining|available|in stock|units?|pieces?|seats?|slots?|copies|items?)\b", re.I)
MONEY_COLUMN = re.compile(r"price|fee|amount|cost|mrp|paid|charge|rent|salary|paise|inr", re.I)
QUANTITY_COLUMN = re.compile(r"qty|quantity|stock|available|seat|left|units|(?<!dis)count|capacity|vacan", re.I)


def wrong_kind_of_column(figure: Figure, reply: str) -> re.Pattern | None:
    """The columns that a figure cannot have come from, judged by the words around it."""
    if MONEY_BEFORE.search(reply[:figure.start]):
        return QUANTITY_COLUMN
    if QUANTITY_AFTER.match(reply[figure.start + len(figure.text):]):
        return MONEY_COLUMN
    return None


def words_in(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", text.lower()))


class Evidence:
    """The rows a reply may rely on, plus loose text: what the customer wrote, and words the schema itself uses."""

    def __init__(self, found_now: list[Result], background: list[Result], customer_text: str, schema_words: set[str]):
        """`found_now` came from this message's queries. `background` is the small tables and earlier results."""
        tables = self.tables = [*found_now, *background]
        self.found_now = len(found_now)
        self.said = meanings_in(customer_text)
        self.words = words_in(customer_text) | schema_words
        self.rows = []   # (table number, row, {column name: what its cell says})
        self.digits = []
        for number, table in enumerate(tables):
            self.words |= words_in(" ".join(table.columns).replace("_", " "))
            for row in table.rows:
                cells = [(i, cell) for i, cell in enumerate(row) if cell is not None and not self._is_no_fact(table, i, cell)]
                self.rows.append((number, row, [(table.columns[i], meanings_in(str(cell))) for i, cell in cells]))
                self.words |= words_in(" ".join(cell for cell in row if isinstance(cell, str)))
                self.digits += [re.sub(r"\D", "", str(cell)) for _, cell in cells]

    @staticmethod
    def _is_no_fact(table: Result, i: int, cell) -> bool:
        """A figure typed into the SQL proves nothing, and a row id of 7 must not support "7 left"."""
        last_word = re.split(r"[_ ]|(?<=[a-z])(?=[A-Z])", table.columns[i])[-1].lower()
        is_id = last_word.endswith("id") and len(last_word) <= 5 and last_word not in {"paid", "valid", "void"}
        return table.columns[i] in table.typed_in or (is_id and str(cell).isdigit() and int(cell) < 1000)


# --- The check --------------------------------------------------------------

# A new clause starts here. "Rs. 500" and "Dr. Rao" do not end a sentence.
BREAK = re.compile(r"(?<!\brs)(?<!\bdr)(?<!\bmr)(?<!\bno)[,;.!?:](?=\s|$)|\n|\s(?:while|whereas|but|lekin|jabki)\s|"
                   r"\s(?P<joins>and|aur|or|ya|plus|ani|और|आणि)\s", re.I)
INDIAN_SCRIPT = re.compile(r"[\u0600-\u06ff\u0900-\u0dff]")   # names written in these cannot be compared with stored ones
CAPITALISED = re.compile(r"[A-Z][^\W\d_]*(?:'s)?")
NOT_NAMES = set("""i am pm rs inr dr mr mrs ms ok ist faq sorry yes no monday tuesday wednesday thursday friday saturday sunday
mon tue tues wed thu thurs fri sat sun january february march april june july august september october november december indian india
somvaar somvar mangalvaar mangalvar budhvaar budhvar guruvaar guruvar shukravaar shukravar shanivaar shanivar ravivaar ravivar
sir madam ma mrp gst emi upi otp cod id ai english hindi hinglish marathi""".split()) | set(MONTHS)
OPENERS = set("""a an the our we you your it its this that these those there here for in on at to from with all both each every if when
while since as because but and or so also currently unfortunately please thank thanks hello hi haan ji nahi hamare hamari aapka aapki
aapke is are was has have which most only no yes sorry however they he she their his her by after before until under between one
two three four five other another next still only total""".split())


def problems(reply: str, evidence: Evidence) -> list[str]:
    """What is wrong with the reply, in words the model can act on. Empty when everything is supported."""
    found = []
    clauses = _clauses(reply)
    for figure in figures_in(reply):
        if figure.meanings & evidence.said:
            continue
        wrong_kind = wrong_kind_of_column(figure, reply)
        rows = [(number, row) for number, row, cells in evidence.rows
                if any(figure.meanings & says and not (wrong_kind and wrong_kind.search(column)) for column, says in cells)]
        if not rows:
            digits = re.sub(r"\D", "", figure.text)   # a phone number may be spaced differently
            if len(digits) < 5 or not any(digits in cell for cell in evidence.digits):
                found.append(f"{figure.text} is not in any result" + (" as a price" if wrong_kind is QUANTITY_COLUMN else " as a quantity" if wrong_kind else ""))
            continue
        # A figure that this message's queries returned must fit there. Another table with the same number is a coincidence.
        rows = [(number, row) for number, row in rows if number < evidence.found_now] or rows
        named = _names_near(figure.start, clauses, evidence)
        if all(_contradicts(row, named.get(number, {})) for number, row in rows):
            nearby = ", ".join(sorted({value for columns in named.values() for values in columns.values() for value in values}))
            found.append(f"{figure.text} is not in the row for {nearby}")
    found += [f"the name {name} is not in any result" for name in _unknown_names(reply, evidence.words)]
    return list(dict.fromkeys(found))


def _clauses(reply: str) -> list[tuple[int, str]]:
    edges = [0]
    for match in BREAK.finditer(reply):
        if not match["joins"] or re.search(r"\d", reply[edges[-1]:match.start()]):   # "blue and red cost 500" is one clause
            edges.append(match.end())
    edges.append(len(reply))
    return [(start, reply[start:end]) for start, end in zip(edges, edges[1:])]


def _names_near(position: int, clauses: list[tuple[int, str]], evidence: Evidence) -> dict:
    """Stored values named in the figure's own clause or, failing that, in the closest earlier clause that names any."""
    for _, clause in reversed([c for c in clauses if c[0] <= position]):
        named = {number: columns for number, table in enumerate(evidence.tables) if (columns := _values_named(clause, table))}
        if named:
            return named
    return {}


def _values_named(clause: str, table: Result) -> dict[int, set[str]]:
    """{column number: stored values the clause mentions}. "Asha" is enough for 'Dr Asha Nair' if no other value has it."""
    said, named = f" {' '.join(re.findall(r'[^\W_]+', clause.lower()))} ", {}
    capitalised = {word.lower() for word in re.findall(r"\b[A-Z][^\W\d_]{3,}", clause)}
    days = {meaning for figure in figures_in(clause) for meaning in figure.meanings if meaning[0] == "day"}
    for i in range(len(table.columns)):
        dated = {row[i] for row in table.rows if isinstance(row[i], str) and A_DATE.match(row[i]) and days & meanings_in(row[i])}
        if dated:
            named[i] = dated   # a date can name a row too: "5 January has 6 seats"
            continue
        values = {row[i] for row in table.rows if isinstance(row[i], str) and len(row[i]) <= 60 and re.search(r"[^\W\d_]{2}", row[i])}
        plain = {value: " ".join(re.findall(r"[^\W_]+", value.lower())) for value in values}
        whole = {value for value in values if f" {plain[value]} " in said}
        whole = {v for v in whole if not any(v != other and f" {plain[v]} " in f" {plain[other]} " for other in whole)}
        if not whole:
            for word in capitalised:
                owners = [value for value in values if word in plain[value].split()]
                if len(owners) == 1 and len(values) > 1:
                    whole.add(owners[0])
        if whole:
            named[i] = whole
    return named


def _contradicts(row: tuple, named: dict[int, set[str]]) -> bool:
    """True when the reply names one value of a column, and this row is about another."""
    return any(row[i] not in values and not (isinstance(row[i], str) and values & set(BREAK.split(row[i])))   # "Tea and snacks"
               for i, values in named.items())


def _unknown_names(reply: str, known: set[str]) -> list[str]:
    unknown = []
    for match in CAPITALISED.finditer(reply):
        if match.start() and re.match(r"[\w']", reply[match.start() - 1]):
            continue   # the middle of a word
        word = match.group().removesuffix("'s").lower()
        starts_sentence = not reply[:match.start()].strip() or re.search(r"[.!?:\n]\s*$", reply[:match.start()])
        if starts_sentence and (word in OPENERS or not re.match(r"\s(?!Rs\b|INR\b)[A-Z]", reply[match.end():])):
            continue   # an ordinary first word
        if len(word) > 1 and word not in NOT_NAMES and not any(same_word(word, other) for other in known):
            unknown.append(match.group())
    return unknown
