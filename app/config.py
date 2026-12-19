"""Load item definitions and app config from a JSON config file.

Resolution order:
  1. explicit ``path`` argument (used by tests)
  2. env ``LIFEOS_ITEMS``
  3. ``config/items.json`` if it exists (personal config, not committed)
  4. ``config/items.example.json``
"""

from __future__ import annotations

import json
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ITEMS_PATH = PROJECT_ROOT / "config" / "items.json"
EXAMPLE_ITEMS_PATH = PROJECT_ROOT / "config" / "items.example.json"
DEFAULT_WEEKEND_DAYS = ["sat", "sun"]
WEEKDAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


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
    """Return {"items": [...], "weekend_days": [...]} from the active config.

    The file is re-read on every call so threshold edits take effect
    immediately (scores are always computed on read anyway).
    """
    source = resolve_config_path(path)
    with source.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        items = data["items"]
        weekend_days = data.get("weekend_days", DEFAULT_WEEKEND_DAYS)
    else:
        items = data
        weekend_days = DEFAULT_WEEKEND_DAYS
    if not isinstance(items, list):
        raise ValueError(f"{source}: expected a list of items")
    if not isinstance(weekend_days, list) or not all(
        isinstance(day, str) and day in WEEKDAY_CODES for day in weekend_days
    ):
        raise ValueError(
            f"{source}: weekend_days must be a list of weekday codes "
            f"({', '.join(WEEKDAY_CODES)})"
        )
    return {"items": items, "weekend_days": list(weekend_days)}


def load_items(path: str | Path | None = None) -> list[dict]:
    return load_config(path)["items"]


def load_weekend_days(path: str | Path | None = None) -> list[str]:
    return load_config(path)["weekend_days"]


def item_ids(items: list[dict]) -> set[str]:
    return {item["id"] for item in items}
