"""Works out what is in a database nobody has described to us.

`explore(db)` reads the catalogue, profiles every column, and finds relationships, including ones
that were never declared as foreign keys. The result is a text description for the model plus an
index of real values used to match misspelt words.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import psycopg
import psycopg_pool
from psycopg import sql
from rapidfuzz import fuzz, process, utils

from . import config
from .database import Database, format_value

NUMERIC = ("smallint", "integer", "bigint", "numeric", "real", "double precision", "money")
TEMPORAL = ("date", "timestamp", "time")
TEXTUAL = ("text", "character", "USER-DEFINED", "citext")
ID_WORDS = {"id", "code", "no", "num", "number", "key", "ref", "sku", "uuid"}

SMALL_TABLE_ROWS = 15       # tables this small are shown to the model in full
LISTED_VALUES = 30          # a column with at most this many different values has them all listed
INDEXED_VALUES = 3000       # values per text column kept for typo matching


@dataclass
class Column:
    name: str
    type: str
    comment: str = ""
    distinct: int = 0
    nulls: int = 0
    low: str = ""
    high: str = ""
    values: list[str] = field(default_factory=list)   # every value, or a few examples
    lists_all_values: bool = False
    is_key: bool = False      # unique and never empty
    hint: str = ""            # e.g. "numbers stored as text"

    @property
    def is_text(self) -> bool:
        return self.type.startswith(TEXTUAL)


@dataclass
class Table:
    schema: str
    name: str
    comment: str = ""
    rows: int | None = None   # None when the table was too slow to count
    columns: dict[str, Column] = field(default_factory=dict)
    sample: str = ""

    @property
    def ref(self) -> sql.Composable:
        return sql.Identifier(self.schema, self.name)

    @property
    def label(self) -> str:
        name = quote(self.name)
        return name if self.schema == "public" else f"{quote(self.schema)}.{name}"


@dataclass(frozen=True)
class Link:
    table: str
    column: str
    to_table: str
    to_column: str
    declared: bool


@dataclass
class Schema:
    tables: dict[str, Table]
    links: list[Link]
    index: list[tuple[str, str]]   # (value, "table.column")
    text: str = ""
    full_rows: str = ""            # contents of the tables that are small enough to show whole
    explored_at: float = 0

    def __post_init__(self):
        self._plain = [utils.default_process(value) for value, _ in self.index]   # lower case, no punctuation

    def find_similar(self, phrase: str, limit: int = 8) -> list[str]:
        """Real database values that look like the phrase, best first. Forgives typos."""
        phrase, scores = utils.default_process(phrase), {}
        for scorer, weight in SCORERS:   # rapidfuzz compares the whole list in compiled code, which keeps this fast
            for value, score, i in process.extract(phrase, self._plain, scorer=scorer, score_cutoff=72 / weight, limit=None):
                part_of_a_name = min(len(phrase), len(value)) >= 4 and (scorer is not fuzz.partial_ratio or len(phrase) <= len(value))
                if scorer is fuzz.ratio or part_of_a_name:
                    scores[i] = max(scores.get(i, 0), score * weight)
        hits = sorted(scores, key=lambda i: (-scores[i], i))[:limit * 3]
        found = dict.fromkeys(f"{self.index[i][1]} = '{self.index[i][0]}'" for i in hits)
        return list(found)[:limit]


# The whole phrase, or for slightly less: the same words in another order, or a part of a longer value.
SCORERS = [(fuzz.ratio, 1.0), (fuzz.token_set_ratio, 0.95), (fuzz.partial_ratio, 0.9)]


def quote(name: str) -> str:
    """Quote an identifier only when PostgreSQL needs it."""
    return name if re.fullmatch(r"[a-z_][a-z0-9_]*", name) else '"' + name.replace('"', '""') + '"'


# --- Step 1: read the catalogue ---------------------------------------------

CATALOGUE = """
SELECT n.nspname, c.relname, obj_description(c.oid), a.attname,
       format_type(a.atttypid, a.atttypmod), col_description(c.oid, a.attnum)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'
  AND has_table_privilege(c.oid, 'SELECT')
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
ORDER BY n.nspname, c.relname, a.attnum
"""

FOREIGN_KEYS = """
SELECT sn.nspname, s.relname, sa.attname, tn.nspname, t.relname, ta.attname
FROM pg_constraint k
JOIN pg_class s ON s.oid = k.conrelid JOIN pg_namespace sn ON sn.oid = s.relnamespace
JOIN pg_class t ON t.oid = k.confrelid JOIN pg_namespace tn ON tn.oid = t.relnamespace
CROSS JOIN LATERAL unnest(k.conkey, k.confkey) AS pair(source, target)
JOIN pg_attribute sa ON sa.attrelid = s.oid AND sa.attnum = pair.source
JOIN pg_attribute ta ON ta.attrelid = t.oid AND ta.attnum = pair.target
WHERE k.contype = 'f'
"""


def read_tables(db: Database) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for schema, name, comment, column, type_, column_comment in db.fetch(CATALOGUE).rows:
        table = tables.setdefault(f"{schema}.{name}", Table(schema, name, comment or ""))
        table.columns[column] = Column(column, type_, column_comment or "")
    return tables


# --- Step 2: look at the data in each column --------------------------------

def profile(db: Database, table: Table) -> None:
    table.rows = db.fetch(sql.SQL("SELECT count(*) FROM {}").format(table.ref)).rows[0][0]
    if not table.rows:
        return
    columns = list(table.columns.values())
    parts = []
    for column in columns:
        name = sql.Identifier(column.name)
        comparable = column.type.startswith(NUMERIC + TEMPORAL)
        parts.append(sql.SQL("count(DISTINCT {0}::text), count(*) FILTER (WHERE {0} IS NULL), {1}, {2}").format(
            name, *(sql.SQL(f + "({})::text").format(name) if comparable else sql.SQL("NULL") for f in ("min", "max"))))
    source = sql.SQL("(SELECT * FROM {} LIMIT {}) AS t").format(table.ref, sql.Literal(config.PROFILE_ROWS))
    row = db.fetch(sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(parts), source)).rows[0]
    seen = min(table.rows, config.PROFILE_ROWS)
    for i, column in enumerate(columns):
        column.distinct, column.nulls, column.low, column.high = row[i * 4:i * 4 + 4]
        column.is_key = column.distinct == seen and column.nulls == 0
        column.lists_all_values = column.distinct <= LISTED_VALUES
        if column.is_text or column.type == "boolean" or column.type.endswith("[]"):
            read_values(db, table, column)

    limit = SMALL_TABLE_ROWS if table.rows <= SMALL_TABLE_ROWS else 2
    table.sample = "\n".join(
        " | ".join(format_value(v)[:300] for v in r)
        for r in db.fetch(sql.SQL("SELECT * FROM {} LIMIT {}").format(table.ref, sql.Literal(limit))).rows)


def read_values(db: Database, table: Table, column: Column) -> None:
    query = sql.SQL("SELECT {0}::text FROM {1} WHERE {0} IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT {2}")
    rows = db.fetch(query.format(sql.Identifier(column.name), table.ref, sql.Literal(INDEXED_VALUES))).rows
    column.values = [r[0] for r in rows]
    if column.is_text:
        column.hint = text_hint([v.strip() for v in column.values if v.strip()])


def text_hint(values: list[str]) -> str:
    """Spreadsheet imports often leave everything as text; tell the model when it has to convert."""
    def all_match(pattern):
        return bool(values) and all(re.fullmatch(pattern, v) for v in values)

    if all_match(r"[1-9]\d{8,}|0\d+"):
        return ""   # phone numbers and codes, not quantities
    if all_match(r"-?\d+(\.\d+)?"):
        return "numbers stored as text, cast before comparing or sorting"
    if all_match(r"(₹|\$|€|£|Rs\.?|INR)?\s?\d{1,3}(,?\d{2,3})*(\.\d+)?(\s?/-)?"):
        return "formatted numbers stored as text, strip symbols and commas, then cast"
    if all_match(r"\d{4}-\d\d-\d\d.*"):
        return "dates stored as text (YYYY-MM-DD), cast before comparing"
    if all_match(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}"):
        month_first = any(int(re.split(r"[/.-]", v)[1]) > 12 for v in values)
        order = "MM/DD/YYYY" if month_first else "DD/MM/YYYY"
        return f"dates stored as text ({order}), use to_date() before comparing or sorting"
    return ""


# --- Step 3: find relationships ---------------------------------------------

def words(name: str) -> list[str]:
    """'CustomerIDs' and 'customer_id' both become ['customer', 'id']."""
    spaced = re.sub(r"([a-z0-9])([A-Z])|([A-Z]+)([A-Z][a-z])", r"\1\3 \2\4", name)
    parts = re.split(r"[^a-z0-9]+", spaced.lower())
    return [singular(p) for p in parts if p]


def is_id(word: str) -> bool:
    """True for 'id' and 'code', and for abbreviations such as 'cid' or 'bid'."""
    return word in ID_WORDS or bool(re.fullmatch(r"[a-z]{1,3}id", word))


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 2 else word


def names_suggest_link(column: Column, target_table: Table, target: Column) -> bool:
    source, key = words(column.name), words(target.name)
    if source == key:
        return len(key) > 1 or not is_id(key[0]) and key[0] != "name"
    subject = [w for w in source if not is_id(w)]
    if not subject or not (any(map(is_id, key)) or key == ["name"]):
        return False
    return words(target_table.name)[-1] in subject or subject[-1] in words(target_table.name)


def type_family(column: Column) -> str:
    if column.is_text:
        return "text"
    return "integer" if column.type in ("smallint", "integer", "bigint") else column.type


def find_links(db: Database, tables: dict[str, Table]) -> list[Link]:
    links = [Link(f"{r[0]}.{r[1]}", r[2], f"{r[3]}.{r[4]}", r[5], True) for r in db.fetch(FOREIGN_KEYS).rows]
    linked = {(link.table, link.column) for link in links}
    undeclared = [(name, column) for name, table in tables.items() for column in table.columns.values()
                  if (name, column.name) not in linked and column.distinct
                  and type_family(column) in ("text", "integer", "uuid")]
    guesses = in_parallel(lambda item: try_to(guess_links, db, tables, *item), undeclared)
    return links + [link for guess in guesses for link in guess or []]


def guess_links(db: Database, tables: dict[str, Table], name: str, column: Column) -> list[Link]:
    """A guess needs matching names (or distinctive codes) AND the values must really exist in the target."""
    found = []
    for target_name, target_table in tables.items():
        for target in target_table.columns.values():
            if (target_name, target.name) == (name, column.name) or not target.is_key:
                continue
            if type_family(column) != type_family(target) or column.distinct > target.distinct:
                continue
            named_alike = names_suggest_link(column, target_table, target)
            # Codes such as 'DOC-07' identify their table by themselves, whatever the column is called.
            looks_like_code = (column.distinct >= 3 and bool(column.values) and any(map(is_id, words(target.name)))
                               and all(re.search(r"[A-Za-z].*\d", v) for v in column.values[:50]))
            if target_name == name and not named_alike:
                continue
            if (named_alike or looks_like_code) and values_exist(db, tables[name], column, target_table, target):
                found.append((not named_alike, Link(name, column.name, target_name, target.name, False)))
    found.sort(key=lambda item: item[0])
    if column.is_key and found and not any(not weak for weak, _ in found):
        return []
    return [link for weak, link in found if weak == found[0][0]][:2]


def values_exist(db, table, column, target_table, target) -> bool:
    query = sql.SQL("""
        SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {target_table} t WHERE t.{target} = s.v))
        FROM (SELECT DISTINCT {column} AS v FROM {table} WHERE {column} IS NOT NULL LIMIT 200) s""")
    total, matching = db.fetch(query.format(
        table=table.ref, column=sql.Identifier(column.name),
        target_table=target_table.ref, target=sql.Identifier(target.name))).rows[0]
    return total > 0 and matching >= 0.9 * total


# --- Step 4: write it all down for the model --------------------------------

def describe(tables: dict[str, Table], links: list[Link]) -> str:
    blocks = []
    for name, table in tables.items():
        lines = [f"TABLE {table.label} ({'many' if table.rows is None else table.rows} rows)" + (f" -- {table.comment}" if table.comment else "")]
        for column in table.columns.values():
            facts = [column.type]
            if column.is_key and table.rows != 1:
                facts.append("unique")
            if column.nulls:
                facts.append(f"{column.nulls} empty")
            if column.low and not column.is_key:
                facts.append(f"from {column.low} to {column.high}")
            if column.hint:
                facts.append(column.hint)
            if column.comment:
                facts.append(column.comment)
            if column.values and (table.rows is None or table.rows > SMALL_TABLE_ROWS):
                shown = column.values if column.lists_all_values else column.values[:4]
                quoted = ", ".join(repr(v[:60]) for v in shown)
                facts.append(("all values: " if column.lists_all_values else "examples: ") + quoted)
            for link in links:
                if (link.table, link.column) == (name, column.name):
                    facts.append(f"-> {tables[link.to_table].label}.{quote(link.to_column)}")
            lines.append(f"  {quote(column.name)}: " + "; ".join(facts))
        if table.sample:
            heading = "ALL ROWS" if (table.rows or 0) <= SMALL_TABLE_ROWS else "example rows only"
            lines.append(f"  {heading} ({' | '.join(table.columns)}):")
            lines += ["    " + row for row in table.sample.split("\n")]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def in_parallel(work, items) -> list:
    """Results in the original order. A distant database costs a network round trip per query, so do not queue them."""
    with ThreadPoolExecutor(config.DB_CONNECTIONS) as pool:
        return list(pool.map(work, items))


def try_to(work, *args):
    """One huge or locked table must not make the whole database unusable. Its columns are still described."""
    try:
        return work(*args)
    except psycopg.errors.QueryCanceled:   # hit the statement timeout
        return None


def explore(db: Database) -> Schema:
    tables = read_tables(db)
    in_parallel(lambda table: try_to(profile, db, table), tables.values())
    links = [link for link in find_links(db, tables) if link.table in tables and link.to_table in tables]
    index = [(value, f"{table.label}.{quote(column.name)}")
             for table in tables.values() for column in table.columns.values()
             if column.is_text and not column.hint
             for value in column.values if 1 < len(value) <= 80]
    full_rows = "\n".join(t.sample for t in tables.values() if (t.rows or 0) <= SMALL_TABLE_ROWS)
    return Schema(tables, links, index, describe(tables, links), full_rows, time.time())


_schemas: dict[Database, Schema] = {}
_locks: dict[Database, threading.Lock] = {}
_guard = threading.Lock()


def get_schema(db: Database) -> Schema:
    """Explore a database once, then reuse the result. A stale one is refreshed without making a customer wait."""
    with _guard:
        lock = _locks.setdefault(db, threading.Lock())
    with lock:
        schema = _schemas.get(db)
        if not schema:
            schema = _schemas[db] = explore(db)
        elif time.time() - schema.explored_at > config.SCHEMA_TTL:
            schema.explored_at = time.time()   # so that only one refresh starts
            threading.Thread(target=_refresh, args=(db,), daemon=True).start()
        return schema


def _refresh(db: Database) -> None:
    try:
        _schemas[db] = explore(db)
    except (psycopg.Error, psycopg_pool.PoolTimeout):
        pass   # keep the previous description and try again after the next SCHEMA_TTL
