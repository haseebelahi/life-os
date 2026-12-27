"""Life OS FastAPI application: JSON API under /api plus static web/ frontend.

Supports two modes:
- single-user (no users.json): no auth, LIFEOS_ITEMS config resolution, all
  rows belong to the implicit user id ``default`` — identical to v1.
- multi-user (users.json via LIFEOS_USERS or config/users.json): session
  tokens (Bearer) protect config/day/range, each user has their own items file
  and their own rows in the database.
"""

from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config, db, scoring

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_RANGE_DAYS = 400
DEFAULT_TZ = "Asia/Karachi"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Validate users.json and every referenced items file before serving.
    config.load_users()
    db.init_db()
    yield


app = FastAPI(title="Life OS", lifespan=lifespan)


def current_today(now: datetime | None = None) -> str:
    """Server's "today" as YYYY-MM-DD in env LIFEOS_TZ (default Asia/Karachi).

    ``now`` can be injected in tests; naive datetimes are treated as UTC.
    """
    tz = ZoneInfo(os.environ.get("LIFEOS_TZ") or DEFAULT_TZ)
    if now is None:
        return datetime.now(tz).date().isoformat()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(tz).date().isoformat()


def parse_date(value: str) -> date:
    """Parse a strict YYYY-MM-DD path/query parameter or raise HTTP 400."""
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise HTTPException(status_code=400, detail=f"Invalid date (expected YYYY-MM-DD): {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid date: {value!r}") from None


