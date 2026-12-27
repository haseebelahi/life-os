"""v2.1 day types: effective defaults, overrides, storage/API, migration, seed."""

import json
import os
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, db, scoring
from app import main as main_module
from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_ITEMS = PROJECT_ROOT / "config" / "items.example.json"

MONDAY = "2026-12-21"
TUESDAY = "2026-12-22"
WEDNESDAY = "2026-12-16"
FRIDAY = "2026-12-18"
SATURDAY = "2026-12-19"
SUNDAY = "2026-12-20"
FIXED_TODAY = "2030-01-01"

EXPECTED_DAY_TYPES = [
    {"id": "work", "label": "Working day"},
    {"id": "first_half_off", "label": "First half off"},
    {"id": "second_half_off", "label": "Second half off"},
    {"id": "off", "label": "Day off"},
]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "daytypes.db"))
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "no-users.json")
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        yield c


def _example_cfg():
    return config.load_config(EXAMPLE_ITEMS)


def _write_modified_example(tmp_path: Path) -> Path:
    """Example config but with the private-style weekend wake limits (11:30/12:30)."""
    data = json.loads(EXAMPLE_ITEMS.read_text(encoding="utf-8"))
    for item in data["items"]:
        if item["id"] == "wake":
            item["weekend"] = {
                "target": "11:30",
                "rule": {
                    "kind": "time_max",
                    "green_max": "11:30",
                    "yellow_max": "12:30",
                },
            }
    path = tmp_path / "items-realish.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _minimal_items(path: Path, items: list[dict]) -> Path:
    path.write_text(
        json.dumps({"weekend_days": ["sat", "sun"], "items": items}),
        encoding="utf-8",
    )
    return path


def _bool_item(item_id: str = "x", **extra) -> dict:
    return {
        "id": item_id,
        "label": item_id.title(),
        "section": "day",
        "type": "bool",
        "rule": {"kind": "bool", "true": "green", "false": "red"},
        **extra,
    }


# --- config / defaults -------------------------------------------------------


