#!/usr/bin/env python3
"""Seed realistic fake history for a Life OS demo database.

Values are generated from whichever items config is active (``LIFEOS_ITEMS``,
else ``config/items.json`` if present, else ``config/items.example.json``), by
item type and rule — no item ids or labels are hard-coded.

Creates ~75 days of history ending today:
- ~10% of days are not logged at all
- ~85% of logged past days are closed; a few stay open; today is open and
  partially filled so the "in progress" state is visible
- weekends follow weekend overrides/"off" items and are generally looser
- a few days get explicit v2.1 day types with matching values: one working
  Saturday (work_start/work_end expected) and weekdays for first_half_off
  (late wake + ~14:00 work start), second_half_off and off
- bad-night correlation: a late bedtime (past the rule's yellow threshold)
  leads to a later wake, more missed items, higher stress and more points on
  meal_levels items
- items with active_from/active_to only appear inside their active range
- weekend "off" items are mostly absent (occasionally logged optionally)
"""

from __future__ import annotations

import argparse
import math
import os
import random
import sys
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import config, db, scoring  # noqa: E402

TODAY = date.today()

NORMAL_NOTES = [
    "Solid day overall.",
    "Busy at work but kept things moving.",
    "Quiet evening at home.",
    "Took a walk after dinner.",
    "Good focus today.",
]
LATE_NOTES = [
    "Late night — groggy morning.",
    "Stayed up too late again.",
    "Slept late, skipped the morning routine.",
    "Tired most of the day after a late night.",
]


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def round_to_5(minutes: float) -> int:
    return int(round(minutes / 5) * 5)


def fmt_time(minutes: int) -> str:
    """Format minutes (may be negative or > 1440) as 24h HH:MM clock time."""
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _is_bedtime_item(eff: dict) -> bool:
    rule = eff.get("rule") or {}
    return eff.get("type") == "time" and rule.get("kind") == "time_max" and bool(rule.get("wrap_before"))


def _is_wake_item(eff: dict) -> bool:
    text = f"{eff.get('id', '')} {eff.get('label', '')}".lower()
    return "wake" in text


def _scale_kind(eff: dict) -> str:
    text = f"{eff.get('id', '')} {eff.get('label', '')}".lower()
    if "stress" in text:
        return "stress"
    if "energy" in text:
        return "energy"
    if "mood" in text:
        return "mood"
    return "other"


def _option_probability(eff: dict, late: bool, weekend: bool) -> float:
    section = eff.get("section", "day")
    p = 0.78
    if weekend:
        p -= 0.06
    if late:
        p -= 0.38 if section == "morning" else 0.25
    return clamp(p, 0.10, 0.94)


def _bool_probability(eff: dict, late: bool, weekend: bool) -> float:
    section = eff.get("section", "day")
    p = 0.85
    if weekend:
        p -= 0.18
    if late:
        p -= 0.45 if section == "morning" else 0.30
    return clamp(p, 0.08, 0.95)


def _level_weights(n: int, late: bool, weekend: bool) -> list[float]:
    """Weights for levels sorted from lowest to highest points."""
    if n <= 1:
        return [1.0]
    if late:
        top = 0.50
    elif weekend:
        top = 0.25
    else:
        top = 0.16
    if n == 2:
        if late:
            top = 0.70
        elif weekend:
            top = 0.45
        else:
            top = 0.30
        return [1 - top, top]
    rest = 1 - top
    k = n - 1
    denom = sum(range(1, k + 1))
    lower = [rest * (k - i) / denom for i in range(k)]
    return lower + [top]


def _pick_meal_level(rng: random.Random, eff: dict, late: bool, weekend: bool) -> str:
    levels = eff.get("levels") or [
        {"id": "none"},
        {"id": "some"},
        {"id": "heavy"},
    ]
    points = (eff.get("rule") or {}).get("level_points") or {}
    ordered = sorted(levels, key=lambda lv: points.get(lv["id"], 0))
    weights = _level_weights(len(ordered), late, weekend)
    ids = [lv["id"] for lv in ordered]
    return rng.choices(ids, weights=weights, k=1)[0]


