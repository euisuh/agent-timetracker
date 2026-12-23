#!/usr/bin/env python3
"""Restore a D1 SQL export in memory and report whether it is recoverable."""

import argparse
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time

REQUIRED_TABLES = (
    "activities", "customers", "projects", "recommended_tasks",
    "timesheet_tokens", "timesheets", "users", "timesheet_id_sequence", "metadata_id_sequences",
)


def authorize(action, *_):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_CREATE_VTABLE):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def executable_schema(db):
    return {
        (kind, name): normalize_sql(sql)
        for kind, name, sql in db.execute(
            "SELECT type, name, sql FROM main.sqlite_schema WHERE type IN ('trigger', 'view')"
        )
    }


def normalize_sql(sql):
    if sql is None:
        return None
    tokens = re.findall(r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|\w+|[^\s]", sql, re.S)
    return tuple(
        token if token.startswith("'") else token.strip('"\x60[]').lower()
        for token in tokens if not token.startswith(("--", "/*"))
    )


def schema(db, table):
    definition = db.execute(
        "SELECT sql FROM main.sqlite_schema WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()[0]
    indexes = {
        name: (normalize_sql(sql), db.execute("SELECT * FROM pragma_index_xinfo(?, 'main')", (name,)).fetchall())
        for name, sql in db.execute("SELECT name, sql FROM main.sqlite_schema WHERE type = 'index' AND tbl_name = ?", (table,))
    }
    return (
        db.execute(f"PRAGMA main.table_info({table})").fetchall(),
        set(db.execute(f"PRAGMA main.foreign_key_list({table})")),
        normalize_sql(definition),
        indexes,
    )


def verify(path, migrations):
    with closing(sqlite3.connect(":memory:")) as db, closing(sqlite3.connect(":memory:")) as expected:
        for migration in sorted(migrations.glob("*.sql")):
            expected.executescript(migration.read_text(encoding="utf-8"))
        expected_objects = executable_schema(expected)
        unexpected_object = False

        def authorize_export(action, name, *args):
            nonlocal unexpected_object
            if (action in (sqlite3.SQLITE_CREATE_TEMP_TRIGGER, sqlite3.SQLITE_CREATE_TEMP_VIEW)
                    or action == sqlite3.SQLITE_CREATE_TRIGGER and ("trigger", name) not in expected_objects
                    or action == sqlite3.SQLITE_CREATE_VIEW and ("view", name) not in expected_objects):
                unexpected_object = True
                return sqlite3.SQLITE_DENY
            return authorize(action, name, *args)

        db.set_authorizer(authorize_export)
        try:
            db.executescript(path.read_text(encoding="utf-8"))
        except sqlite3.Error as error:
            if unexpected_object:
                raise ValueError("unexpected trigger or view schema") from error
            raise
        if db.in_transaction:
            raise ValueError("export ended inside a transaction")
        if executable_schema(db) != expected_objects:
            raise ValueError("unexpected trigger or view schema")
        tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_schema WHERE type = 'table'")}
        missing = set(REQUIRED_TABLES) - tables
        if missing:
            raise ValueError(f"missing tables: {', '.join(sorted(missing))}")
        for table in REQUIRED_TABLES:
            expected_schema = schema(expected, table)
            if not expected_schema[0] or schema(db, table) != expected_schema:
                raise ValueError(f"unexpected schema for {table}")
        if db.execute("PRAGMA main.integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if db.execute("PRAGMA main.foreign_key_check").fetchone():
            raise ValueError("foreign key check failed")
        sequence = db.execute("SELECT singleton, last_id FROM main.timesheet_id_sequence").fetchall()
        highest = db.execute("SELECT MAX(COALESCE(MAX(id), 0), COALESCE(MAX(task_id), 0)) FROM main.timesheets").fetchone()[0]
        if len(sequence) != 1 or sequence[0][0] != 1 or type(sequence[0][1]) is not int or sequence[0][1] < highest:
            raise ValueError("invalid timesheet ID sequence")
        counts = {table: db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
                  for table in REQUIRED_TABLES}
        metadata = dict(db.execute("SELECT name, last_id FROM main.metadata_id_sequences"))
        for name in ("projects", "recommended_tasks"):
            last_id = metadata.get(name)
            highest = db.execute(f"SELECT COALESCE(MAX(id), 0) FROM main.{name}").fetchone()[0]
            if type(last_id) is not int or last_id < highest:
                raise ValueError(f"invalid {name} ID sequence")
        return {**counts, "last_id": sequence[0][1],
                "projects_last_id": metadata["projects"],
                "recommended_tasks_last_id": metadata["recommended_tasks"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="SQL export, or directory containing timed backups")
    parser.add_argument("--max-age-hours", type=int, help="fail if the newest backup is older than this")
    here = Path(__file__).resolve().parent
    migrations = here / "migrations" if (here / "migrations").is_dir() else here.parent / "migrations"
    parser.add_argument("--counts", type=Path, nargs=2, metavar=("BEFORE", "AFTER"),
                        help="Wrangler JSON from source queries bracketing the export")
    args = parser.parse_args()
    if args.max_age_hours is not None and args.max_age_hours < 1:
        parser.error("--max-age-hours must be positive")
    try:
        path = args.source
        if path.is_dir():
            path = max((entry for entry in path.glob("timetracker-*.sql") if entry.is_file()),
                       key=lambda entry: entry.stat().st_mtime, default=None)
            if path is None:
                raise ValueError("no backups found")
        age = (time.time() - path.stat().st_mtime) / 3600
        if args.max_age_hours is not None and age > args.max_age_hours:
            raise ValueError(f"newest backup is {age:.1f}h old (limit {args.max_age_hours}h)")
        counts = verify(path, migrations)
        for source in args.counts or []:
            result = json.loads(source.read_text(encoding="utf-8"))
            if (not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict)
                    or result[0].get("success") is not True or result[0].get("results") != [counts]):
                raise ValueError("restored counts differ from independent source counts")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"backup verification failed: {error}\n")
    print(f"verified {path.name} ({age:.1f}h old): " + ", ".join(f"{table}={count}" for table, count in counts.items()))


if __name__ == "__main__":
    main()
