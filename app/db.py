"""SQLite storage for Life OS (stdlib sqlite3, no ORM).

Single table:
  days(date TEXT PRIMARY KEY,
       values_json TEXT NOT NULL,
       updated_at TEXT NOT NULL,
       closed INTEGER NOT NULL DEFAULT 0)

Only logged days have a row; an empty values dict on an open day deletes the
row so that "unlogged" is represented consistently (values {}, updated_at
null, closed false). A closed day keeps its row even with no values.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB_PATH = "data/lifeos.db"

_CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS days ("
    "date TEXT PRIMARY KEY, "
    "values_json TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "closed INTEGER NOT NULL DEFAULT 0)"
)


def get_db_path() -> Path:
    """DB path from env LIFEOS_DB, default data/lifeos.db (resolved per call)."""
    return Path(os.environ.get("LIFEOS_DB") or DEFAULT_DB_PATH)


def connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db() -> None:
    """Create the DB file, parent directory and table; enable WAL mode.

    Existing databases created before v1.1 lack the ``closed`` column; add it
    with ALTER TABLE (existing rows default to open).
    """
    conn = connect()
    try:
        with conn:
            conn.execute(_CREATE_TABLE)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(days)")}
            if "closed" not in columns:
                conn.execute("ALTER TABLE days ADD COLUMN closed INTEGER NOT NULL DEFAULT 0")
    finally:
        conn.close()


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _loads(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def get_day(date: str) -> tuple[dict, str | None, bool]:
    """Return (values, updated_at, closed); unlogged -> ({}, None, False)."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT values_json, updated_at, closed FROM days WHERE date = ?", (date,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {}, None, False
    return _loads(row["values_json"]), row["updated_at"], bool(row["closed"])


def get_days(start: str, end: str) -> dict[str, tuple[dict, str, bool]]:
    """Return {date: (values, updated_at, closed)} for start <= date <= end."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT date, values_json, updated_at, closed FROM days "
            "WHERE date >= ? AND date <= ?",
            (start, end),
        ).fetchall()
    finally:
        conn.close()
    return {
        row["date"]: (_loads(row["values_json"]), row["updated_at"], bool(row["closed"]))
        for row in rows
    }


def save_day(
    date: str,
    updates: dict | None = None,
    *,
    closed: bool | None = None,
) -> tuple[dict, str | None, bool]:
    """Merge value updates and/or a closed flag into a stored day.

    - ``updates``: keys present overwrite; a None value deletes the key.
    - ``closed``: True/False sets the flag; None leaves it unchanged. Closing a
      date with no row creates the row (even if there are no values).
    - Values updates never silently reopen a closed day; reopening requires
      ``closed=False``.
    - An open day with no values left has its row removed (unlogged).

    Returns (values, updated_at, closed).
    """
    conn = connect()
    try:
        with conn:
            row = conn.execute(
                "SELECT values_json, closed FROM days WHERE date = ?", (date,)
            ).fetchone()
            if row is not None:
                values = _loads(row["values_json"])
                is_closed = bool(row["closed"])
            else:
                values = {}
                is_closed = False

            if updates:
                for key, value in updates.items():
                    if value is None:
                        values.pop(key, None)
                    else:
                        values[key] = value

            if closed is not None:
                is_closed = closed

            if not values and not is_closed:
                conn.execute("DELETE FROM days WHERE date = ?", (date,))
                return {}, None, False

            updated_at = _now_iso()
            conn.execute(
                "INSERT INTO days (date, values_json, updated_at, closed) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(date) DO UPDATE SET "
                "values_json = excluded.values_json, "
                "updated_at = excluded.updated_at, "
                "closed = excluded.closed",
                (
                    date,
                    json.dumps(values, ensure_ascii=False, separators=(",", ":")),
                    updated_at,
                    1 if is_closed else 0,
                ),
            )
            return values, updated_at, is_closed
    finally:
        conn.close()
