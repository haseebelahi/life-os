"""Generic, data-driven scoring rules for Life OS.

All thresholds and mappings live in config/items.json; this module only knows
how to interpret each rule ``kind``. Scores are always computed on read, so
editing thresholds in items.json applies retroactively.

Item statuses:
  green (1.0) | yellow (0.5) | red (0.0) | none (no value) | inactive
"""

from __future__ import annotations

import re
from datetime import date as date_cls, timedelta
from typing import Any

STATUS_SCORES: dict[str, float] = {"green": 1.0, "yellow": 0.5, "red": 0.0}

OVERALL_GREEN_MIN = 0.8
OVERALL_YELLOW_MIN = 0.55
OVERALL_MIN_ITEMS = 3

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
WEEKDAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_TYPE_IDS = ("work", "first_half_off", "second_half_off", "off")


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


def effective_day_type(
    day: str | date_cls,
    weekend_days: list[str] | set[str] | None = None,
    explicit_day_type: str | None = None,
) -> str:
    """Effective day type for a date.

    Explicit stored type wins; otherwise the default is ``off`` on configured
    weekend_days and ``work`` on other days. A weekend explicitly set to
    ``work`` is therefore scored with weekday rules.
    """
    if explicit_day_type is not None:
        if explicit_day_type not in DAY_TYPE_IDS:
            raise ValueError(f"unknown day type: {explicit_day_type!r}")
        return explicit_day_type
    return "off" if is_weekend_day(day, weekend_days) else "work"


def _resolve_override(item: dict, day_type: str) -> tuple[bool, dict]:
    """Resolve an item for an effective day type -> (is_off, effective_item).

    Lookup order: ``item.day_types[day_type]`` if present; else if day_type is
    ``off``, the legacy ``item.weekend``; else the plain item.
    """
    day_types = item.get("day_types")
    if isinstance(day_types, dict) and day_type in day_types:
        override = day_types[day_type]
        if override == "off":
            return True, item
        if override == "weekend":
            # Reuse this item's legacy weekend override; no-op if it has none.
            legacy = item.get("weekend")
            if legacy == "off":
                return True, item
            if isinstance(legacy, dict):
                return False, {**item, **legacy}
            return False, item
        if isinstance(override, dict):
            return False, {**item, **override}
        return False, item
    if day_type == "off":
        legacy = item.get("weekend")
        if legacy == "off":
            return True, item
        if isinstance(legacy, dict):
            return False, {**item, **legacy}
    return False, item


def is_off(
    item: dict,
    day: str | date_cls,
    weekend_days=None,
    day_type: str | None = None,
) -> bool:
    """True when the item is not expected on this date for the day type."""
    effective_type = effective_day_type(day, weekend_days, day_type)
    return _resolve_override(item, effective_type)[0]


# --- v2.3 weekly targets -----------------------------------------------------


def weekly_target_of(item: dict) -> int | None:
    """Return the validated weekly target for a bool item, else None."""
    value = item.get("weekly_target")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if 1 <= value <= 6 and item.get("type") == "bool":
        return value
    return None


def week_dates(day: str | date_cls) -> list[str]:
    """The seven ISO dates (Monday..Sunday) of the week containing ``day``."""
    d = date_cls.fromisoformat(_iso_date(day))
    monday = d - timedelta(days=d.weekday())
    return [(monday + timedelta(days=i)).isoformat() for i in range(7)]


def week_bounds(day: str | date_cls) -> tuple[str, str]:
    dates = week_dates(day)
    return dates[0], dates[-1]


def _week_facts(
    target_iso: str,
    d_iso: str,
    values: dict,
    closed: bool,
    day_type: str | None,
    week_context: dict | None,
) -> tuple[dict, bool, str | None]:
    """(values, closed, stored day_type) for a day in the week."""
    if d_iso == target_iso:
        return values, bool(closed), day_type
    entry = (week_context or {}).get(d_iso)
    if not isinstance(entry, dict):
        return {}, False, None
    vals = entry.get("values")
    return (
        vals if isinstance(vals, dict) else {},
        bool(entry.get("closed")),
        entry.get("day_type"),
    )


