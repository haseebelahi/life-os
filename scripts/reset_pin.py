#!/usr/bin/env python3
"""Reset one user's Life OS PIN and sign out all of their sessions.

Usage:
    uv run python scripts/reset_pin.py --user ID

Deletes the user's PIN, failure/lockout counter and every session for that
user, so they can set a new 4-digit PIN on next sign-in. Prints only a
confirmation; no PIN or token is ever shown.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import db  # noqa: E402


def reset_pin(user_id: str) -> None:
    db.init_db()
    db.reset_user_auth(user_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset a Life OS user's PIN")
    parser.add_argument("--user", required=True, help="User id to reset")
    args = parser.parse_args()
    user_id = args.user.strip()
    if not user_id:
        parser.error("--user must not be empty")
    reset_pin(user_id)
    print(f"PIN reset for user {user_id}.")


if __name__ == "__main__":
    main()
