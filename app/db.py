"""SQLite storage for Life OS (stdlib sqlite3, no ORM).

v2.1 schema:
  days(user_id TEXT NOT NULL, date TEXT NOT NULL, values_json TEXT NOT NULL,
       updated_at TEXT NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
       day_type TEXT NULL, PRIMARY KEY (user_id, date))
  pins(user_id TEXT PRIMARY KEY, salt BLOB, hash BLOB, set_at TEXT)
  pin_failures(user_id TEXT PRIMARY KEY, count INTEGER, locked_until TEXT)
  sessions(token_hash TEXT PRIMARY KEY, user_id TEXT, created_at TEXT, last_seen TEXT)

Only logged days have a row; an empty values dict on an open day deletes the
row so that "unlogged" is represented consistently (values {}, updated_at
null, closed false). A closed day keeps its row even with no values, and a row
with an explicit day_type is kept even when empty/not closed (it counts as not
logged but the type survives clearing values/reopening).

Old v1 databases (date primary key, with or without a ``closed`` column) are
migrated in one transaction to the v2 ``(user_id, date)`` schema. All migrated
rows get the user id from LIFEOS_MIGRATE_USER, else the first user in
users.json, else "default".
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB_PATH = "data/lifeos.db"
DEFAULT_USER_ID = "default"
DAY_TYPE_IDS = ("work", "first_half_off", "second_half_off", "off")

# Sentinel: "day_type not supplied" (distinct from explicit None = default).
UNSET = object()

_CREATE_DAYS_V2 = (
    "CREATE TABLE IF NOT EXISTS days ("
    "user_id TEXT NOT NULL, "
    "date TEXT NOT NULL, "
    "values_json TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "closed INTEGER NOT NULL DEFAULT 0, "
    "day_type TEXT, "
    "PRIMARY KEY (user_id, date))"
)

_CREATE_DAYS_NEW = (
    "CREATE TABLE days_new ("
    "user_id TEXT NOT NULL, "
    "date TEXT NOT NULL, "
    "values_json TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "closed INTEGER NOT NULL DEFAULT 0, "
    "day_type TEXT, "
    "PRIMARY KEY (user_id, date))"
)

_CREATE_PINS = (
    "CREATE TABLE IF NOT EXISTS pins ("
    "user_id TEXT PRIMARY KEY, "
    "salt BLOB NOT NULL, "
    "hash BLOB NOT NULL, "
    "set_at TEXT NOT NULL)"
)

_CREATE_PIN_FAILURES = (
    "CREATE TABLE IF NOT EXISTS pin_failures ("
    "user_id TEXT PRIMARY KEY, "
    "count INTEGER NOT NULL DEFAULT 0, "
    "locked_until TEXT)"
)

_CREATE_SESSIONS = (
    "CREATE TABLE IF NOT EXISTS sessions ("
    "token_hash TEXT PRIMARY KEY, "
    "user_id TEXT NOT NULL, "
    "created_at TEXT NOT NULL, "
    "last_seen TEXT NOT NULL)"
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


def _migrate_user_default(migrate_user: str | None = None) -> str:
    if migrate_user:
        return migrate_user
    env_user = (os.environ.get("LIFEOS_MIGRATE_USER") or "").strip()
    if env_user:
        return env_user
    from . import config  # local import avoids a module cycle

    users = config.load_users()
    if users:
        return users[0]["id"]
    return DEFAULT_USER_ID


def _ensure_auth_tables(conn: sqlite3.Connection) -> None:
    conn.execute(_CREATE_PINS)
    conn.execute(_CREATE_PIN_FAILURES)
    conn.execute(_CREATE_SESSIONS)
    conn.commit()


def init_db(migrate_user: str | None = None) -> None:
    """Create/migrate the DB schema (days + auth tables); enable WAL mode.

    - Missing ``days`` table -> create v2 schema.
    - v1 ``days`` table (date PK, with or without ``closed``) -> one-transaction
      migration to v2 ``(user_id, date)`` PK; existing rows are copied with
      user id from LIFEOS_MIGRATE_USER, else the first users.json user, else
      "default". Running again is a no-op (idempotent).
    """
    conn = connect()
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'days'"
        ).fetchone()
        if table is None:
            conn.execute(_CREATE_DAYS_V2)
            conn.commit()
        else:
            columns = [
                row["name"] for row in conn.execute("PRAGMA table_info(days)").fetchall()
            ]
            if "user_id" not in columns:
                user_id = _migrate_user_default(migrate_user)
                has_closed = "closed" in columns
                closed_expr = "closed" if has_closed else "0"
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DROP TABLE IF EXISTS days_new")
                    conn.execute(_CREATE_DAYS_NEW)
                    conn.execute(
                        "INSERT INTO days_new "
                        "(user_id, date, values_json, updated_at, closed, day_type) "
                        f"SELECT ?, date, values_json, updated_at, {closed_expr}, NULL FROM days",
                        (user_id,),
                    )
                    conn.execute("DROP TABLE days")
                    conn.execute("ALTER TABLE days_new RENAME TO days")
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            else:
                if "closed" not in columns:
                    conn.execute(
                        "ALTER TABLE days ADD COLUMN closed INTEGER NOT NULL DEFAULT 0"
                    )
                    conn.commit()
                if "day_type" not in columns:
                    conn.execute("ALTER TABLE days ADD COLUMN day_type TEXT")
                    conn.commit()
        _ensure_auth_tables(conn)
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


# --- days -------------------------------------------------------------------


def get_day(
    date: str, user_id: str = DEFAULT_USER_ID
) -> tuple[dict, str | None, bool, str | None]:
    """Return (values, updated_at, closed, explicit_day_type).

    Unlogged -> ({}, None, False, None).
    """
    conn = connect()
    try:
        row = conn.execute(
            "SELECT values_json, updated_at, closed, day_type FROM days "
            "WHERE user_id = ? AND date = ?",
            (user_id, date),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {}, None, False, None
    return (
        _loads(row["values_json"]),
        row["updated_at"],
        bool(row["closed"]),
        row["day_type"],
    )


def get_days(
    start: str, end: str, user_id: str = DEFAULT_USER_ID
) -> dict[str, tuple[dict, str, bool, str | None]]:
    """Return {date: (values, updated_at, closed, explicit_day_type)} in range."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT date, values_json, updated_at, closed, day_type FROM days "
            "WHERE user_id = ? AND date >= ? AND date <= ?",
            (user_id, start, end),
        ).fetchall()
    finally:
        conn.close()
    return {
        row["date"]: (
            _loads(row["values_json"]),
            row["updated_at"],
            bool(row["closed"]),
            row["day_type"],
        )
        for row in rows
    }