def test_show_day_type_false_does_not_change_scoring(client, tmp_path, monkeypatch):
    """show_day_type is a display flag only: weekend scoring/targets stay active."""
    data = json.loads(EXAMPLE_ITEMS.read_text(encoding="utf-8"))
    data["show_day_type"] = False
    path = tmp_path / "items-no-daytype.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("LIFEOS_ITEMS", str(path))

    cfg = client.get("/api/config").json()
    assert cfg["show_day_type"] is False

    saturday = "2030-01-05"
    res = client.put(
        f"/api/day/{saturday}",
        json={"values": {"wake": "08:30", "work_start": "14:00"}},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    # Example weekend wake rule still applies (green <= 08:45); work items stay off.
    assert body["day_type"] == "off"
    assert body["scores"]["wake"]["status"] == "green"
    assert body["scores"]["work_start"]["status"] == "off"

    # PUT day_type is still accepted even though the frontend hides the control.
    res2 = client.put(f"/api/day/{saturday}", json={"day_type": "work"})
    assert res2.status_code == 200, res2.text
    assert res2.json()["day_type"] == "work"
    assert res2.json()["scores"]["wake"]["status"] == "red"


def test_config_includes_day_types_in_order_and_settings(client):
    res = client.get("/api/config")
    assert res.status_code == 200
    body = res.json()
    assert body["day_types"] == EXPECTED_DAY_TYPES
    by_id = {item["id"]: item for item in body["items"]}
    assert by_id["bedtime"]["day_types"] == {"first_half_off": "weekend"}
    assert by_id["wake"]["day_types"] == {"first_half_off": "weekend"}
    assert by_id["work_start"]["day_types"] == {
        "first_half_off": {
            "target": "14:00",
            "rule": {
                "kind": "time_max",
                "green_max": "14:15",
                "yellow_max": "15:00",
            },
        }
    }
    assert by_id["work_end"]["day_types"] == {"second_half_off": "off"}
    # Example config untouched except for those four day_types additions.
    assert by_id["vitamins"].get("day_types") is None


def test_default_effective_type_weekday_and_weekend(client):
    weekend_days = ["sat", "sun"]
    assert scoring.effective_day_type(MONDAY, weekend_days) == "work"
    assert scoring.effective_day_type(SATURDAY, weekend_days) == "off"
    assert scoring.effective_day_type(SUNDAY, weekend_days) == "off"
    # Explicit type wins over the default.
    assert scoring.effective_day_type(SATURDAY, weekend_days, "work") == "work"
    assert scoring.effective_day_type(MONDAY, weekend_days, "off") == "off"
    with pytest.raises(ValueError):
        scoring.effective_day_type(MONDAY, weekend_days, "holiday")

    weekday = client.get(f"/api/day/{MONDAY}").json()
    assert weekday["day_type"] == "work"
    assert weekday["day_type_set"] is False

    saturday = client.get(f"/api/day/{SATURDAY}").json()
    assert saturday["day_type"] == "off"
    assert saturday["day_type_set"] is False

    rng = client.get(f"/api/range?from={SATURDAY}&to={MONDAY}").json()["days"]
    assert [d["day_type"] for d in rng] == ["off", "off", "work"]
    assert [d["day_type_set"] for d in rng] == [False, False, False]


# --- explicit types ----------------------------------------------------------


def test_each_explicit_type_on_a_weekday(client):
    for type_id in ("work", "first_half_off", "second_half_off", "off"):
        res = client.put(f"/api/day/{MONDAY}", json={"day_type": type_id})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["day_type"] == type_id
        assert body["day_type_set"] is True
        assert body["closed"] is False
        assert body["values"] == {}
        if type_id == "off":
            assert body["scores"]["work_start"] == {"status": "off", "score": None}
            assert body["scores"]["work_end"] == {"status": "off", "score": None}
        elif type_id == "second_half_off":
            assert body["scores"]["work_end"] == {"status": "off", "score": None}
            assert body["scores"]["work_start"] == {"status": "none", "score": None}
        elif type_id == "first_half_off":
            assert body["scores"]["work_start"] == {"status": "none", "score": None}
            assert body["scores"]["work_end"] == {"status": "none", "score": None}
        else:
            assert body["scores"]["work_start"] == {"status": "none", "score": None}
            assert body["scores"]["work_end"] == {"status": "none", "score": None}


def test_weekend_explicit_work_scored_with_weekday_rules(client):
    # Saturday default is off; wake 08:00 would be green under weekend rules
    # but is red under weekday rules, and work_start/work_end are scored.
    res = client.put(
        f"/api/day/{SATURDAY}",
        json={
            "day_type": "work",
            "values": {"wake": "08:00", "work_start": "09:00", "work_end": "17:30"},
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["day_type"] == "work"
    assert body["day_type_set"] is True
    assert body["scores"]["wake"] == {"status": "red", "score": 0.0}  # weekday >07:45
    assert body["scores"]["work_start"] == {"status": "green", "score": 1.0}
    assert body["scores"]["work_end"] == {"status": "green", "score": 1.0}

    # Default Saturday (no explicit type) scores the same values differently.
    other = "2026-12-12"  # Saturday
    default_body = client.put(
        f"/api/day/{other}",
        json={"values": {"wake": "08:00", "work_start": "09:00", "work_end": "17:30"}},
    ).json()
    assert default_body["day_type"] == "off"
    assert default_body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert default_body["scores"]["work_start"] == {"status": "off", "score": None}
    assert default_body["scores"]["work_end"] == {"status": "off", "score": None}

    # Closed Saturday explicitly set to work: missing work items are red, not off.
    closed = client.put(
        "/api/day/2026-12-05", json={"day_type": "work", "closed": True}
    ).json()
    assert closed["scores"]["work_start"] == {"status": "red", "score": 0.0}
    assert closed["scores"]["work_end"] == {"status": "red", "score": 0.0}


def test_wake_1100_work_start_1400_work_red_vs_first_half_off_green(tmp_path, monkeypatch):
    # With weekend wake limits 11:30/12:30 (same shape as the real config):
    # 11:00 wake + 14:00 work_start on a weekday are red/red as "work", but
    # green/green as first_half_off ("weekend" reuse + the 14:00 override).
    cfg_path = _write_modified_example(tmp_path)
    cfg = config.load_config(cfg_path)
    by_id = {item["id"]: item for item in cfg["items"]}
    weekend_days = cfg["weekend_days"]

    def pair(day_type):
        wake = scoring.score_item(
            by_id["wake"], "11:00", MONDAY, weekend_days=weekend_days, day_type=day_type
        )
        work_start = scoring.score_item(
            by_id["work_start"],
            "14:00",
            MONDAY,
            weekend_days=weekend_days,
            day_type=day_type,
        )
        return wake["status"], work_start["status"]

    assert pair("work") == ("red", "red")
    assert pair("first_half_off") == ("green", "green")

    # Same check through the API against the custom items config.
    monkeypatch.setenv("LIFEOS_ITEMS", str(cfg_path))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "realish.db"))
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "no-users.json")
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        body = c.put(
            f"/api/day/{MONDAY}",
            json={
                "day_type": "work",
                "values": {"wake": "11:00", "work_start": "14:00"},
            },
        ).json()
        assert body["scores"]["wake"]["status"] == "red"
        assert body["scores"]["work_start"]["status"] == "red"

        body = c.put(f"/api/day/{MONDAY}", json={"day_type": "first_half_off"}).json()
        assert body["values"] == {"wake": "11:00", "work_start": "14:00"}
        assert body["scores"]["wake"]["status"] == "green"
        assert body["scores"]["work_start"]["status"] == "green"


