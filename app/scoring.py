"""Generic, data-driven scoring rules for Life OS.

All thresholds and mappings live in config/items.json; this module only knows
how to interpret each rule ``kind``. Scores are always computed on read, so
editing thresholds in items.json applies retroactively.

Item statuses:
  green (1.0) | yellow (0.5) | red (0.0) | none (no value) | inactive
"""

from __future__ import annotations

import re
from datetime import date as date_cls
from typing import Any

STATUS_SCORES: dict[str, float] = {"green": 1.0, "yellow": 0.5, "red": 0.0}

OVERALL_GREEN_MIN = 0.8
OVERALL_YELLOW_MIN = 0.55
OVERALL_MIN_ITEMS = 3

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
WEEKDAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def parse_time(value: str) -> int:
    """Parse "HH:MM" (24h) into minutes since midnight."""
    if not isinstance(value, str):
        raise ValueError(f"invalid time: {value!r}")
    match = _TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"invalid time: {value!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def time_to_minutes(value: str, wrap_before: str | None = None) -> int:
    """Minutes used for clock-time comparisons.

    When ``wrap_before`` is set (e.g. "12:00" for bedtime), any time earlier
    than that boundary is treated as after midnight (+24h), so 00:30 sorts
    after 23:45.
    """
    minutes = parse_time(value)
    if wrap_before is not None and minutes < parse_time(wrap_before):
        minutes += 24 * 60
    return minutes


def _iso_date(day: str | date_cls) -> str:
    if isinstance(day, date_cls):
        return day.isoformat()
    return str(day)


def is_active(item: dict, day: str | date_cls) -> bool:
    """Whether an item counts on the given date (inside active_from/active_to)."""
    day_iso = _iso_date(day)
    active_from = item.get("active_from")
    active_to = item.get("active_to")
    if active_from is not None and day_iso < active_from:
        return False
    if active_to is not None and day_iso > active_to:
        return False
    return True


def is_weekend_day(
    day: str | date_cls, weekend_days: list[str] | set[str] | None
) -> bool:
    """Whether the date falls on one of the configured weekend_days codes."""
    if not weekend_days:
        return False
    weekday = date_cls.fromisoformat(_iso_date(day)).weekday()
    return WEEKDAY_CODES[weekday] in set(weekend_days)


def is_off(item: dict, day: str | date_cls, weekend_days=None) -> bool:
    """True when the item is not expected on this date (weekend "off")."""
    return is_weekend_day(day, weekend_days) and item.get("weekend") == "off"


def item_for_day(item: dict, day: str | date_cls, weekend_days=None) -> dict:
    """Return the item definition effective on this date.

    On weekend days, an object-valued ``weekend`` override is shallow-merged
    over the normal definition (e.g. replaces ``rule`` and/or ``target``).
    """
    if is_weekend_day(day, weekend_days):
        weekend = item.get("weekend")
        if isinstance(weekend, dict):
            return {**item, **weekend}
    return item


def score_item(
    item: dict,
    value: Any,
    day: str | date_cls,
    *,
    closed: bool = False,
    is_today: bool = False,
    weekend_days: list[str] | set[str] | None = None,
) -> dict:
    """Score a single item for one day.

    Returns ``{"status": str, "score": float | None}``.

    - Weekend ``off`` items: status ``off`` (score null) regardless of value,
      closed flag or today rules — like ``inactive``, never counted or red.
    - Weekend object overrides (rule/target) apply on configured weekend dates.
    - Open day: a missing/None value is ``none`` (never red) — missing != failed.
    - Closed day: every scored, active item with no value (or an empty /
      unusable value) is ``red`` (missed, score 0).
    - Today (open): checklist items whose computed status would be red or
      yellow become ``pending`` (score null) — they may still be completed today.
    """
    if not is_active(item, day):
        return {"status": "inactive", "score": None}
    if is_off(item, day, weekend_days):
        return {"status": "off", "score": None}

    effective = item_for_day(item, day, weekend_days)
    if not effective.get("scored", True):
        return {"status": "none", "score": None}

    if value is None:
        if closed:
            return {"status": "red", "score": 0.0}
        return {"status": "none", "score": None}

    status = _score_value(effective, value)
    if closed and status == "none":
        # Closed day: an empty checklist/meal map or unusable value counts as missed.
        status = "red"
    if status == "none":
        return {"status": "none", "score": None}

    if (
        is_today
        and not closed
        and effective.get("type") == "checklist"
        and status in ("red", "yellow")
    ):
        return {"status": "pending", "score": None}

    return {"status": status, "score": STATUS_SCORES.get(status)}