def save_day(
    date: str,
    updates: dict | None = None,
    *,
    closed: bool | None = None,
    day_type: str | None | object = UNSET,
    user_id: str = DEFAULT_USER_ID,
) -> tuple[dict, str | None, bool, str | None]:
    """Merge value updates, closed flag and/or day_type into a stored day.

    - ``updates``: keys present overwrite; a None value deletes the key.
    - ``closed``: True/False sets the flag; None leaves it unchanged. Closing a
      date with no row creates the row (even if there are no values).
    - ``day_type``: string sets an explicit day type, None resets it to the
      default (NULL), UNSET leaves it unchanged.
    - Values updates never silently reopen a closed day; reopening requires
      ``closed=False``.
    - A row is kept if it has values, is closed, or has an explicit day_type.
      A row with only a day_type counts as not logged but is never deleted by
      clearing values or reopening.

    Returns (values, updated_at, closed, explicit_day_type).
    """
    if day_type is not UNSET and day_type is not None:
        if day_type not in DAY_TYPE_IDS:
            raise ValueError(f"unknown day type: {day_type!r}")

    conn = connect()
    try:
        with conn:
            row = conn.execute(
                "SELECT values_json, closed, day_type FROM days "
                "WHERE user_id = ? AND date = ?",
                (user_id, date),
            ).fetchone()
            if row is not None:
                values = _loads(row["values_json"])
                is_closed = bool(row["closed"])
                stored_day_type = row["day_type"]
            else:
                values = {}
                is_closed = False
                stored_day_type = None

            if updates:
                for key, value in updates.items():
                    if value is None:
                        values.pop(key, None)
                    else:
                        values[key] = value

            if closed is not None:
                is_closed = closed

            if day_type is not UNSET:
                stored_day_type = day_type

            if not values and not is_closed and stored_day_type is None:
                conn.execute(
                    "DELETE FROM days WHERE user_id = ? AND date = ?", (user_id, date)
                )
                return {}, None, False, None

            updated_at = _now_iso()
            conn.execute(
                "INSERT INTO days "
                "(user_id, date, values_json, updated_at, closed, day_type) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, date) DO UPDATE SET "
                "values_json = excluded.values_json, "
                "updated_at = excluded.updated_at, "
                "closed = excluded.closed, "
                "day_type = excluded.day_type",
                (
                    user_id,
                    date,
                    json.dumps(values, ensure_ascii=False, separators=(",", ":")),
                    updated_at,
                    1 if is_closed else 0,
                    stored_day_type,
                ),
            )
            return values, updated_at, is_closed, stored_day_type
    finally:
        conn.close()