def test_second_half_off_work_end_off_even_on_closed_day(client):
    body = client.put(
        f"/api/day/{FRIDAY}", json={"closed": True, "day_type": "second_half_off"}
    ).json()
    assert body["closed"] is True
    assert body["day_type"] == "second_half_off"
    assert body["scores"]["work_end"] == {"status": "off", "score": None}
    # Other scored active items are still red on a closed day.
    assert body["scores"]["work_start"] == {"status": "red", "score": 0.0}
    assert body["scores"]["wake"] == {"status": "red", "score": 0.0}
    assert body["overall"]["status"] == "red"


# --- override resolution / legacy config -------------------------------------


def test_weekend_string_override_resolutions():
    weekend_days = ["sat", "sun"]
    by_id = {item["id"]: item for item in _example_cfg()["items"]}

    # wake day_types first_half_off = "weekend" reuses the wake weekend object.
    work = scoring.score_item(
        by_id["wake"], "08:30", MONDAY, weekend_days=weekend_days, day_type="work"
    )
    half = scoring.score_item(
        by_id["wake"],
        "08:30",
        MONDAY,
        weekend_days=weekend_days,
        day_type="first_half_off",
    )
    assert work["status"] == "red"  # weekday wake > 07:45
    assert half["status"] == "green"  # weekend wake <= 08:45

    # Synthetic: "weekend" with no legacy weekend value is a no-op.
    item_no_weekend = _bool_item("x", day_types={"off": "weekend"})
    assert scoring.is_off(item_no_weekend, MONDAY, weekend_days, day_type="off") is False
    assert scoring.score_item(
        item_no_weekend, True, MONDAY, weekend_days=weekend_days, day_type="off"
    ) == {"status": "green", "score": 1.0}

    # Synthetic: "weekend" with legacy weekend "off" becomes off.
    item_legacy_off = _bool_item("x", weekend="off", day_types={"work": "weekend"})
    assert scoring.score_item(
        item_legacy_off, True, SATURDAY, weekend_days=weekend_days, day_type="work"
    ) == {"status": "off", "score": None}

    # Synthetic: "weekend" with legacy weekend object reuses the override rule.
    item_legacy_obj = _bool_item(
        "x",
        weekend={"rule": {"kind": "bool", "true": "red", "false": "green"}},
        day_types={"first_half_off": "weekend"},
    )
    assert scoring.score_item(
        item_legacy_obj, True, MONDAY, weekend_days=weekend_days, day_type="first_half_off"
    )["status"] == "red"
    assert scoring.score_item(
        item_legacy_obj, True, MONDAY, weekend_days=weekend_days, day_type="work"
    )["status"] == "green"
    # day_type "off" falls back to the legacy weekend object too.
    assert scoring.score_item(
        item_legacy_obj, True, MONDAY, weekend_days=weekend_days, day_type="off"
    )["status"] == "red"


