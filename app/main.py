"""Life OS FastAPI application: JSON API under /api plus static web/ frontend."""

from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles

from . import config, db, scoring

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_RANGE_DAYS = 400
DEFAULT_TZ = "Asia/Karachi"


@asynccontextmanager
async def lifespan(_app: FastAPI):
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


def day_response(
    day: str,
    items: list[dict],
    values: dict[str, Any],
    updated_at: str | None,
    closed: bool,
    weekend_days: list[str],
) -> dict[str, Any]:
    scores, overall = scoring.score_day(
        items,
        values,
        day,
        closed=closed,
        is_today=(day == current_today()),
        weekend_days=weekend_days,
    )
    return {
        "date": day,
        "values": values,
        "scores": scores,
        "overall": overall,
        "updated_at": updated_at,
        "closed": closed,
    }


@app.get("/api/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/config")
def get_config() -> dict[str, Any]:
    # Return every item plus weekend_days; the frontend decides visibility
    # using active_from/active_to and weekend overrides against the viewed date.
    return config.load_config()


@app.get("/api/day/{day}")
def get_day(day: str) -> dict[str, Any]:
    parse_date(day)
    cfg = config.load_config()
    values, updated_at, closed = db.get_day(day)
    return day_response(day, cfg["items"], values, updated_at, closed, cfg["weekend_days"])


@app.put("/api/day/{day}")
def put_day(day: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    parse_date(day)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    if "values" not in payload and "closed" not in payload:
        raise HTTPException(
            status_code=400,
            detail='Body must include "values" and/or "closed"',
        )

    values = payload.get("values")
    if values is not None and not isinstance(values, dict):
        raise HTTPException(status_code=400, detail='"values" must be an object')

    closed = payload.get("closed")
    if closed is not None and not isinstance(closed, bool):
        raise HTTPException(status_code=400, detail='"closed" must be true or false')

    cfg = config.load_config()
    items = cfg["items"]
    if values is not None:
        known_ids = config.item_ids(items)
        unknown_ids = sorted(key for key in values if key not in known_ids)
        if unknown_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown item id(s): {', '.join(unknown_ids)}",
            )

    merged_values, updated_at, merged_closed = db.save_day(day, values, closed=closed)
    return day_response(
        day, items, merged_values, updated_at, merged_closed, cfg["weekend_days"]
    )


@app.get("/api/range")
def get_range(
    date_from: str = Query(..., alias="from"),
    to: str = Query(...),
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

    cfg = config.load_config()
    items = cfg["items"]
    weekend_days = cfg["weekend_days"]
    today = current_today()
    stored = db.get_days(start.isoformat(), end.isoformat())

    days: list[dict[str, Any]] = []
    current = start
    while current <= end:
        iso = current.isoformat()
        row = stored.get(iso)
        if row is not None:
            values, _updated_at, closed = row
            logged = True
        else:
            values, closed, logged = {}, False, False
        scores, overall = scoring.score_day(
            items,
            values,
            iso,
            closed=closed,
            is_today=(iso == today),
            weekend_days=weekend_days,
        )
        days.append(
            {
                "date": iso,
                "logged": logged,
                "closed": closed,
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
