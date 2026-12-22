#!/usr/bin/env python3
"""Restore a D1 SQL export in memory and report whether it is recoverable."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import time

REQUIRED_TABLES = (
    "activities", "customers", "projects", "recommended_tasks",
    "timesheet_tokens", "timesheets", "users",
)


def authorize(action, *_):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_CREATE_VTABLE):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def verify(path):
    with closing(sqlite3.connect(":memory:")) as db:
        db.set_authorizer(authorize)
        db.executescript(path.read_text(encoding="utf-8"))
        if db.in_transaction:
            raise ValueError("export ended inside a transaction")
        tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_schema WHERE type = 'table'")}
        missing = set(REQUIRED_TABLES) - tables
        if missing:
            raise ValueError(f"missing tables: {', '.join(sorted(missing))}")
        if db.execute("PRAGMA main.integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if db.execute("PRAGMA main.foreign_key_check").fetchone():
            raise ValueError("foreign key check failed")
        return {table: db.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
                for table in REQUIRED_TABLES}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="SQL export, or directory containing timed backups")
    parser.add_argument("--max-age-hours", type=int, help="fail if the newest backup is older than this")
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
        counts = verify(path)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"backup verification failed: {error}\n")
    print(f"verified {path.name} ({age:.1f}h old): " + ", ".join(f"{table}={count}" for table, count in counts.items()))


if __name__ == "__main__":
    main()
