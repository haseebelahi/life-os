"""PIN hashing/lockout and session-token helpers for multi-user mode.

PINs are stored as PBKDF2-HMAC-SHA256 (200,000 iterations) with a random
16-byte salt. Session tokens are 32 random bytes (token_urlsafe) and only
their SHA-256 hex digest is persisted. No PIN or token is ever logged.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
from datetime import datetime, timedelta, timezone

from . import db

PIN_RE = re.compile(r"^[0-9]{4}$")
PBKDF2_ITERATIONS = 200_000
MAX_PIN_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60


class InvalidPin(Exception):
    """The supplied PIN did not match the stored PIN."""


class PinLocked(Exception):
    """Too many wrong PIN attempts; carries the remaining lockout in seconds."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many wrong PIN attempts")
        self.retry_after_seconds = int(retry_after_seconds)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_valid_pin(pin: object) -> bool:
    return isinstance(pin, str) and bool(PIN_RE.fullmatch(pin))


def hash_pin(pin: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PBKDF2_ITERATIONS)


def verify_or_claim_pin(user_id: str, pin: str) -> None:
    """Set the PIN on first claim, otherwise verify it with lockout handling.

    Raises InvalidPin on a wrong PIN, or PinLocked (5 failures -> 15 min).
    A successful PIN clears the failure counter.
    """
    now = _now()
    existing = db.get_pin(user_id)
    if existing is None:
        # First claim: the first 4-digit PIN sets it.
        salt = secrets.token_bytes(16)
        digest = hash_pin(pin, salt)
        db.set_pin(user_id, salt, digest, _iso(now))
        db.clear_pin_failures(user_id)
        return

    count, locked_until_raw = db.get_pin_failures(user_id)
    locked_until = _parse_iso(locked_until_raw)
    if locked_until is not None:
        if locked_until > now:
            retry = max(1, math.ceil((locked_until - now).total_seconds()))
            raise PinLocked(retry)
        # Lockout expired: start a fresh attempt window.
        db.clear_pin_failures(user_id)
        count = 0

    candidate = hash_pin(pin, existing["salt"])
    if hmac.compare_digest(candidate, existing["hash"]):
        db.clear_pin_failures(user_id)
        return

    count += 1
    if count >= MAX_PIN_FAILURES:
        until = now + timedelta(seconds=LOCKOUT_SECONDS)
        db.set_pin_failures(user_id, count, _iso(until))
        raise PinLocked(LOCKOUT_SECONDS)
    db.set_pin_failures(user_id, count, None)
    raise InvalidPin()


def token_hash_for(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_session(user_id: str) -> str:
    """Create a session for the user and return the plain token (stored hashed)."""
    token = secrets.token_urlsafe(32)
    now_iso = _iso(_now())
    db.create_session(token_hash_for(token), user_id, now_iso, now_iso)
    return token


def resolve_token(token: str | None) -> str | None:
    """Return the session's user id for a valid token, else None."""
    if not token:
        return None
    token_hash = token_hash_for(token)
    row = db.get_session(token_hash)
    if row is None:
        return None
    db.touch_session(token_hash, _iso(_now()))
    return row["user_id"]


def revoke_token(token: str) -> None:
    if token:
        db.delete_session(token_hash_for(token))