def _pick_choice(rng: random.Random, eff: dict, late: bool, weekend: bool) -> str:
    options = eff.get("options") or []
    if not options:
        return ""
    rule = eff.get("rule") or {}
    green = set(rule.get("green") or [])
    yellow = set(rule.get("yellow") or [])
    red = set(rule.get("red") or [])
    k = -0.8 if late else (1.4 if weekend else 0.6)
    weights = []
    for opt in options:
        oid = opt["id"]
        if oid in green:
            desirability = 1.0
        elif oid in yellow:
            desirability = 0.5
        elif oid in red:
            desirability = 0.0
        else:
            desirability = 0.5
        weights.append(math.exp(k * (desirability - 0.5)))
    return rng.choices([opt["id"] for opt in options], weights=weights, k=1)[0]


def _generate_time(rng: random.Random, eff: dict, late: bool, weekend: bool) -> str:
    rule = eff.get("rule") or {}
    kind = rule.get("kind")
    if kind == "time_range":
        green_ranges = rule.get("green") or []
        if green_ranges:
            try:
                start = scoring.parse_time(green_ranges[0][0])
                end = scoring.parse_time(green_ranges[0][1])
                mid = (start + end) / 2
            except (ValueError, TypeError, IndexError):
                mid = 12 * 60
        else:
            mid = 12 * 60
        mean = mid + (25 if late else 0)
        value = clamp(rng.gauss(mean, 28), mid - 90, mid + 120)
        return fmt_time(round_to_5(value))

    if kind == "time_max":
        wrap = rule.get("wrap_before")
        try:
            green = scoring.time_to_minutes(rule["green_max"], wrap)
            yellow = scoring.time_to_minutes(rule["yellow_max"], wrap)
        except (KeyError, ValueError, TypeError):
            green, yellow = 9 * 60, 10 * 60
        if yellow <= green:
            yellow = green + 60
        if _is_wake_item(eff):
            mean = (yellow + 10) if late else (green - 15)
            spread = 18
        else:
            mean = (yellow - 5) if late else (green - 10)
            spread = 18 if late else 15
        value = clamp(rng.gauss(mean, spread), green - 120, yellow + 60)
        return fmt_time(round_to_5(value))

    return fmt_time(round_to_5(rng.gauss(9 * 60, 45)))


def _generate_scale(rng: random.Random, eff: dict, late: bool, weekend: bool) -> int:
    kind = _scale_kind(eff)
    if kind == "stress":
        mean = 3.4 if late else (1.95 if weekend else 2.1)
    elif kind == "energy":
        mean = 2.2 if late else 3.5
    elif kind == "mood":
        mean = 2.4 if late else (3.6 if weekend else 3.35)
    else:
        mean = 3.2 - (0.7 if late else 0) + (0.2 if weekend else 0)
    low = int(eff.get("min", 1))
    high = int(eff.get("max", 5))
    return int(clamp(round(rng.gauss(mean, 0.8)), low, high))


