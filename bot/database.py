"""Safe, read-only access to a customer's PostgreSQL database.

Three independent layers stop a bad query: the SQL is parsed and must be a single SELECT,
the session is read-only, and every statement has a timeout.
"""
import decimal
import threading
from dataclasses import dataclass, field

import sqlglot
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool
from sqlglot import exp

from . import config

# Anything else in a connection string (service files, client certificates...) is dropped,
# because the string comes from the caller and could point at files on our server.
ALLOWED_PARAMS = {"host", "port", "user", "password", "dbname", "sslmode", "channel_binding"}
BLOCKED_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink", "set_config", "current_setting", "query_to_xml",
                             "table_to_xml", "schema_to_xml", "database_to_xml", "cursor_to_xml", "xpath_table")
NUMBER_TYPES = {20, 21, 23, 700, 701, 1700}   # PostgreSQL's ids for whole, floating point and decimal numbers
BLOCKED_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")


class UnsafeQuery(ValueError):
    pass


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    truncated: bool = False
    typed_in: set[str] = field(default_factory=set)   # columns whose value the query wrote itself, as in SELECT 500 AS price

    def as_text(self) -> str:
        if not self.rows:
            return "(no rows)"
        lines = [" | ".join(self.columns)]
        lines += [" | ".join(format_value(v) for v in row) for row in self.rows]
        if self.truncated:
            lines.append("(MORE ROWS EXIST. Do not count, total or compare these: use COUNT, SUM or ORDER BY in SQL)")
        return "\n".join(lines)


def format_value(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, decimal.Decimal):
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    return str(value).replace("\n", " ")


def check_select(sql: str) -> str:
    """Return the SQL if it is one harmless SELECT, otherwise raise UnsafeQuery."""
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="postgres") if s]
    except sqlglot.errors.SqlglotError as error:
        raise UnsafeQuery(f"Could not parse SQL: {str(error)[:200]}")
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise UnsafeQuery("Only a single SELECT statement is allowed.")
    tree = statements[0]
    if tree.find(exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Into, exp.Lock, exp.Command):
        raise UnsafeQuery("Only reading data is allowed.")
    for function in tree.find_all(exp.Func):
        name = (function.name if isinstance(function, exp.Anonymous) else function.sql_name()).lower()
        if name.startswith(BLOCKED_FUNCTION_PREFIXES):
            raise UnsafeQuery(f"Function {name} is not allowed.")
    for table in tree.find_all(exp.Table):
        if table.db.lower() in BLOCKED_SCHEMAS or table.name.lower().startswith("pg_"):
            raise UnsafeQuery("System tables are not allowed.")
    return sql.strip().rstrip(";")


def typed_in_columns(sql: str) -> set[str]:
    """Names of columns made only of values written in the query. They must not count as evidence."""
    names = set()
    for select in sqlglot.parse_one(sql, dialect="postgres").find_all(exp.Select):
        for item in select.expressions:
            if item.find(exp.Literal) and not item.find(exp.Column, exp.Star, exp.CurrentDate, exp.CurrentTimestamp, exp.Subquery):
                names.add(item.alias or "?column?")
    return names


class Database:
    """One customer database. Use `connect(url)` to get a shared instance."""

    def __init__(self, url: str):
        given = conninfo_to_dict(normalise_url(url))
        params = {k: v for k, v in given.items() if k in ALLOWED_PARAMS and v}
        if not params.get("host") or params["host"].startswith("/"):
            raise ValueError("The connection string needs a host name.")
        # Neon and similar hosts route by an "endpoint=..." option; keep that one, drop the rest.
        params.update({"options": o for o in (given.get("options") or "").split() if o.startswith("endpoint=")})
        self.pool = ConnectionPool(make_conninfo(**params, connect_timeout=10), min_size=0, max_size=config.DB_CONNECTIONS,
                                   max_idle=60, timeout=15, configure=self._configure, open=True,
                                   kwargs={"prepare_threshold": None})   # pooled hosts can mix up prepared statements

    @staticmethod
    def _configure(connection):
        connection.read_only = True
        connection.execute(f"SET SESSION statement_timeout = {config.STATEMENT_TIMEOUT_MS}")
        connection.execute("SET SESSION datestyle = 'ISO'")
        connection.execute(f"SET SESSION timezone = '{config.TIMEZONE}'")   # so CURRENT_DATE is the customer's today
        connection.commit()

    def fetch(self, sql) -> Result:
        """Run SQL written by this program, which limits its own results."""
        with self.pool.connection() as connection:
            cursor = connection.execute(sql)
            return Result([c.name for c in cursor.description], cursor.fetchall())

    def fetch_capped(self, query: str, max_rows: int) -> Result:
        """Run any SELECT, with the database itself cutting off extra rows and long cells before they are sent to us.

        Numbers stay numbers. Everything else arrives as text, so an unusual type cannot fail to load.
        """
        with self.pool.connection() as connection:
            columns = connection.execute(f"SELECT * FROM ({query}\n) AS q LIMIT 0").description
            names = [f"c{i}" for i in range(len(columns))]   # the query may repeat a column name
            cells = [name if column.type_code in NUMBER_TYPES else f"left({name}::text, {config.MAX_CELL_CHARS})"
                     for name, column in zip(names, columns)]
            rows = connection.execute(f"SELECT {', '.join(cells)} FROM ({query}\n) AS q({', '.join(names)}) "
                                      f"LIMIT {max_rows + 1}").fetchall()
        kept, size = [], 0
        for row in rows[:max_rows]:
            size += sum(len(str(value)) for value in row)
            if kept and size > config.MAX_RESULT_CHARS:
                break
            kept.append(row)
        return Result([c.name for c in columns], kept, len(rows) > len(kept))

    def run_model_query(self, sql: str) -> Result:
        """Run SQL written by the model, after checking it."""
        result = self.fetch_capped(check_select(sql), config.MAX_ROWS)
        result.typed_in = typed_in_columns(sql)
        return result


def normalise_url(url: str) -> str:
    """Accept SQLAlchemy-style URLs such as postgresql+psycopg2:// too."""
    scheme, separator, rest = url.strip().partition("://")
    return f"postgresql://{rest}" if separator and scheme.startswith("postgres") else url.strip()


_databases: dict[str, Database] = {}
_lock = threading.Lock()


def connect(url: str) -> Database:
    with _lock:
        if url not in _databases:
            _databases[url] = Database(url)
        return _databases[url]