def clear_days(user_id: str = DEFAULT_USER_ID) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM days WHERE user_id = ?", (user_id,))
    finally:
        conn.close()


# --- pins / sessions --------------------------------------------------------


def get_pin(user_id: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT user_id, salt, hash, set_at FROM pins WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else None


def set_pin(user_id: str, salt: bytes, pin_hash: bytes, set_at: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO pins (user_id, salt, hash, set_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "salt = excluded.salt, hash = excluded.hash, set_at = excluded.set_at",
                (user_id, sqlite3.Binary(salt), sqlite3.Binary(pin_hash), set_at),
            )
    finally:
        conn.close()


def has_pin(user_id: str) -> bool:
    conn = connect()
    try:
        row = conn.execute("SELECT 1 FROM pins WHERE user_id = ?", (user_id,)).fetchone()
    finally:
        conn.close()
    return row is not None


def users_with_pin() -> set[str]:
    conn = connect()
    try:
        rows = conn.execute("SELECT user_id FROM pins").fetchall()
    finally:
        conn.close()
    return {row["user_id"] for row in rows}


def delete_pin(user_id: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM pins WHERE user_id = ?", (user_id,))
    finally:
        conn.close()


def get_pin_failures(user_id: str) -> tuple[int, str | None]:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT count, locked_until FROM pin_failures WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return 0, None
    return int(row["count"]), row["locked_until"]


def set_pin_failures(user_id: str, count: int, locked_until: str | None = None) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO pin_failures (user_id, count, locked_until) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "count = excluded.count, locked_until = excluded.locked_until",
                (user_id, count, locked_until),
            )
    finally:
        conn.close()


def clear_pin_failures(user_id: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM pin_failures WHERE user_id = ?", (user_id,))
    finally:
        conn.close()


def create_session(token_hash: str, user_id: str, created_at: str, last_seen: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen) "
                "VALUES (?, ?, ?, ?)",
                (token_hash, user_id, created_at, last_seen),
            )
    finally:
        conn.close()


def get_session(token_hash: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT token_hash, user_id, created_at, last_seen FROM sessions "
            "WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else None


def touch_session(token_hash: str, last_seen: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute(
                "UPDATE sessions SET last_seen = ? WHERE token_hash = ?",
                (last_seen, token_hash),
            )
    finally:
        conn.close()


def delete_session(token_hash: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
    finally:
        conn.close()


def delete_sessions_for_user(user_id: str) -> None:
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    finally:
        conn.close()


def reset_user_auth(user_id: str) -> None:
    """Delete a user's PIN, failure counter and all sessions (one transaction)."""
    conn = connect()
    try:
        with conn:
            conn.execute("DELETE FROM pins WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM pin_failures WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    finally:
        conn.close()