def make_day_values(
    rng: random.Random,
    day: date,
    cfg: dict,
    day_type: str | None = None,
    weekly_plan: dict[str, set[str]] | None = None,
) -> dict:
    """Generate one realistic day's values for the active config + day type."""
    items = cfg["items"]
    weekend_days = cfg["weekend_days"]
    iso = day.isoformat()
    effective_type = scoring.effective_day_type(iso, weekend_days, day_type)
    # Looser day-level heuristics for days off and half days (not a working day).
    weekend = effective_type in ("off", "first_half_off")

    active = [it for it in items if scoring.is_active(it, iso)]
    off_ids = {
        it["id"]
        for it in active
        if scoring.is_off(it, iso, weekend_days, day_type=day_type)
    }
    effective = {
        it["id"]: scoring.item_for_day(it, iso, weekend_days, day_type=day_type)
        for it in active
    }

    values: dict = {}

    # --- Sleep item first: it defines whether this was a "late" night. --------
    sleep_item = next(
        (
            it
            for it in active
            if it["id"] not in off_ids and _is_bedtime_item(effective[it["id"]])
        ),
        None,
    )
    late = False
    if sleep_item is not None:
        eff = effective[sleep_item["id"]]
        rule = eff.get("rule") or {}
        wrap = rule.get("wrap_before")
        try:
            green = scoring.time_to_minutes(rule["green_max"], wrap)
            yellow = scoring.time_to_minutes(rule["yellow_max"], wrap)
        except (KeyError, ValueError, TypeError):
            green, yellow = 23 * 60, 24 * 60
        if yellow <= green:
            yellow = green + 60
        mean = green + 15 + (25 if weekend else 0)
        spread = 55 if weekend else 48
        value = round_to_5(clamp(rng.gauss(mean, spread), green - 120, yellow + 75))
        late = value > yellow
        values[sleep_item["id"]] = fmt_time(value)
    else:
        late = rng.random() < (0.30 if weekend else 0.10)

    weekend_factor = weekend

    # --- Everything else, by type/rule ---------------------------------------
    for item in active:
        item_id = item["id"]
        if sleep_item is not None and item_id == sleep_item["id"]:
            continue
        eff = effective[item_id]
        off = item_id in off_ids

        # Weekend "off" items are mostly absent; occasionally logged optionally.
        if off and rng.random() >= 0.12:
            continue

        item_type = eff.get("type")
        if item_type == "time":
            values[item_id] = _generate_time(rng, eff, late, weekend)
        elif item_type == "bool":
            if scoring.weekly_target_of(item) is not None and weekly_plan is not None:
                # Weekly-target bools follow the per-week plan (done days vs
                # explicit rest/miss days) rather than daily coin flips.
                values[item_id] = iso in weekly_plan.get(item_id, set())
            else:
                values[item_id] = rng.random() < _bool_probability(eff, late, weekend)
        elif item_type == "checklist":
            p = _option_probability(eff, late, weekend)
            options = eff.get("options") or []
            checklist = {opt["id"]: rng.random() < p for opt in options}
            # Occasionally use the per-checklist day-off toggle (keeping
            # whatever ticks were generated) so demo history includes rests.
            if scoring.day_off_label(item) is not None and rng.random() < 0.07:
                checklist["day_off"] = True
            values[item_id] = checklist
        elif item_type == "meal_levels":
            meals = eff.get("meals") or []
            values[item_id] = {
                meal["id"]: _pick_meal_level(rng, eff, late, weekend_factor)
                for meal in meals
            }
        elif item_type == "choice":
            choice = _pick_choice(rng, eff, late, weekend)
            if choice:
                values[item_id] = choice
        elif item_type == "scale":
            values[item_id] = _generate_scale(rng, eff, late, weekend)
        elif item_type == "text":
            if rng.random() < (0.40 if late else 0.25):
                values[item_id] = rng.choice(LATE_NOTES if late else NORMAL_NOTES)

    return values


def today_partial_values(rng: random.Random, day: date, cfg: dict) -> dict:
    """Partial, still-open "today": morning items + one partially ticked checklist."""
    full = make_day_values(rng, day, cfg)
    iso = day.isoformat()
    weekend_days = cfg["weekend_days"]
    items = cfg["items"]

    morning_ids = [
        it["id"]
        for it in items
        if it.get("section") == "morning" and scoring.is_active(it, iso)
    ]
    values = {key: full[key] for key in morning_ids if key in full}

    # Tick part of the first later-section checklist item (e.g. 3 of 5, 2 of 4)
    # so a pending checklist item is visible today.
    for item in items:
        if item.get("type") != "checklist":
            continue
        if item["id"] in values or not scoring.is_active(item, iso):
            continue
        if scoring.is_off(item, iso, weekend_days):
            continue
        options = item.get("options") or []
        if not options:
            continue
        count = len(options)
        ticked = max(1, min(count - 1, round(count * 0.6))) if count > 1 else count
        values[item["id"]] = {
            opt["id"]: i < ticked for i, opt in enumerate(options)
        }
        break

    return values


