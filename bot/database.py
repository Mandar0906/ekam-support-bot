"""Safe, read-only access to a customer's PostgreSQL database.

Three independent layers stop a bad query: the SQL is parsed and must be a single SELECT,
the session is read-only, and every statement has a timeout.
"""
import datetime
import decimal
import threading
from dataclasses import dataclass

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
BLOCKED_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")


class UnsafeQuery(ValueError):
    pass


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    truncated: bool = False

    def as_text(self) -> str:
        if not self.rows:
            return "(no rows)"
        lines = [" | ".join(self.columns)]
        lines += [" | ".join(format_value(v) for v in row) for row in self.rows]
        lines.append(f"({len(self.rows)} rows{', MORE EXIST - result cut off' if self.truncated else ''})")
        return "\n".join(lines)


def format_value(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, decimal.Decimal):
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, datetime.datetime):
        return value.isoformat(sep=" ", timespec="minutes")
    text = str(value).replace("\n", " ")
    return text if len(text) <= 1500 else text[:1500] + "..."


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
                                   max_idle=60, timeout=15, configure=self._configure, open=True)

    @staticmethod
    def _configure(connection):
        connection.read_only = True
        connection.execute(f"SET SESSION statement_timeout = {config.STATEMENT_TIMEOUT_MS}")
        connection.commit()

    def fetch(self, sql, params=None, limit: int | None = None) -> Result:
        """Run trusted SQL written by this program."""
        with self.pool.connection() as connection:
            cursor = connection.execute(sql, params)
            rows = cursor.fetchmany(limit + 1) if limit else cursor.fetchall()
            columns = [c.name for c in cursor.description]
        return Result(columns, rows[:limit] if limit else rows, bool(limit) and len(rows) > limit)

    def run_model_query(self, sql: str) -> Result:
        """Run SQL written by the model, after checking it."""
        return self.fetch(check_select(sql), limit=config.MAX_ROWS)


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