def _score_value(item: dict, value: Any) -> str:
    """Return green / yellow / red / none for a logged value of a scored item."""
    rule = item.get("rule") or {}
    kind = rule.get("kind")
    try:
        if kind == "time_max":
            wrap = rule.get("wrap_before")
            minutes = time_to_minutes(value, wrap)
            if minutes <= time_to_minutes(rule["green_max"], wrap):
                return "green"
            if minutes <= time_to_minutes(rule["yellow_max"], wrap):
                return "yellow"
            return "red"

        if kind == "time_range":
            minutes = time_to_minutes(value)
            for start, end in rule.get("green", []):
                if time_to_minutes(start) <= minutes <= time_to_minutes(end):
                    return "green"
            for start, end in rule.get("yellow", []):
                if time_to_minutes(start) <= minutes <= time_to_minutes(end):
                    return "yellow"
            return "red"

        if kind == "checklist_count":
            if not isinstance(value, dict) or not value:
                return "none"
            checked = sum(
                1
                for option in item.get("options", [])
                if value.get(option["id"]) is True
            )
            if checked >= rule["green_min"]:
                return "green"
            if checked >= rule["yellow_min"]:
                return "yellow"
            return "red"

        if kind == "bool":
            if value is True:
                return rule.get("true", "green")
            if value is False:
                return rule.get("false", "red")
            return "none"

        if kind == "points_sum":
            if not isinstance(value, dict) or not value:
                return "none"
            meal_ids = {meal["id"] for meal in item.get("meals", [])}
            levels = [
                level
                for meal_id, level in value.items()
                if not meal_ids or meal_id in meal_ids
            ]
            if not levels:
                return "none"
            points = rule.get("level_points", {})
            total = sum(points.get(level, 0) for level in levels)
            if total <= rule["green_max"]:
                return "green"
            if total <= rule["yellow_max"]:
                return "yellow"
            return "red"

        if kind == "choice":
            if not isinstance(value, str):
                return "none"
            if value in rule.get("green", []):
                return "green"
            if value in rule.get("yellow", []):
                return "yellow"
            if value in rule.get("red", []):
                return "red"
            return "none"

        # "unscored" and anything unknown yield no score.
        return "none"
    except (KeyError, TypeError, ValueError):
        # Malformed stored value: treat as no valid value rather than crashing.
        return "none"


def score_day(
    items: list[dict],
    values: dict | None,
    day: str | date_cls,
    *,
    closed: bool = False,
    is_today: bool = False,
    weekend_days: list[str] | set[str] | None = None,
) -> tuple[dict, dict]:
    """Compute per-item scores and the overall score for one day.

    Overall = mean of scores of scored items that have a real status
    (green/yellow/red); ``off``/``inactive``/``none``/``pending`` items are
    excluded. Fewer than 3 real scores -> no numeric score.

    - Closed day: missing scored active items are red and count in the mean.
    - Today (open): overall status is always ``in_progress``; its score is the
      computed mean when available, else null.
    - Weekend days: ``weekend`` overrides (rule/target) and ``"off"`` items
      apply based on the logged date.
    """
    values = values if isinstance(values, dict) else {}
    day_iso = _iso_date(day)
    today_open = is_today and not closed

    scores: dict[str, dict] = {}
    numeric_scores: list[float] = []
    for item in items:
        result = score_item(
            item,
            values.get(item["id"]),
            day_iso,
            closed=closed,
            is_today=is_today,
            weekend_days=weekend_days,
        )
        scores[item["id"]] = result
        if item.get("scored", True) and result["status"] in STATUS_SCORES:
            numeric_scores.append(result["score"])

    if len(numeric_scores) < OVERALL_MIN_ITEMS:
        base: dict = {"status": "none", "score": None}
    else:
        mean = sum(numeric_scores) / len(numeric_scores)
        if mean >= OVERALL_GREEN_MIN:
            status = "green"
        elif mean >= OVERALL_YELLOW_MIN:
            status = "yellow"
        else:
            status = "red"
        base = {"status": status, "score": round(mean, 4)}

    if today_open:
        overall = {"status": "in_progress", "score": base["score"]}
    else:
        overall = base

    return scores, overall