def _pick_explicit_day_types(start: date, end: date) -> dict[date, str]:
    """Pick a few demo days strictly before today with explicit day types.

    Includes one working Saturday and one weekday each for first_half_off,
    second_half_off and off (when those weekdays are in the seeded range).
    """
    candidates = [start + timedelta(days=i) for i in range((end - start).days)]
    chosen: dict[date, str] = {}
    saturdays = [d for d in candidates if d.weekday() == 5]
    weekdays = [d for d in candidates if d.weekday() < 5]
    if saturdays:
        chosen[saturdays[-1]] = "work"
    for type_id in ("first_half_off", "second_half_off", "off"):
        free = [d for d in reversed(weekdays) if d not in chosen]
        if free:
            chosen[free[0]] = type_id
    return chosen


def _plan_weekly_target_values(
    rng: random.Random,
    cfg: dict,
    start: date,
    end: date,
    explicit_types: dict[date, str],
    skip_dates: set[date],
) -> dict[str, set[str]]:
    """Pick which dates each weekly-target bool item is done.

    Full/partial weeks in the seeded range aim for the item's weekly target
    most weeks (leaving the remaining days as explicit rest/miss days), with
    an occasional week one short so missed weeks show up too. Off/inactive
    days and days not logged never consume a done slot.
    """
    weekly_items = [
        it
        for it in cfg["items"]
        if it.get("type") == "bool" and scoring.weekly_target_of(it) is not None
    ]
    if not weekly_items:
        return {}

    weekend_days = cfg["weekend_days"]
    candidates = [
        start + timedelta(days=i)
        for i in range(max(0, (end - start).days))
        if start + timedelta(days=i) not in skip_dates
    ]
    weeks: dict[str, list[date]] = {}
    for day in candidates:
        monday, _ = scoring.week_bounds(day.isoformat())
        weeks.setdefault(monday, []).append(day)

    plan: dict[str, set[str]] = {it["id"]: set() for it in weekly_items}
    for item in weekly_items:
        target = scoring.weekly_target_of(item)
        item_id = item["id"]
        for monday in sorted(weeks):
            eligible = [
                day
                for day in weeks[monday]
                if scoring.is_active(item, day.isoformat())
                and not scoring.is_off(
                    item,
                    day.isoformat(),
                    weekend_days,
                    explicit_types.get(day),
                )
            ]
            if not eligible:
                continue
            desired = target
            if len(eligible) >= target and rng.random() < 0.15:
                desired = target - 1  # occasional week one short -> a red miss
            desired = min(desired, len(eligible))
            for day in rng.sample(eligible, desired):
                plan[item_id].add(day.isoformat())
    return plan