def test_legacy_config_with_only_weekend_is_unchanged(tmp_path):
    data = json.loads(EXAMPLE_ITEMS.read_text(encoding="utf-8"))
    for item in data["items"]:
        item.pop("day_types", None)
    legacy_path = tmp_path / "legacy-items.json"
    legacy_path.write_text(json.dumps(data), encoding="utf-8")

    cfg = config.load_config(legacy_path)
    by_id = {item["id"]: item for item in cfg["items"]}
    assert all("day_types" not in item for item in cfg["items"])
    wd = cfg["weekend_days"]

    # Weekday: plain definitions.
    assert scoring.score_item(by_id["wake"], "07:30", MONDAY, weekend_days=wd)["status"] == "yellow"
    assert scoring.score_item(by_id["work_start"], "09:00", MONDAY, weekend_days=wd)["status"] == "green"
    # Default weekend = off: legacy "weekend" overrides/off apply unchanged.
    assert scoring.score_item(by_id["wake"], "08:45", SATURDAY, weekend_days=wd)["status"] == "green"
    assert scoring.score_item(by_id["work_start"], None, SATURDAY, weekend_days=wd) == {
        "status": "off",
        "score": None,
    }
    assert scoring.score_item(by_id["work_start"], None, SATURDAY, closed=True, weekend_days=wd) == {
        "status": "off",
        "score": None,
    }
    # But a weekend explicitly set to "work" is weekday-like: work_start is not off.
    assert scoring.score_item(
        by_id["work_start"], "09:00", SATURDAY, weekend_days=wd, day_type="work"
    ) == {"status": "green", "score": 1.0}
    assert scoring.score_item(by_id["wake"], "07:30", SATURDAY, weekend_days=wd, day_type="work")[
        "status"
    ] == "yellow"


# --- config validation / API errors ------------------------------------------


def test_config_validation_rejects_bad_day_types(tmp_path):
    cases = [
        (
            _bool_item("x", day_types={"holiday": "off"}),
            "unknown day type",
        ),
        (
            _bool_item("x", day_types={"work": "banana"}),
            "unknown day_types override",
        ),
        (
            _bool_item("x", day_types={"work": 5}),
            "invalid day_types override",
        ),
        (
            _bool_item("x", day_types={"work": ["off"]}),
            "invalid day_types override",
        ),
        (
            _bool_item("x", day_types="off"),
            "day_types must be an object",
        ),
        (
            _bool_item("x", weekend="sometimes"),
            "unknown weekend override",
        ),
    ]
    for index, (item, match) in enumerate(cases):
        path = _minimal_items(tmp_path / f"bad-{index}.json", [item])
        with pytest.raises(ValueError, match=match):
            config.load_config(path)

    # Valid forms load cleanly.
    valid = _bool_item(
        "x",
        weekend="off",
        day_types={"off": "off", "work": "weekend", "first_half_off": {"target": "14:00"}},
    )
    path = _minimal_items(tmp_path / "good.json", [valid])
    assert config.load_config(path)["items"][0]["day_types"]["work"] == "weekend"


def test_invalid_day_type_put_returns_400(client):
    for bad in ("holiday", "", "WORK", "work ", 1, True, ["work"], {"id": "work"}):
        res = client.put(f"/api/day/{MONDAY}", json={"day_type": bad})
        assert res.status_code == 400, (bad, res.text)
    # Invalid type with values also rejected; invalid values still rejected.
    assert client.put(
        f"/api/day/{MONDAY}", json={"day_type": "work", "values": {"nope": True}}
    ).status_code == 400
    assert client.put(
        f"/api/day/{MONDAY}", json={"day_type": "holiday", "values": {"vitamins": True}}
    ).status_code == 400
    # Nothing saved by rejected requests.
    body = client.get(f"/api/day/{MONDAY}").json()
    assert body["values"] == {}
    assert body["day_type"] == "work"
    assert body["day_type_set"] is False


# --- PUT day_type semantics --------------------------------------------------