def _score_weekly_item(
    item: dict,
    target_iso: str,
    values: dict | None,
    *,
    closed: bool = False,
    weekend_days: list[str] | set[str] | None = None,
    day_type: str | None = None,
    week_context: dict | None = None,
) -> tuple[dict, dict]:
    """Score a weekly-target bool item on ``target_iso``.

    Returns ``(result, weekly_info)``:
    - done -> green; miss -> rest while the week's misses up to and including
      the date are <= (7 - target), otherwise red. Open untouched days are not
      misses. Days outside the active range or where the item is off are
      ignored entirely.
    - weekly_info: {"done", "target", "rests_left"} for the week up to and
      including the date (rests_left never negative).
    """
    target = weekly_target_of(item)
    assert target is not None
    values = values if isinstance(values, dict) else {}
    allowed_rest = 7 - target
    done = 0
    misses = 0
    target_state = "none"  # done | miss | open_missing | ignored | other
    for d in week_dates(target_iso):
        if d > target_iso:
            break
        if not is_active(item, d):
            if d == target_iso:
                target_state = "inactive"
            continue
        d_values, d_closed, d_day_type = _week_facts(target_iso, d, values, closed, day_type, week_context)
        eff_type = effective_day_type(d, weekend_days, d_day_type)
        off, _ = _resolve_override(item, eff_type)
        if off:
            if d == target_iso:
                target_state = "off"
            continue
        val = d_values.get(item["id"])
        if val is True:
            done += 1
            if d == target_iso:
                target_state = "done"
        elif val is False or (val is None and d_closed):
            misses += 1
            if d == target_iso:
                target_state = "miss"
        elif d == target_iso:
            target_state = "open_missing"

    info = {
        "done": done,
        "target": target,
        "rests_left": max(0, allowed_rest - misses),
    }
    if target_state == "inactive":
        result = {"status": "inactive", "score": None}
    elif target_state == "off":
        result = {"status": "off", "score": None}
    elif not item.get("scored", True):
        result = {"status": "none", "score": None}
    elif target_state == "done":
        result = {"status": "green", "score": 1.0}
    elif target_state == "miss":
        if misses <= allowed_rest:
            result = {"status": "rest", "score": None}
        else:
            result = {"status": "red", "score": 0.0}
    else:
        result = {"status": "none", "score": None}
    return result, info


def weekly_summary(
    items: list[dict],
    day: str | date_cls,
    values: dict | None,
    *,
    closed: bool = False,
    weekend_days: list[str] | set[str] | None = None,
    day_type: str | None = None,
    week_context: dict | None = None,
) -> dict[str, dict]:
    """Return {item_id: {"done", "target", "rests_left"}} for weekly items."""
    target_iso = _iso_date(day)
    out: dict[str, dict] = {}
    for item in items:
        if weekly_target_of(item) is None:
            continue
        _, info = _score_weekly_item(
            item,
            target_iso,
            values,
            closed=closed,
            weekend_days=weekend_days,
            day_type=day_type,
            week_context=week_context,
        )
        out[item["id"]] = info
    return out


# --- v2.4 checklist day off --------------------------------------------------


def day_off_label(item: dict) -> str | None:
    """Return the configured day_off toggle label for a checklist item, else None."""
    if not isinstance(item, dict) or item.get("type") != "checklist":
        return None
    cfg = item.get("day_off")
    if not isinstance(cfg, dict):
        return None
    label = cfg.get("label")
    if isinstance(label, str) and label.strip():
        return label
    return None