# --- auth (multi-user mode) -------------------------------------------------


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_auth(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Dependency for protected endpoints.

    Single mode: no header needed, implicit user id "default".
    Multi mode: valid ``Authorization: Bearer <token>`` required, else 401.
    """
    users = config.load_users()
    if users is None:
        return {
            "mode": "single",
            "user_id": db.DEFAULT_USER_ID,
            "user": None,
            "token": None,
            "users": None,
        }
    token = _bearer_token(authorization)
    if token is None:
        raise _unauthorized()
    user_id = auth.resolve_token(token)
    if user_id is None:
        raise _unauthorized()
    user = next((entry for entry in users if entry["id"] == user_id), None)
    if user is None:
        raise _unauthorized()
    return {
        "mode": "multi",
        "user_id": user_id,
        "user": user,
        "token": token,
        "users": users,
    }


def _effective_config(ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx["mode"] == "multi":
        return config.load_config(ctx["user"]["items_path"])
    return config.load_config()


def _public_user(user: dict[str, Any]) -> dict[str, str]:
    return {"id": user["id"], "name": user["name"]}


def _week_context(
    week_rows: dict[str, tuple[dict[str, Any], str, bool, str | None]],
    day_iso: str,
) -> dict[str, dict[str, Any]]:
    """Build scoring week context for the Mon–Sun week containing ``day_iso``."""
    ctx: dict[str, dict[str, Any]] = {}
    for d in scoring.week_dates(day_iso):
        row = week_rows.get(d)
        if row is not None:
            values, _updated_at, closed, stored_type = row
            ctx[d] = {"values": values, "closed": closed, "day_type": stored_type}
    return ctx


def day_response(
    day: str,
    items: list[dict],
    values: dict[str, Any],
    updated_at: str | None,
    closed: bool,
    weekend_days: list[str],
    stored_day_type: str | None = None,
    week_context: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    effective_type = scoring.effective_day_type(day, weekend_days, stored_day_type)
    scores, overall = scoring.score_day(
        items,
        values,
        day,
        closed=closed,
        is_today=(day == current_today()),
        weekend_days=weekend_days,
        day_type=stored_day_type,
        week_context=week_context,
    )
    weekly = scoring.weekly_summary(
        items,
        day,
        values,
        closed=closed,
        weekend_days=weekend_days,
        day_type=stored_day_type,
        week_context=week_context,
    )
    return {
        "date": day,
        "values": values,
        "scores": scores,
        "overall": overall,
        "updated_at": updated_at,
        "closed": closed,
        "day_type": effective_type,
        "day_type_set": stored_day_type is not None,
        "weekly": weekly,
    }


@app.get("/api/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/users")
def get_users() -> dict[str, Any]:
    users = config.load_users()
    if users is None:
        return {"mode": "single", "users": []}
    pinned = db.users_with_pin()
    return {
        "mode": "multi",
        "users": [
            {"id": user["id"], "name": user["name"], "has_pin": user["id"] in pinned}
            for user in users
        ],
    }


@app.post("/api/session")
def create_session(payload: Any = Body(...)):
    users = config.load_users()
    if users is None:
        raise HTTPException(status_code=404, detail="Multi-user mode is not enabled")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    user_id = payload.get("user_id")
    pin = payload.get("pin")
    if not isinstance(user_id, str) or not config.USER_ID_RE.fullmatch(user_id):
        raise HTTPException(
            status_code=400,
            detail="user_id must be a lowercase id ([a-z0-9_-]+)",
        )
    if not auth.is_valid_pin(pin):
        raise HTTPException(status_code=400, detail="PIN must be exactly 4 digits")

    user = next((entry for entry in users if entry["id"] == user_id), None)
    if user is None:
        raise HTTPException(status_code=404, detail="Unknown user")

    try:
        auth.verify_or_claim_pin(user_id, pin)
    except auth.PinLocked as exc:
        return JSONResponse(
            status_code=423,
            content={
                "detail": "Too many wrong PIN attempts",
                "retry_after_seconds": exc.retry_after_seconds,
            },
        )
    except auth.InvalidPin:
        raise HTTPException(status_code=401, detail="Incorrect PIN") from None

    token = auth.issue_session(user_id)
    return {"token": token, "user": _public_user(user)}


@app.get("/api/session")
def get_session(ctx: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    if ctx["mode"] != "multi":
        raise HTTPException(status_code=404, detail="Multi-user mode is not enabled")
    return {"user": _public_user(ctx["user"])}


@app.delete("/api/session")
def delete_session(ctx: dict[str, Any] = Depends(require_auth)) -> dict[str, bool]:
    if ctx["mode"] != "multi":
        raise HTTPException(status_code=404, detail="Multi-user mode is not enabled")
    auth.revoke_token(ctx["token"])
    return {"ok": True}


@app.get("/api/config")
def get_config(ctx: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    # Return every item plus weekend_days; the frontend decides visibility
    # using active_from/active_to and weekend overrides against the viewed date.
    return _effective_config(ctx)


@app.get("/api/day/{day}")
def get_day(day: str, ctx: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    parse_date(day)
    cfg = _effective_config(ctx)
    values, updated_at, closed, stored_day_type = db.get_day(day, user_id=ctx["user_id"])
    monday, sunday = scoring.week_bounds(day)
    week_rows = db.get_days(monday, sunday, user_id=ctx["user_id"])
    return day_response(
        day,
        cfg["items"],
        values,
        updated_at,
        closed,
        cfg["weekend_days"],
        stored_day_type,
        _week_context(week_rows, day),
    )


@app.put("/api/day/{day}")
def put_day(
    day: str,
    payload: dict[str, Any] = Body(...),
    ctx: dict[str, Any] = Depends(require_auth),
) -> dict[str, Any]:
    parse_date(day)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    if (
        "values" not in payload
        and "closed" not in payload
        and "day_type" not in payload
    ):
        raise HTTPException(
            status_code=400,
            detail='Body must include "values", "closed" and/or "day_type"',
        )

    values = payload.get("values")
    if values is not None and not isinstance(values, dict):
        raise HTTPException(status_code=400, detail='"values" must be an object')

    closed = payload.get("closed")
    if closed is not None and not isinstance(closed, bool):
        raise HTTPException(status_code=400, detail='"closed" must be true or false')

    has_day_type = "day_type" in payload
    day_type_value = payload.get("day_type")
    if has_day_type and day_type_value is not None:
        if (
            not isinstance(day_type_value, str)
            or day_type_value not in config.DAY_TYPE_IDS
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown day_type {day_type_value!r} "
                    f"(expected one of: {', '.join(config.DAY_TYPE_IDS)})"
                ),
            )

    cfg = _effective_config(ctx)
    items = cfg["items"]
    if values is not None:
        known_ids = config.item_ids(items)
        unknown_ids = sorted(key for key in values if key not in known_ids)
        if unknown_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown item id(s): {', '.join(unknown_ids)}",
            )

    stored_day_type = day_type_value if has_day_type else db.UNSET
    merged_values, updated_at, merged_closed, merged_day_type = db.save_day(
        day,
        values,
        closed=closed,
        day_type=stored_day_type,
        user_id=ctx["user_id"],
    )
    monday, sunday = scoring.week_bounds(day)
    week_rows = db.get_days(monday, sunday, user_id=ctx["user_id"])
    return day_response(
        day,
        items,
        merged_values,
        updated_at,
        merged_closed,
        cfg["weekend_days"],
        merged_day_type,
        _week_context(week_rows, day),
    )


@app.get("/api/range")
def get_range(
    date_from: str = Query(..., alias="from"),
    to: str = Query(...),
    ctx: dict[str, Any] = Depends(require_auth),
) -> dict[str, Any]:
    start = parse_date(date_from)
    end = parse_date(to)
    if start > end:
        raise HTTPException(status_code=400, detail="'from' must be on or before 'to'")
    count = (end - start).days + 1
    if count > MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=400,
            detail=f"Range too large: {count} days (max {MAX_RANGE_DAYS})",
        )

    cfg = _effective_config(ctx)
    items = cfg["items"]
    weekend_days = cfg["weekend_days"]
    today = current_today()
    # Weekly-target scoring needs earlier days of the first partial week too, so
    # load rows from the Monday of the starting week.
    extended_start = start - timedelta(days=start.weekday())
    stored = db.get_days(extended_start.isoformat(), end.isoformat(), user_id=ctx["user_id"])

    days: list[dict[str, Any]] = []
    current = start
    while current <= end:
        iso = current.isoformat()
        row = stored.get(iso)
        if row is not None:
            values, _updated_at, closed, stored_day_type = row
            # A row with only an explicit day type (no values, not closed) is
            # not logged, but its type is kept and still returned below.
            logged = closed or bool(values)
        else:
            values, closed, stored_day_type, logged = {}, False, None, False
        effective_type = scoring.effective_day_type(iso, weekend_days, stored_day_type)
        week_context = _week_context(stored, iso)
        scores, overall = scoring.score_day(
            items,
            values,
            iso,
            closed=closed,
            is_today=(iso == today),
            weekend_days=weekend_days,
            day_type=stored_day_type,
            week_context=week_context,
        )
        days.append(
            {
                "date": iso,
                "logged": logged,
                "closed": closed,
                "day_type": effective_type,
                "day_type_set": stored_day_type is not None,
                "overall": overall,
                "scores": scores,
                "values": values,
            }
        )
        current += timedelta(days=1)

    return {"days": days}


WEB_DIR.mkdir(exist_ok=True)


class NoCacheStaticFiles(StaticFiles):
    """Serve the frontend with Cache-Control: no-cache for easy iteration."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


# Mounted last so /api routes always win.
app.mount("/", NoCacheStaticFiles(directory=str(WEB_DIR), html=True), name="web")