def test_put_day_type_alone_with_values_and_null_reset(client):
    date_ = TUESDAY
    # day_type alone creates the row with the explicit type.
    body = client.put(f"/api/day/{date_}", json={"day_type": "first_half_off"}).json()
    assert body["day_type"] == "first_half_off"
    assert body["day_type_set"] is True
    assert body["values"] == {}
    assert body["closed"] is False
    assert isinstance(body["updated_at"], str)

    # day_type with values in the same body.
    body = client.put(
        f"/api/day/{date_}",
        json={"day_type": "first_half_off", "values": {"work_start": "14:00"}},
    ).json()
    assert body["values"] == {"work_start": "14:00"}
    assert body["scores"]["work_start"] == {"status": "green", "score": 1.0}  # 14:15 override

    # values/closed without day_type leave the explicit type untouched.
    body = client.put(
        f"/api/day/{date_}", json={"values": {"vitamins": True}, "closed": True}
    ).json()
    assert body["day_type"] == "first_half_off"
    assert body["day_type_set"] is True
    assert body["closed"] is True
    assert body["values"] == {"work_start": "14:00", "vitamins": True}

    # null resets to default, keeping values and closed; rescored immediately.
    body = client.put(f"/api/day/{date_}", json={"day_type": None}).json()
    assert body["day_type"] == "work"
    assert body["day_type_set"] is False
    assert body["closed"] is True
    assert body["values"] == {"work_start": "14:00", "vitamins": True}
    assert body["scores"]["work_start"] == {"status": "red", "score": 0.0}  # weekday rule
    assert body["scores"]["vitamins"] == {"status": "green", "score": 1.0}

    # GET and range agree.
    got = client.get(f"/api/day/{date_}").json()
    assert got["day_type"] == "work"
    assert got["day_type_set"] is False
    assert got["values"] == body["values"]
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["day_type"] == "work"
    assert day["day_type_set"] is False
    assert day["values"] == body["values"]
    assert day["closed"] is True


def test_changing_type_on_closed_day_rescores_without_changing_values_or_closed(client):
    date_ = WEDNESDAY
    initial = client.put(
        f"/api/day/{date_}",
        json={
            "closed": True,
            "values": {"work_start": "14:00", "vitamins": True},
        },
    ).json()
    assert initial["closed"] is True
    assert initial["scores"]["work_start"]["status"] == "red"  # weekday rule

    changed = client.put(f"/api/day/{date_}", json={"day_type": "first_half_off"}).json()
    assert changed["closed"] is True
    assert changed["values"] == initial["values"]
    assert changed["day_type"] == "first_half_off"
    assert changed["day_type_set"] is True
    assert changed["scores"]["work_start"] == {"status": "green", "score": 1.0}
    assert changed["overall"] != initial["overall"]  # rescored on read

    # Stored values/closed bytes untouched; only day_type changed.
    conn = sqlite3.connect(Path(os.environ["LIFEOS_DB"]))
    try:
        values_json, closed, day_type = conn.execute(
            "SELECT values_json, closed, day_type FROM days WHERE user_id='default' AND date=?",
            (date_,),
        ).fetchone()
    finally:
        conn.close()
    assert values_json == '{"work_start":"14:00","vitamins":true}'
    assert closed == 1
    assert day_type == "first_half_off"

    # Range reflects the rescored closed day.
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["closed"] is True
    assert day["values"] == initial["values"]
    assert day["day_type"] == "first_half_off"
    assert day["day_type_set"] is True
    assert day["scores"]["work_start"]["status"] == "green"


# --- day_type-only rows ------------------------------------------------------


