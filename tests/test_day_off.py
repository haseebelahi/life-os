"""v2.4 checklist day-off toggle: config validation, scoring, API, multi-user."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, scoring
from app import main as main_module
from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_ITEMS = PROJECT_ROOT / "config" / "items.example.json"

CONFIG = config.load_config(EXAMPLE_ITEMS)
ITEMS = CONFIG["items"]
WEEKEND_DAYS = CONFIG["weekend_days"]
BY_ID = {item["id"]: item for item in ITEMS}

DAY = "2026-12-21"  # Monday, physio active
OPEN_PAST = "2026-12-18"  # Friday, active
CLOSED_DAY = "2026-12-23"  # Wednesday
BEFORE_ACTIVE = "2026-11-19"
FIXED_TODAY = "2030-01-01"


def score(item_id: str, value, day: str = DAY):
    return scoring.score_item(BY_ID[item_id], value, day, weekend_days=WEEKEND_DAYS)


def score_closed(item_id: str, value, day: str = DAY):
    return scoring.score_item(
        BY_ID[item_id], value, day, closed=True, weekend_days=WEEKEND_DAYS
    )


def score_today(item_id: str, value, day: str = DAY):
    return scoring.score_item(
        BY_ID[item_id], value, day, is_today=True, weekend_days=WEEKEND_DAYS
    )


def _write_items(path: Path, items: list[dict]) -> Path:
    path.write_text(
        json.dumps({"weekend_days": ["sat", "sun"], "items": items}),
        encoding="utf-8",
    )
    return path


def _checklist(item_id: str = "tasks", **extra) -> dict:
    item = {
        "id": item_id,
        "label": "Tasks",
        "section": "day",
        "type": "checklist",
        "options": [
            {"id": "one", "label": "One"},
            {"id": "two", "label": "Two"},
        ],
        "rule": {"kind": "checklist_count", "green_min": 2, "yellow_min": 1},
        "day_off": {"label": "Day off"},
    }
    item.update(extra)
    return item


# --- example config ---------------------------------------------------------


def test_example_physio_has_day_off_setting():
    physio = BY_ID["physio"]
    assert physio["day_off"] == {"label": "Day off"}
    assert scoring.day_off_label(physio) == "Day off"
    assert scoring.day_off_label(BY_ID["water"]) is None


# --- config validation ------------------------------------------------------


@pytest.mark.parametrize("label", ["Day off", "Rest", "Paused"])
def test_day_off_valid_config_accepts_nonempty_label(tmp_path, label):
    path = _write_items(
        tmp_path / "items.json",
        [_checklist(day_off={"label": label})],
    )
    cfg = config.load_config(path)
    assert cfg["items"][0]["day_off"] == {"label": label}


@pytest.mark.parametrize(
    "bad",
    [
        "off",
        "Day off",
        True,
        False,
        None,
        1,
        [],
        {},
        {"label": ""},
        {"label": "   "},
        {"label": 5},
        {"label": None},
        {"label": ["Day off"]},
        {"label": "Day off", "extra": 1},
    ],
)
def test_day_off_invalid_shapes_raise_config_error(tmp_path, bad):
    path = _write_items(
        tmp_path / "items.json",
        [_checklist(day_off=bad)],
    )
    with pytest.raises(ValueError, match="day_off"):
        config.load_config(path)


@pytest.mark.parametrize(
    "item",
    [
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "bool",
            "rule": {"kind": "bool"},
            "day_off": {"label": "Day off"},
        },
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "time",
            "rule": {"kind": "time_max", "green_max": "09:00", "yellow_max": "10:00"},
            "day_off": {"label": "Day off"},
        },
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "meal_levels",
            "rule": {"kind": "points_sum"},
            "day_off": {"label": "Day off"},
        },
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "choice",
            "options": [{"id": "yes", "label": "Yes"}],
            "rule": {"kind": "choice"},
            "day_off": {"label": "Day off"},
        },
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "scale",
            "rule": {"kind": "unscored"},
            "day_off": {"label": "Day off"},
        },
        {
            "id": "x",
            "label": "X",
            "section": "day",
            "type": "text",
            "rule": {"kind": "unscored"},
            "day_off": {"label": "Day off"},
        },
    ],
)
def test_day_off_on_non_checklist_raises(tmp_path, item):
    path = _write_items(tmp_path / "items.json", [item])
    with pytest.raises(ValueError, match="day_off"):
        config.load_config(path)


def test_day_off_option_id_is_reserved(tmp_path):
    item = _checklist()
    item["options"] = [
        {"id": "one", "label": "One"},
        {"id": "day_off", "label": "Day off"},
    ]
    path = _write_items(tmp_path / "items.json", [item])
    with pytest.raises(ValueError, match="day_off"):
        config.load_config(path)

    # Reserved even when the item does not configure the toggle.
    plain = {
        "id": "tasks",
        "label": "Tasks",
        "section": "day",
        "type": "checklist",
        "options": [
            {"id": "one", "label": "One"},
            {"id": "day_off", "label": "Day off"},
        ],
        "rule": {"kind": "checklist_count", "green_min": 1, "yellow_min": 1},
    }
    path2 = _write_items(tmp_path / "items2.json", [plain])
    with pytest.raises(ValueError, match="day_off"):
        config.load_config(path2)


# --- scoring ----------------------------------------------------------------


@pytest.mark.parametrize(
    "ticks",
    [
        {},
        {"stretch": True},
        {"stretch": True, "strengthen": True},
        {"stretch": False, "strengthen": False},
    ],
)
def test_day_off_is_rest_on_open_today_and_closed_days_whatever_ticked(ticks):
    value = {"day_off": True, **ticks}
    assert score("physio", value, DAY) == {"status": "rest", "score": None}
    assert score_today("physio", value, DAY) == {"status": "rest", "score": None}
    assert score_closed("physio", value, DAY) == {"status": "rest", "score": None}
    # Inactive still wins before the day-off check.
    assert score("physio", value, BEFORE_ACTIVE) == {
        "status": "inactive",
        "score": None,
    }


def test_day_off_excluded_from_overall():
    items = [
        {
            "id": name,
            "label": name,
            "section": "day",
            "type": "bool",
            "rule": {"kind": "bool", "true": "green", "false": "red"},
        }
        for name in ("a", "b", "c")
    ] + [_checklist()]
    values = {"a": True, "b": True, "c": True, "tasks": {"day_off": True, "one": True}}
    scores, overall = scoring.score_day(items, values, DAY)
    assert scores["tasks"] == {"status": "rest", "score": None}
    # Three greens only; rest would otherwise drag the mean from 1.0 to 0.75.
    assert overall == {"status": "green", "score": 1.0}

    # Excluded from the three-score minimum too.
    scores2, overall2 = scoring.score_day(
        items, {"a": True, "b": True, "tasks": {"day_off": True}}, DAY
    )
    assert scores2["tasks"] == {"status": "rest", "score": None}
    assert overall2 == {"status": "none", "score": None}

    # Same on a closed day: day_off stays rest and is not counted.
    scores3, overall3 = scoring.score_day(
        items,
        {"a": True, "b": True, "c": True, "tasks": {"day_off": True}},
        DAY,
        closed=True,
    )
    assert scores3["tasks"] == {"status": "rest", "score": None}
    assert overall3 == {"status": "green", "score": 1.0}


def test_day_off_key_is_ignored_without_setting():
    # water has no day_off setting; the extra key must not create a rest.
    partial = {"day_off": True, "glass_1": True, "glass_2": True, "glass_3": True}
    assert score("water", partial, DAY) == {"status": "yellow", "score": 0.5}
    full = {
        "day_off": True,
        "glass_1": True,
        "glass_2": True,
        "glass_3": True,
        "glass_4": True,
    }
    assert score("water", full, DAY) == {"status": "green", "score": 1.0}
    # With only the reserved key, ignoring it means the same as an empty value.
    assert score("water", {"day_off": True}, DAY) == {
        "status": "none",
        "score": None,
    }
    assert score("water", {"day_off": False}, DAY) == {
        "status": "none",
        "score": None,
    }
    assert score_today("water", {"day_off": True}, DAY) == {
        "status": "none",
        "score": None,
    }
    assert score_closed("water", {"day_off": True}, DAY) == {
        "status": "red",
        "score": 0.0,
    }


def test_turning_day_off_off_restores_normal_scoring():
    # Off again (key false or key removed) with one tick -> normal yellow.
    assert score("physio", {"day_off": False, "stretch": True}, DAY) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert score("physio", {"stretch": True}, DAY) == {
        "status": "yellow",
        "score": 0.5,
    }
    both = {"stretch": True, "strengthen": True}
    assert score("physio", {"day_off": False, **both}, DAY) == {
        "status": "green",
        "score": 1.0,
    }
    assert score("physio", both, DAY) == {"status": "green", "score": 1.0}
    # Visible force-off object with no ticks: normal red/pending/closed-red.
    assert score("physio", {"day_off": False}, DAY) == {
        "status": "red",
        "score": 0.0,
    }
    assert score_today("physio", {"day_off": False}, DAY) == {
        "status": "pending",
        "score": None,
    }
    assert score_closed("physio", {"day_off": False}, DAY) == {
        "status": "red",
        "score": 0.0,
    }


@pytest.mark.parametrize("value", [{"day_off": False}, {}, None])
def test_only_off_false_or_empty_on_closed_day_is_red(value):
    assert score_closed("physio", value, DAY) == {"status": "red", "score": 0.0}


def test_plain_checklists_without_setting_unchanged():
    # Existing checklist scoring modes on water (no day_off setting).
    assert score("water", None, DAY) == {"status": "none", "score": None}
    assert score("water", {}, DAY) == {"status": "none", "score": None}
    assert score("water", {"glass_1": True, "glass_2": True}, DAY) == {
        "status": "red",
        "score": 0.0,
    }
    assert score_today("water", {"glass_1": True, "glass_2": True}, DAY) == {
        "status": "pending",
        "score": None,
    }
    assert score_today("water", {}, DAY) == {"status": "none", "score": None}
    assert score_closed("water", None, DAY) == {"status": "red", "score": 0.0}
    assert score_closed("water", {}, DAY) == {"status": "red", "score": 0.0}
    assert score_closed("water", {"glass_1": True}, DAY) == {
        "status": "red",
        "score": 0.0,
    }


def test_day_off_value_for_one_date_does_not_affect_other_dates():
    # A value carrying day_off applies only to the date it is scored for.
    assert score("physio", {"day_off": True}, DAY) == {
        "status": "rest",
        "score": None,
    }
    assert score("physio", {"stretch": True}, "2026-12-22") == {
        "status": "yellow",
        "score": 0.5,
    }
    assert score("physio", None, "2026-12-22") == {"status": "none", "score": None}


# --- API: day and range agree ------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEOS_ITEMS", str(EXAMPLE_ITEMS))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "day-off.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        yield c


def test_api_day_and_range_agree_for_day_off(client):
    # Open past day: day_off with some ticks -> rest, excluded from overall.
    client.put(
        f"/api/day/{OPEN_PAST}",
        json={
            "values": {
                "wake": "07:00",
                "vitamins": True,
                "physio": {"day_off": True, "stretch": True},
            }
        },
    )
    # Closed day with day_off and all ticks -> rest, not red.
    client.put(
        f"/api/day/{DAY}",
        json={
            "closed": True,
            "values": {
                "physio": {"day_off": True, "stretch": True, "strengthen": True}
            },
        },
    )
    # Closed day with only day_off true (no ticks) -> rest.
    client.put(
        f"/api/day/{CLOSED_DAY}",
        json={"closed": True, "values": {"physio": {"day_off": True}}},
    )
    # Closed days with only day_off false or {} -> red.
    client.put(
        "/api/day/2026-12-24",
        json={"closed": True, "values": {"physio": {"day_off": False}}},
    )
    client.put(
        "/api/day/2026-12-25",
        json={"closed": True, "values": {"physio": {}}},
    )

    day_open = client.get(f"/api/day/{OPEN_PAST}").json()
    assert day_open["scores"]["physio"] == {"status": "rest", "score": None}
    assert day_open["values"]["physio"] == {"day_off": True, "stretch": True}
    # wake + vitamins are only two numeric scores; physio rest is excluded.
    assert day_open["overall"] == {"status": "none", "score": None}
    # PUT response stores/scores the same shape.
    put_resp = client.put(
        f"/api/day/{OPEN_PAST}",
        json={"values": {"physio": {"day_off": True, "stretch": True}}},
    ).json()
    assert put_resp["scores"]["physio"] == {"status": "rest", "score": None}

    day_all = client.get(f"/api/day/{DAY}").json()
    assert day_all["scores"]["physio"] == {"status": "rest", "score": None}
    assert day_all["values"]["physio"] == {
        "day_off": True,
        "stretch": True,
        "strengthen": True,
    }
    day_rest = client.get(f"/api/day/{CLOSED_DAY}").json()
    assert day_rest["scores"]["physio"] == {"status": "rest", "score": None}
    day_false = client.get("/api/day/2026-12-24").json()
    assert day_false["scores"]["physio"] == {"status": "red", "score": 0.0}
    day_empty = client.get("/api/day/2026-12-25").json()
    assert day_empty["scores"]["physio"] == {"status": "red", "score": 0.0}

    # Range endpoint must agree with the day endpoint for every date.
    dates = [
        OPEN_PAST,
        "2026-12-19",
        "2026-12-20",
        DAY,
        "2026-12-24",
        "2026-12-25",
        CLOSED_DAY,
    ]
    start, end = min(dates), max(dates)
    range_days = {
        d["date"]: d for d in client.get(f"/api/range?from={start}&to={end}").json()["days"]
    }
    for iso in dates:
        day = client.get(f"/api/day/{iso}").json()
        row = range_days[iso]
        assert row["scores"] == day["scores"], iso
        assert row["overall"] == day["overall"], iso
        assert row["values"] == day["values"], iso
        assert row["closed"] == day["closed"], iso


def test_api_today_open_day_off_is_rest_not_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEOS_ITEMS", str(EXAMPLE_ITEMS))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "today-day-off.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: DAY)
    with TestClient(app) as c:
        body = c.put(
            f"/api/day/{DAY}",
            json={"values": {"physio": {"day_off": True, "stretch": True}}},
        ).json()
        assert body["scores"]["physio"] == {"status": "rest", "score": None}
        assert body["overall"]["status"] == "in_progress"
        # No numeric score yet: rest excluded and only one value.
        assert body["overall"]["score"] is None

        range_row = c.get(f"/api/range?from={DAY}&to={DAY}").json()["days"][0]
        assert range_row["scores"] == body["scores"]
        assert range_row["overall"] == body["overall"]

        # Closing today still keeps day_off rest.
        closed = c.put(f"/api/day/{DAY}", json={"closed": True}).json()
        assert closed["scores"]["physio"] == {"status": "rest", "score": None}
        assert closed["overall"]["status"] != "in_progress"


# --- per-user isolation -----------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_day_off_per_user_isolation(tmp_path, monkeypatch):
    items_path = _write_items(tmp_path / "items.json", [_checklist()])
    users_path = tmp_path / "users.json"
    users_path.write_text(
        json.dumps(
            {
                "users": [
                    {"id": "alex", "name": "Alex", "items": "items.json"},
                    {"id": "sam", "name": "Sam", "items": "items.json"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "multi-day-off.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)

    with TestClient(app) as c:
        alex = c.post(
            "/api/session", json={"user_id": "alex", "pin": "1234"}
        ).json()["token"]
        sam = c.post(
            "/api/session", json={"user_id": "sam", "pin": "2468"}
        ).json()["token"]
        ah = _auth(alex)
        sh = _auth(sam)

        # Alex marks day off on DAY.
        alex_day = c.put(
            f"/api/day/{DAY}",
            json={"values": {"tasks": {"day_off": True, "one": True}}},
            headers=ah,
        ).json()
        assert alex_day["scores"]["tasks"] == {"status": "rest", "score": None}
        assert alex_day["values"]["tasks"] == {"day_off": True, "one": True}

        # Sam's DAY is untouched: not rest, not logged.
        sam_day = c.get(f"/api/day/{DAY}", headers=sh).json()
        assert sam_day["values"] == {}
        assert sam_day["scores"]["tasks"] == {"status": "none", "score": None}

        # Sam's own day_off on another date does not touch Alex.
        sam_other = c.put(
            f"/api/day/2026-12-22",
            json={"values": {"tasks": {"day_off": True, "two": True}}},
            headers=sh,
        ).json()
        assert sam_other["scores"]["tasks"] == {"status": "rest", "score": None}
        alex_other = c.get("/api/day/2026-12-22", headers=ah).json()
        assert alex_other["values"] == {}
        assert alex_other["scores"]["tasks"] == {"status": "none", "score": None}

        # Sam's non-off value is unaffected by Alex's day off on the same week/date.
        c.put(
            f"/api/day/{DAY}",
            json={"values": {"tasks": {"one": True, "two": True}}},
            headers=sh,
        )
        assert c.get(f"/api/day/{DAY}", headers=ah).json()["scores"]["tasks"] == {
            "status": "rest",
            "score": None,
        }
        sam_day2 = c.get(f"/api/day/{DAY}", headers=sh).json()
        assert sam_day2["scores"]["tasks"] == {"status": "green", "score": 1.0}
        assert sam_day2["values"]["tasks"] == {"one": True, "two": True}

        # Range is isolated per user as well.
        alex_range = c.get(
            f"/api/range?from={DAY}&to=2026-12-22", headers=ah
        ).json()["days"]
        sam_range = c.get(
            f"/api/range?from={DAY}&to=2026-12-22", headers=sh
        ).json()["days"]
        assert alex_range[0]["scores"]["tasks"] == {"status": "rest", "score": None}
        assert alex_range[1]["values"] == {}
        assert sam_range[0]["scores"]["tasks"] == {"status": "green", "score": 1.0}
        assert sam_range[1]["scores"]["tasks"] == {"status": "rest", "score": None}


def test_seed_demo_uses_day_off_toggle_occasionally(tmp_path):
    db_path = tmp_path / "seed-day-off.db"
    env = dict(os.environ)
    env.pop("LIFEOS_USERS", None)
    env["LIFEOS_ITEMS"] = str(EXAMPLE_ITEMS)
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_demo.py"),
            "--db",
            str(db_path),
            "--days",
            "75",
            "--end",
            "2026-12-29",
            "--seed",
            "15",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT values_json FROM days WHERE user_id = 'default'"
        ).fetchall()
    finally:
        conn.close()
    physio_values = [
        json.loads(raw).get("physio")
        for (raw,) in rows
        if isinstance(json.loads(raw).get("physio"), dict)
    ]
    day_off_rows = [v for v in physio_values if v.get("day_off") is True]
    assert day_off_rows, "seed_demo should occasionally mark the checklist day off"
    assert all("stretch" in v or "strengthen" in v for v in day_off_rows)