def item_for_day(
    item: dict,
    day: str | date_cls,
    weekend_days=None,
    day_type: str | None = None,
) -> dict:
    """Return the item definition effective on this date/day type.

    Override objects (from ``day_types`` or legacy ``weekend``) are
    shallow-merged over the normal definition (e.g. replaces ``rule`` and/or
    ``target``). ``"weekend"`` overrides reuse the item's legacy ``weekend``
    value; ``"off"`` is reported separately via :func:`is_off`.
    """
    effective_type = effective_day_type(day, weekend_days, day_type)
    return _resolve_override(item, effective_type)[1]


def score_item(
    item: dict,
    value: Any,
    day: str | date_cls,
    *,
    closed: bool = False,
    is_today: bool = False,
    weekend_days: list[str] | set[str] | None = None,
    day_type: str | None = None,
    week_context: dict | None = None,
) -> dict:
    """Score a single item for one day.

    Returns ``{"status": str, "score": float | None}``.

    - ``off`` items (weekend legacy or day_types override): status ``off``
      (score null) regardless of value, closed flag or today rules — like
      ``inactive``, never counted or red.
    - Day-type / weekend object overrides (rule/target) apply on the effective
      day type for the date.
    - Weekly-target bool items (v2.3) use the week's misses up to the date:
      done -> green, miss -> ``rest`` while within the allowed rest days,
      otherwise red. ``week_context`` supplies the other days of that week as
      ``{date: {"values", "closed", "day_type"}}``.
    - Checklist day_off (v2.4): value ``{"day_off": true, ...}`` on an item with
      a ``day_off`` setting is ``rest`` (score null) on open, today and closed
      days, whatever is ticked; the key is ignored on items without the setting.
    - Open day: a missing/None value is ``none`` (never red) — missing != failed.
    - Closed day: every scored, active item with no value (or an empty /
      unusable value) is ``red`` (missed, score 0).
    - Today (open): checklist items whose computed status would be red or
      yellow become ``pending`` (score null) — they may still be completed today.
    """
    if weekly_target_of(item) is not None and item.get("type") == "bool":
        vals = {} if value is None else {item["id"]: value}
        result, _ = _score_weekly_item(
            item,
            _iso_date(day),
            vals,
            closed=closed,
            weekend_days=weekend_days,
            day_type=day_type,
            week_context=week_context,
        )
        return result
    if not is_active(item, day):
        return {"status": "inactive", "score": None}
    effective_type = effective_day_type(day, weekend_days, day_type)
    off, effective = _resolve_override(item, effective_type)
    if off:
        return {"status": "off", "score": None}

    # v2.4: a checklist marked day_off is a rest on open, today and closed
    # days, whatever is ticked. Items without the setting ignore the key.
    if (
        day_off_label(item) is not None
        and isinstance(value, dict)
        and value.get("day_off") is True
    ):
        return {"status": "rest", "score": None}

    # Ignored on checklists without the setting: act as if the reserved key
    # were not present in the stored value.
    if (
        effective.get("type") == "checklist"
        and day_off_label(item) is None
        and isinstance(value, dict)
        and "day_off" in value
    ):
        value = {k: v for k, v in value.items() if k != "day_off"}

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
    day_type: str | None = None,
    week_context: dict | None = None,
) -> tuple[dict, dict]:
    """Compute per-item scores and the overall score for one day.

    Overall = mean of scores of scored items that have a real status
    (green/yellow/red); ``off``/``inactive``/``none``/``pending``/``rest``
    items are excluded. Fewer than 3 real scores -> no numeric score.

    - Closed day: missing scored active items are red and count in the mean.
    - Today (open): overall status is always ``in_progress``; its score is the
      computed mean when available, else null.
    - Day type (v2.1): explicit or default effective type selects item
      overrides; a weekend explicitly set to ``work`` uses weekday rules.
    - Weekly targets (v2.3): ``week_context`` supplies the other days of the
      week (Mon–Sun) so misses before ``day`` count and rest days can be told
      apart from missed ones.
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
            day_type=day_type,
            week_context=week_context,
        )
        scores[item["id"]] = result
        if result["status"] in STATUS_SCORES:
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