def test_day_type_only_row_not_logged_and_kept_on_reopen_and_clearing_value(client):
    date_ = WEDNESDAY
    # day_type only: row exists, effective type applies, but not logged.
    body = client.put(f"/api/day/{date_}", json={"day_type": "off"}).json()
    assert body["day_type"] == "off"
    assert body["day_type_set"] is True
    assert body["values"] == {}
    assert body["updated_at"] is not None
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["logged"] is False
    assert day["day_type"] == "off"
    assert day["day_type_set"] is True

    # Close then reopen: row must survive, still with explicit type, logged false.
    assert client.put(f"/api/day/{date_}", json={"closed": True}).json()["closed"] is True
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["logged"] is True  # closed day counts as logged
    reopened = client.put(f"/api/day/{date_}", json={"closed": False}).json()
    assert reopened["closed"] is False
    assert reopened["day_type"] == "off"
    assert reopened["day_type_set"] is True
    assert reopened["updated_at"] is not None
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["logged"] is False
    assert day["day_type"] == "off"
    assert day["day_type_set"] is True

    # Add a value, then clear the last value: explicit day_type keeps the row.
    client.put(f"/api/day/{date_}", json={"values": {"vitamins": True}})
    cleared = client.put(f"/api/day/{date_}", json={"values": {"vitamins": None}}).json()
    assert cleared["values"] == {}
    assert cleared["day_type"] == "off"
    assert cleared["day_type_set"] is True
    assert cleared["updated_at"] is not None
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["logged"] is False
    assert day["day_type"] == "off"
    assert day["day_type_set"] is True

    conn = sqlite3.connect(Path(os.environ["LIFEOS_DB"]))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM days WHERE user_id='default' AND date=?", (date_,)
        ).fetchone()[0]
        day_type = conn.execute(
            "SELECT day_type FROM days WHERE user_id='default' AND date=?", (date_,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1
    assert day_type == "off"

    # Resetting day_type to null on an otherwise empty row returns to unlogged.
    reset = client.put(f"/api/day/{date_}", json={"day_type": None}).json()
    assert reset["values"] == {}
    assert reset["closed"] is False
    assert reset["day_type"] == "work"
    assert reset["day_type_set"] is False
    assert reset["updated_at"] is None
    day = client.get(f"/api/range?from={date_}&to={date_}").json()["days"][0]
    assert day["logged"] is False
    assert day["day_type"] == "work"
    assert day["day_type_set"] is False


# --- migrations --------------------------------------------------------------


def test_migration_from_current_v2_schema_preserves_rows_and_is_idempotent(tmp_path, monkeypatch):
    path = tmp_path / "v2.db"
    conn = sqlite3.connect(path)
    # Schema exactly as shipped in commit cd13cd2 (v2, without day_type).
    conn.execute(
        "CREATE TABLE days ("
        "user_id TEXT NOT NULL, "
        "date TEXT NOT NULL, "
        "values_json TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, "
        "closed INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (user_id, date))"
    )
    conn.execute(
        "CREATE TABLE pins (user_id TEXT PRIMARY KEY, salt BLOB NOT NULL, "
        "hash BLOB NOT NULL, set_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE pin_failures (user_id TEXT PRIMARY KEY, count INTEGER NOT NULL, "
        "locked_until TEXT)"
    )
    conn.execute(
        "CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, "
        "created_at TEXT NOT NULL, last_seen TEXT NOT NULL)"
    )
    rows = [
        ("alex", "2026-12-19", '{"alpha":true}', "2026-12-19T21:00:00Z", 1),
        ("alex", "2026-12-20", "{}", "2026-12-20T22:00:00Z", 0),
        ("sam", "2026-12-21", '{"beta":false}', "2026-12-21T23:00:00Z", 1),
    ]
    conn.executemany(
        "INSERT INTO days (user_id, date, values_json, updated_at, closed) "
        "VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    conn.execute(
        "INSERT INTO pins (user_id, salt, hash, set_at) VALUES (?, ?, ?, ?)",
        ("alex", b"saltbytes", b"hashbytes", "2026-12-18T10:00:00Z"),
    )
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, last_seen) "
        "VALUES (?, ?, ?, ?)",
        ("abc123", "alex", "2026-12-19T10:00:00Z", "2026-12-20T10:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("LIFEOS_DB", str(path))
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "no-users.json")
    monkeypatch.delenv("LIFEOS_USERS", raising=False)
    monkeypatch.delenv("LIFEOS_MIGRATE_USER", raising=False)

    db.init_db()

    conn = sqlite3.connect(path)
    try:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(days)")]
        pk = [
            r[1]
            for r in sorted(
                (r for r in conn.execute("PRAGMA table_info(days)") if r[5]),
                key=lambda r: r[5],
            )
        ]
        migrated = conn.execute(
            "SELECT user_id, date, values_json, updated_at, closed, day_type FROM days "
            "ORDER BY user_id, date"
        ).fetchall()
        pin_count = conn.execute("SELECT COUNT(*) FROM pins").fetchone()[0]
        session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        conn.close()
    assert columns == [
        "user_id",
        "date",
        "values_json",
        "updated_at",
        "closed",
        "day_type",
    ]
    assert pk == ["user_id", "date"]
    assert len(migrated) == len(rows)
    assert [r[:5] for r in migrated] == rows  # all old contents identical
    assert all(r[5] is None for r in migrated)
    assert pin_count == 1
    assert session_count == 1

    # Idempotent: running migration again changes nothing.
    db.init_db()
    conn = sqlite3.connect(path)
    try:
        again = conn.execute(
            "SELECT user_id, date, values_json, updated_at, closed, day_type FROM days "
            "ORDER BY user_id, date"
        ).fetchall()
        columns_again = [r[1] for r in conn.execute("PRAGMA table_info(days)")]
        pin_count_again = conn.execute("SELECT COUNT(*) FROM pins").fetchone()[0]
        session_count_again = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        conn.close()
    assert again == migrated
    assert columns_again == columns
    assert pin_count_again == pin_count
    assert session_count_again == session_count


def test_v1_migration_also_adds_day_type_null(tmp_path, monkeypatch):
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE days (date TEXT PRIMARY KEY, values_json TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO days (date, values_json, updated_at) VALUES (?, ?, ?)",
        ("2026-12-19", '{"wake":"07:00"}', "2026-12-19T21:00:00Z"),
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("LIFEOS_DB", str(path))
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "no-users.json")
    monkeypatch.delenv("LIFEOS_USERS", raising=False)
    monkeypatch.delenv("LIFEOS_MIGRATE_USER", raising=False)
    db.init_db()
    db.init_db()  # idempotent
    conn = sqlite3.connect(path)
    try:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(days)")]
        row = conn.execute(
            "SELECT user_id, date, values_json, updated_at, closed, day_type FROM days"
        ).fetchone()
    finally:
        conn.close()
    assert columns == [
        "user_id",
        "date",
        "values_json",
        "updated_at",
        "closed",
        "day_type",
    ]
    assert row == (
        "default",
        "2026-12-19",
        '{"wake":"07:00"}',
        "2026-12-19T21:00:00Z",
        0,
        None,
    )


# --- seed demo ---------------------------------------------------------------


def test_seed_demo_includes_explicit_day_types_with_matching_values(tmp_path):
    db_path = tmp_path / "demo.db"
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
            "30",
            "--end",
            "2026-12-20",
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
            "SELECT user_id, date, values_json, closed, day_type FROM days "
            "WHERE day_type IS NOT NULL ORDER BY date"
        ).fetchall()
    finally:
        conn.close()
    assert rows
    typed = {
        row[1]: (row[0], json.loads(row[2]), bool(row[3]), row[4]) for row in rows
    }
    types = set(typed[d][3] for d in typed)
    assert {"work", "first_half_off", "second_half_off", "off"} <= types

    # One working Saturday with work items present.
    work_saturdays = [
        (d, v) for d, (u, v, closed, t) in typed.items() if t == "work" and date.fromisoformat(d).weekday() >= 5
    ]
    assert work_saturdays
    for d, values in work_saturdays:
        assert "work_start" in values
        assert "work_end" in values
        assert date.fromisoformat(d).weekday() == 5

    # One first_half_off weekday with an afternoon work start.
    half_days = [
        (d, v)
        for d, (u, v, closed, t) in typed.items()
        if t == "first_half_off" and date.fromisoformat(d).weekday() < 5
    ]
    assert half_days
    for d, values in half_days:
        assert "work_start" in values
        hh, mm = map(int, values["work_start"].split(":"))
        assert 12 * 60 <= hh * 60 + mm <= 16 * 60  # around the 14:00 half-day target
        assert "wake" in values
        assert "work_end" in values
