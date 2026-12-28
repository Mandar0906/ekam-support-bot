"""Load an Excel workbook (one sheet per table) into PostgreSQL.

    python scripts/load_excel.py data.xlsx postgresql://user:pass@host/db [--schema schema.sql]

Without --schema, column types are guessed from the cells and no keys are declared,
which is a good test of how well the bot finds relationships by itself.
"""
import argparse
import datetime

import openpyxl
import psycopg
from psycopg import sql

TYPES = {bool: "boolean", int: "bigint", float: "numeric", datetime.datetime: "timestamp", datetime.time: "time"}


def column_type(values):
    kinds = {type(v) for v in values if v is not None}
    if kinds == {datetime.datetime} and all(v.time() == datetime.time() for v in values if v):
        return "date"
    if kinds == {int, float}:
        return "numeric"
    return TYPES.get(kinds.pop(), "text") if len(kinds) == 1 else "text"


parser = argparse.ArgumentParser()
parser.add_argument("workbook")
parser.add_argument("db_url")
parser.add_argument("--schema", help="SQL file with CREATE TABLE statements")
args = parser.parse_args()

sheets = {sheet.title: list(sheet.values) for sheet in openpyxl.load_workbook(args.workbook, read_only=True)}
with psycopg.connect(args.db_url) as connection:
    if args.schema:
        connection.execute(open(args.schema).read())
    existing = {r[0] for r in connection.execute("SELECT table_name FROM information_schema.tables")}
    for name, (header, *rows) in sheets.items():
        if name.upper() == "README":
            continue
        if name not in existing:
            columns = [sql.SQL("{} " + column_type([r[i] for r in rows])).format(sql.Identifier(h))
                       for i, h in enumerate(header)]
            connection.execute(sql.SQL("CREATE TABLE {} ({})").format(sql.Identifier(name), sql.SQL(", ").join(columns)))
        with connection.cursor().copy(sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier(name), sql.SQL(", ").join(map(sql.Identifier, header)))) as copy:
            for row in rows:
                copy.write_row(row)
        print(f"{name}: {len(rows)} rows")