def seed_user(user_id: str, cfg: dict, days: int, end: date, seed_value: int) -> dict[str, int]:
    """Replace one user's days in the demo DB using that user's items config."""
    db.clear_days(user_id)
    rng = random.Random(seed_value)
    skip_rng = random.Random(seed_value + 2000)
    closed_rng = random.Random(seed_value + 1000)
    start = end - timedelta(days=days - 1)
    explicit_types = _pick_explicit_day_types(start, end)
    skip_dates = {
        start + timedelta(days=i)
        for i in range(max(0, (end - start).days))
        if explicit_types.get(start + timedelta(days=i)) is None
        and skip_rng.random() < 0.10
    }
    weekly_plan = _plan_weekly_target_values(
        random.Random(seed_value + 3000),
        cfg,
        start,
        end,
        explicit_types,
        skip_dates,
    )
    stats = {"logged": 0, "skipped": 0, "closed": 0, "open_past": 0}

    current = start
    while current <= end:
        iso = current.isoformat()
        explicit_type = explicit_types.get(current)
        if current == end:
            # Today stays open and partially filled so "in progress" is visible.
            db.save_day(
                iso, today_partial_values(rng, current, cfg), closed=False, user_id=user_id
            )
            stats["logged"] += 1
        else:
            if current in skip_dates:
                # ~10% not logged (days with an explicit type are always logged).
                stats["skipped"] += 1
            else:
                values = make_day_values(
                    rng,
                    current,
                    cfg,
                    day_type=explicit_type,
                    weekly_plan=weekly_plan or None,
                )
                # ~85% of logged past days are closed (night check-in); the rest stay open.
                closed = closed_rng.random() < 0.85
                if explicit_type is not None:
                    db.save_day(
                        iso,
                        values,
                        closed=closed,
                        day_type=explicit_type,
                        user_id=user_id,
                    )
                else:
                    db.save_day(iso, values, closed=closed, user_id=user_id)
                stats["logged"] += 1
                if closed:
                    stats["closed"] += 1
                else:
                    stats["open_past"] += 1
        current += timedelta(days=1)

    return stats


def seed(
    db_arg: str,
    days: int,
    end: date,
    seed_value: int,
    user_id: str | None = None,
) -> list[tuple[str, dict[str, int]]]:
    """Seed the demo DB.

    Multi-user mode (users.json present): seeds every configured user from their
    own items file, or only ``user_id`` when given, replacing only those users'
    rows. Single-user mode: seeds ``user_id`` or implicit "default" using the
    normal items config resolution.
    """
    os.environ["LIFEOS_DB"] = db_arg
    users = config.load_users()
    if users is not None and user_id is not None:
        if user_id not in {u["id"] for u in users}:
            known = ", ".join(u["id"] for u in users)
            raise SystemExit(f"error: unknown user id {user_id!r} (configured users: {known})")
    if users is None and user_id is not None and not config.USER_ID_RE.fullmatch(user_id):
        raise SystemExit(
            f"error: invalid user id {user_id!r} (expected lowercase [a-z0-9_-]+)"
        )
    db.init_db()

    results: list[tuple[str, dict[str, int]]] = []
    if users is not None:
        for index, user in enumerate(users):
            if user_id is not None and user["id"] != user_id:
                continue
            cfg = config.load_config(user["items_path"])
            stats = seed_user(user["id"], cfg, days, end, seed_value + index * 1000)
            results.append((user["id"], stats))
    else:
        target_user = user_id or db.DEFAULT_USER_ID
        cfg = config.load_config()
        stats = seed_user(target_user, cfg, days, end, seed_value)
        results.append((target_user, stats))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed fake Life OS demo data")
    parser.add_argument("--db", default="data/demo.db", help="SQLite DB path")
    parser.add_argument("--days", type=int, default=75, help="Number of days ending today")
    parser.add_argument("--end", default=TODAY.isoformat(), help="Last date (YYYY-MM-DD), default today")
    parser.add_argument("--seed", type=int, default=15, help="Random seed")
    parser.add_argument(
        "--user",
        default=None,
        help="Seed only this user id (single-user mode tags rows with this id)",
    )
    args = parser.parse_args()

    end = date.fromisoformat(args.end)
    results = seed(args.db, args.days, end, args.seed, user_id=args.user)
    start = end - timedelta(days=args.days - 1)
    for target_user, stats in results:
        print(
            f"Seeded {stats['logged']} logged days ({stats['skipped']} not logged; "
            f"{stats['closed']} past closed, {stats['open_past']} past open; today open) "
            f"from {start.isoformat()} to {end.isoformat()} into {args.db} for user {target_user}"
        )


if __name__ == "__main__":
    main()
