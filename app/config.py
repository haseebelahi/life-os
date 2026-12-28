"""Load item definitions and app config from JSON config files.

Single-user items resolution order:
  1. explicit ``path`` argument (used by tests)
  2. env ``LIFEOS_ITEMS``
  3. ``config/items.json`` if it exists (personal config, not committed)
  4. ``config/items.example.json``

Multi-user (v2): users are loaded from env ``LIFEOS_USERS`` or
``config/users.json`` if it exists. Each user's ``items`` path is resolved
relative to the directory of that users file. With no users file the app runs
in single-user mode exactly like v1.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ITEMS_PATH = PROJECT_ROOT / "config" / "items.json"
EXAMPLE_ITEMS_PATH = PROJECT_ROOT / "config" / "items.example.json"
USERS_PATH = PROJECT_ROOT / "config" / "users.json"
DEFAULT_WEEKEND_DAYS = ["sat", "sun"]
DEFAULT_SHOW_DAY_TYPE = True
WEEKDAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
USER_ID_RE = re.compile(r"^[a-z0-9_-]+$")

# v2.1 day types: fixed ids, built into the backend (same for all users).
DAY_TYPES = [
    {"id": "work", "label": "Working day"},
    {"id": "first_half_off", "label": "First half off"},
    {"id": "second_half_off", "label": "Second half off"},
    {"id": "off", "label": "Day off"},
]
DAY_TYPE_IDS = tuple(day_type["id"] for day_type in DAY_TYPES)
DAY_TYPE_OVERRIDE_STRINGS = ("off", "weekend")


def _validate_item_overrides(item: dict, source: Path) -> None:
    """Validate weekend/day_types overrides at config load time."""
    if not isinstance(item, dict):
        raise ValueError(f"{source}: every item must be an object")
    item_id = item.get("id", "<unknown>")

    weekend = item.get("weekend")
    if weekend is not None:
        if isinstance(weekend, str):
            if weekend != "off":
                raise ValueError(
                    f"{source}: item {item_id!r}: unknown weekend override {weekend!r} "
                    "(expected 'off' or an object)"
                )
        elif not isinstance(weekend, dict):
            raise ValueError(
                f"{source}: item {item_id!r}: weekend must be 'off' or an object"
            )

    day_types = item.get("day_types")
    if day_types is not None:
        if not isinstance(day_types, dict):
            raise ValueError(f"{source}: item {item_id!r}: day_types must be an object")
        for type_id, override in day_types.items():
            if type_id not in DAY_TYPE_IDS:
                raise ValueError(
                    f"{source}: item {item_id!r}: unknown day type {type_id!r} in day_types "
                    f"(known: {', '.join(DAY_TYPE_IDS)})"
                )
            if isinstance(override, str):
                if override not in DAY_TYPE_OVERRIDE_STRINGS:
                    raise ValueError(
                        f"{source}: item {item_id!r}: unknown day_types override "
                        f"{override!r} for {type_id!r} "
                        "(expected 'off', 'weekend', or an object)"
                    )
            elif not isinstance(override, dict):
                raise ValueError(
                    f"{source}: item {item_id!r}: invalid day_types override for "
                    f"{type_id!r} (expected 'off', 'weekend', or an object)"
                )


def _validate_weekly_target(item: dict, source: Path) -> None:
    """Validate optional v2.3 weekly_target on bool items."""
    if not isinstance(item, dict) or "weekly_target" not in item:
        return
    item_id = item.get("id", "<unknown>")
    target = item.get("weekly_target")
    if item.get("type") != "bool":
        raise ValueError(
            f"{source}: item {item_id!r}: weekly_target is only allowed on bool items"
        )
    if isinstance(target, bool) or not isinstance(target, int) or not 1 <= target <= 6:
        raise ValueError(
            f"{source}: item {item_id!r}: weekly_target must be an integer from 1 to 6 "
            f"(got {target!r})"
        )


def _validate_day_off(item: dict, source: Path) -> None:
    """Validate optional v2.4 day_off toggle on checklist items."""
    if not isinstance(item, dict):
        raise ValueError(f"{source}: every item must be an object")
    item_id = item.get("id", "<unknown>")
    item_type = item.get("type")
    if "day_off" in item:
        if item_type != "checklist":
            raise ValueError(
                f"{source}: item {item_id!r}: day_off is only allowed on checklist items"
            )
        cfg = item.get("day_off")
        if not isinstance(cfg, dict) or set(cfg.keys()) != {"label"}:
            raise ValueError(
                f"{source}: item {item_id!r}: day_off must be an object with a single "
                '"label" key'
            )
        label = cfg.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(
                f"{source}: item {item_id!r}: day_off.label must be a non-empty string"
            )
    if item_type == "checklist":
        options = item.get("options")
        if isinstance(options, list):
            for opt in options:
                opt_id = opt.get("id") if isinstance(opt, dict) else opt
                if opt_id == "day_off":
                    raise ValueError(
                        f"{source}: item {item_id!r}: checklist option id 'day_off' is "
                        "reserved for the day_off toggle"
                    )


def resolve_config_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env_path = os.environ.get("LIFEOS_ITEMS")
    if env_path:
        return Path(env_path).expanduser()
    if ITEMS_PATH.exists():
        return ITEMS_PATH
    return EXAMPLE_ITEMS_PATH


def load_config(path: str | Path | None = None) -> dict:
    """Return the active config:

    ``{"items": [...], "weekend_days": [...], "day_types": [...], "show_day_type": bool}``.

    The file is re-read on every call so threshold edits take effect
    immediately (scores are always computed on read anyway).
    """
    source = resolve_config_path(path)
    with source.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        items = data["items"]
        weekend_days = data.get("weekend_days", DEFAULT_WEEKEND_DAYS)
        show_day_type = data.get("show_day_type", DEFAULT_SHOW_DAY_TYPE)
    else:
        items = data
        weekend_days = DEFAULT_WEEKEND_DAYS
        show_day_type = DEFAULT_SHOW_DAY_TYPE
    if not isinstance(items, list):
        raise ValueError(f"{source}: expected a list of items")
    for item in items:
        _validate_item_overrides(item, source)
        _validate_weekly_target(item, source)
        _validate_day_off(item, source)
    if not isinstance(weekend_days, list) or not all(
        isinstance(day, str) and day in WEEKDAY_CODES for day in weekend_days
    ):
        raise ValueError(
            f"{source}: weekend_days must be a list of weekday codes "
            f"({', '.join(WEEKDAY_CODES)})"
        )
    if not isinstance(show_day_type, bool):
        raise ValueError(f"{source}: show_day_type must be a boolean")
    return {
        "items": items,
        "weekend_days": list(weekend_days),
        "day_types": [dict(day_type) for day_type in DAY_TYPES],
        "show_day_type": show_day_type,
    }


def load_items(path: str | Path | None = None) -> list[dict]:
    return load_config(path)["items"]


def load_weekend_days(path: str | Path | None = None) -> list[str]:
    return load_config(path)["weekend_days"]


def item_ids(items: list[dict]) -> set[str]:
    return {item["id"] for item in items}


# --- multi-user config (v2) -------------------------------------------------


def resolve_users_path(path: str | Path | None = None) -> Path | None:
    """Return the users.json path, or None in single-user mode."""
    if path is not None:
        return Path(path).expanduser()
    env_path = os.environ.get("LIFEOS_USERS")
    if env_path:
        return Path(env_path).expanduser()
    if USERS_PATH.exists():
        return USERS_PATH
    return None


def load_users(path: str | Path | None = None) -> list[dict] | None:
    """Return validated users (with resolved items paths), or None if single mode.

    Every user needs a unique lowercase id, a non-empty name and an existing,
    valid items file resolved relative to the users file. Any problem raises a
    clear ValueError (also surfaced at startup).
    """
    source = resolve_users_path(path)
    if source is None:
        return None
    try:
        with source.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise ValueError(f"users config file not found: {source}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"users config {source} is not valid JSON: {exc}") from None

    if not isinstance(data, dict) or not isinstance(data.get("users"), list) or not data["users"]:
        raise ValueError(f'users config {source}: expected a non-empty "users" list')

    users: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(data["users"]):
        if not isinstance(entry, dict):
            raise ValueError(f"users config {source}: user #{index + 1} must be an object")
        user_id = entry.get("id")
        name = entry.get("name")
        items = entry.get("items")
        if not isinstance(user_id, str) or not USER_ID_RE.fullmatch(user_id):
            raise ValueError(
                f"users config {source}: invalid user id {user_id!r} "
                "(expected lowercase [a-z0-9_-]+)"
            )
        if user_id in seen:
            raise ValueError(f"users config {source}: duplicate user id {user_id!r}")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"users config {source}: user {user_id!r} needs a non-empty name")
        if not isinstance(items, str) or not items.strip():
            raise ValueError(f"users config {source}: user {user_id!r} needs an items file")
        items_path = (source.parent / items).resolve()
        if not items_path.is_file():
            raise ValueError(
                f"users config {source}: user {user_id!r} references a missing items file: "
                f"{items_path}"
            )
        try:
            load_config(items_path)
        except Exception as exc:  # noqa: BLE001 - re-raise with user context
            raise ValueError(
                f"users config {source}: user {user_id!r} has an invalid items file "
                f"{items_path}: {exc}"
            ) from exc
        seen.add(user_id)
        users.append(
            {
                "id": user_id,
                "name": name.strip(),
                "items": items,
                "items_path": str(items_path),
            }
        )
    return users
