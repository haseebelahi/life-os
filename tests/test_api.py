"""API contract tests for app/main.py (temp SQLite DB per test, example items)."""

import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.main import app

# Monday: weekday scoring rules; examples use weekend dates explicitly.
DAY = "2026-12-21"
FIXED_TODAY = "2030-01-01"
FRIDAY = "2026-12-18"
SATURDAY = "2026-12-19"
SUNDAY = "2026-12-20"
BEFORE_ACTIVE = "2026-11-19"  # Thursday, before physio active_from
ACTIVE_FROM = "2026-11-20"  # Friday

SCORED_ITEM_IDS = (
    "bedtime",
    "wake",
    "work_start",
    "vitamins",
    "physio",
    "work_end",
    "water",
    "sugar",
    "workout",
    "family_time",
)


def _client_with_today(tmp_path, monkeypatch, today):
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: today)
    return TestClient(app)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    with _client_with_today(tmp_path, monkeypatch, FIXED_TODAY) as c:
        yield c


@pytest.fixture()
def today_client(tmp_path, monkeypatch):
    with _client_with_today(tmp_path, monkeypatch, DAY) as c:
        yield c


@pytest.fixture()
def weekend_today_client(tmp_path, monkeypatch):
    with _client_with_today(tmp_path, monkeypatch, SUNDAY) as c:
        yield c


def test_health(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"ok": True}


def test_config(client):
    res = client.get("/api/config")
    assert res.status_code == 200
    body = res.json()
    assert body["weekend_days"] == ["sat", "sun"]
    assert body["show_day_type"] is True
    items = body["items"]
    assert len(items) == 14
    assert [item["id"] for item in items] == [
        "bedtime",
        "wake",
        "work_start",
        "vitamins",
        "physio",
        "work_end",
        "water",
        "sugar",
        "workout",
        "family_time",
        "stress",
        "energy",
        "mood",
        "note",
    ]
    by_id = {item["id"]: item for item in items}
    assert by_id["physio"]["active_from"] == ACTIVE_FROM
    assert by_id["water"]["options"][0] == {"id": "glass_1", "label": "Glass 1"}
    assert by_id["stress"]["scored"] is False
    # v1.2 weekend definitions
    assert [item["id"] for item in items if item.get("weekend") == "off"] == [
        "work_start",
        "work_end",
    ]
    assert by_id["wake"]["weekend"] == {
        "target": "08:30",
        "rule": {"kind": "time_max", "green_max": "08:45", "yellow_max": "09:30"},
    }
    assert by_id["bedtime"]["weekend"] == {
        "target": "00:30",
        "rule": {
            "kind": "time_max",
            "green_max": "00:30",
            "yellow_max": "01:00",
            "wrap_before": "12:00",
        },
    }


def test_get_unlogged_day(client):
    res = client.get(f"/api/day/{DAY}")
    assert res.status_code == 200
    body = res.json()
    assert body["date"] == DAY
    assert body["values"] == {}
    assert body["closed"] is False
    assert body["updated_at"] is None
    assert body["overall"] == {"status": "none", "score": None}
    assert body["day_type"] == "work"
    assert body["day_type_set"] is False
    assert body["weekly"] == {
        "workout": {"done": 0, "target": 4, "rests_left": 3}
    }
    assert set(body.keys()) == {
        "date",
        "values",
        "scores",
        "overall",
        "updated_at",
        "closed",
        "day_type",
        "day_type_set",
        "weekly",
    }
    assert len(body["scores"]) == 14
    for item_id, entry in body["scores"].items():
        assert entry == {"status": "none", "score": None}, item_id


def test_get_day_inactive_before_active_from(client):
    res = client.get(f"/api/day/{BEFORE_ACTIVE}")
    assert res.status_code == 200
    scores = res.json()["scores"]
    assert scores["physio"] == {"status": "inactive", "score": None}
    assert scores["wake"] == {"status": "none", "score": None}
    assert scores["work_start"] == {"status": "none", "score": None}

    res = client.get(f"/api/day/{ACTIVE_FROM}")
    assert res.json()["scores"]["physio"] == {"status": "none", "score": None}


def test_put_merges_and_null_deletes_key(client):
    # First PUT
    res = client.put(
        f"/api/day/{DAY}",
        json={
            "values": {
                "wake": "07:05",
                "vitamins": True,
                "water": {"glass_1": True, "glass_2": True, "glass_3": True, "glass_4": True},
                "physio": {"stretch": True, "strengthen": True},
            }
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["date"] == DAY
    assert body["closed"] is False
    assert body["values"]["wake"] == "07:05"
    assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert body["scores"]["vitamins"] == {"status": "green", "score": 1.0}
    assert body["scores"]["water"] == {"status": "green", "score": 1.0}
    assert body["scores"]["physio"] == {"status": "green", "score": 1.0}
    assert body["overall"] == {"status": "green", "score": 1.0}
    assert isinstance(body["updated_at"], str) and body["updated_at"]

    # Second PUT overwrites wake, adds stress, keeps untouched keys.
    res = client.put(
        f"/api/day/{DAY}",
        json={"values": {"wake": "07:30", "stress": 2}},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["values"]["wake"] == "07:30"
    assert body["values"]["stress"] == 2
    assert body["values"]["vitamins"] is True  # retained
    assert body["values"]["water"]["glass_4"] is True  # retained
    assert body["scores"]["wake"] == {"status": "yellow", "score": 0.5}
    # stress is unscored: stored but not scored and not in overall
    assert body["scores"]["stress"] == {"status": "none", "score": None}
    assert body["overall"] == {"status": "green", "score": 0.875}
    assert isinstance(body["updated_at"], str) and body["updated_at"]

    # Third PUT: null deletes the key.
    res = client.put(
        f"/api/day/{DAY}",
        json={"values": {"water": None}},
    )
    assert res.status_code == 200
    body = res.json()
    assert "water" not in body["values"]
    assert body["values"]["wake"] == "07:30"
    assert "water" in body["scores"]  # scores still include every item
    assert body["scores"]["water"] == {"status": "none", "score": None}

    # GET returns the same merged state.
    res = client.get(f"/api/day/{DAY}")
    assert res.status_code == 200
    got = res.json()
    assert got["values"] == body["values"]
    assert got["scores"] == body["scores"]
    assert got["overall"] == body["overall"]
    assert got["updated_at"] == body["updated_at"]
    assert got["closed"] is False


def test_put_deleting_last_value_unlogs_day(client):
    client.put(f"/api/day/{DAY}", json={"values": {"vitamins": True}})
    res = client.put(f"/api/day/{DAY}", json={"values": {"vitamins": None}})
    assert res.status_code == 200
    body = res.json()
    assert body["values"] == {}
    assert body["updated_at"] is None
    assert body["overall"] == {"status": "none", "score": None}

    res = client.get(f"/api/day/{DAY}")
    assert res.json()["values"] == {}

    res = client.get(f"/api/range?from={DAY}&to={DAY}")
    day = res.json()["days"][0]
    assert day["logged"] is False
    assert day["values"] == {}


def test_put_unknown_item_id_is_400(client):
    res = client.put(
        f"/api/day/{DAY}",
        json={"values": {"wake": "07:00", "nope": 1}},
    )
    assert res.status_code == 400
    assert "nope" in res.json()["detail"]

    # Unknown id even when value is null -> still 400.
    res = client.put(f"/api/day/{DAY}", json={"values": {"bogus": None}})
    assert res.status_code == 400

    # Nothing was saved by the rejected requests.
    assert client.get(f"/api/day/{DAY}").json()["values"] == {}


def test_put_bad_body_is_400(client):
    assert client.put(f"/api/day/{DAY}", json={}).status_code == 400
    assert client.put(f"/api/day/{DAY}", json={"values": "nope"}).status_code == 400
    assert client.put(f"/api/day/{DAY}", json={"values": []}).status_code == 400
    assert client.put(f"/api/day/{DAY}", json={"closed": "yes"}).status_code == 400
    assert client.put(f"/api/day/{DAY}", json={"closed": 1}).status_code == 400
    assert client.put(f"/api/day/{DAY}", json={"closed": True, "values": "nope"}).status_code == 400
    # No row was created by the rejected requests.
    assert client.get(f"/api/day/{DAY}").json()["values"] == {}


@pytest.mark.parametrize(
    "bad_date",
    ["2026-13-40", "2026-02-30", "not-a-date", "2026-2-3", "20261220", "2026-12-20T00:00:00"],
)
def test_bad_dates_are_400(client, bad_date):
    assert client.get(f"/api/day/{bad_date}").status_code == 400
    assert client.put(f"/api/day/{bad_date}", json={"values": {"vitamins": True}}).status_code == 400
    assert client.get(f"/api/range?from={bad_date}&to=2026-12-20").status_code == 400
    assert client.get(f"/api/range?from=2026-12-01&to={bad_date}").status_code == 400


def test_put_missing_or_non_json_body(client):
    assert client.put(f"/api/day/{DAY}").status_code in (400, 422)


def test_range_inclusive_and_ordered(client):
    # Wed 12-16, Thu 12-17 (unlogged), Fri 12-18: all weekdays.
    client.put(
        "/api/day/2026-12-16",
        json={"values": {"wake": "07:00", "work_start": "09:00", "vitamins": True}},
    )
    client.put(
        "/api/day/2026-12-18",
        json={"values": {"wake": "08:00", "vitamins": False}},
    )

    res = client.get("/api/range?from=2026-12-16&to=2026-12-18")
    assert res.status_code == 200
    days = res.json()["days"]
    assert [d["date"] for d in days] == ["2026-12-16", "2026-12-17", "2026-12-18"]

    d16, d17, d18 = days
    assert d16["logged"] is True
    assert d16["closed"] is False
    assert d16["values"]["wake"] == "07:00"
    assert d16["overall"] == {"status": "green", "score": 1.0}
    assert d16["scores"]["wake"]["status"] == "green"
    assert "updated_at" not in d16

    assert d17["logged"] is False
    assert d17["closed"] is False
    assert d17["values"] == {}
    assert d17["overall"] == {"status": "none", "score": None}
    assert all(s["status"] == "none" for s in d17["scores"].values())

    assert d18["logged"] is True
    assert d18["closed"] is False
    assert d18["values"]["wake"] == "08:00"
    assert d18["scores"]["wake"]["status"] == "red"
    assert d18["scores"]["vitamins"]["status"] == "red"
    # Only two scored values -> overall none
    assert d18["overall"] == {"status": "none", "score": None}
    assert d18["day_type"] == "work"
    assert d18["day_type_set"] is False
    assert set(d18.keys()) == {
        "date",
        "logged",
        "closed",
        "day_type",
        "day_type_set",
        "overall",
        "scores",
        "values",
    }


def test_range_physio_inactive_before_active_from(client):
    res = client.get(f"/api/range?from={BEFORE_ACTIVE}&to={ACTIVE_FROM}")
    assert res.status_code == 200
    days = res.json()["days"]
    assert len(days) == 2
    assert days[0]["scores"]["physio"] == {"status": "inactive", "score": None}
    assert days[1]["scores"]["physio"] == {"status": "none", "score": None}


def test_range_validation(client):
    res = client.get("/api/range?from=2026-12-20&to=2026-12-19")
    assert res.status_code == 400

    # 402 days -> 400
    res = client.get("/api/range?from=2025-11-14&to=2026-12-20")
    assert res.status_code == 400

    # Exactly 400 days is allowed
    res = client.get("/api/range?from=2025-11-16&to=2026-12-20")
    assert res.status_code == 200
    assert len(res.json()["days"]) == 400


def test_overall_three_value_minimum_via_api(client):
    # Two values -> overall none
    body = client.put(
        f"/api/day/{DAY}",
        json={"values": {"wake": "07:00", "vitamins": True}},
    ).json()
    assert body["overall"] == {"status": "none", "score": None}

    # Add an unscored value -> still none
    body = client.put(f"/api/day/{DAY}", json={"values": {"stress": 3}}).json()
    assert body["overall"] == {"status": "none", "score": None}
    assert body["values"]["stress"] == 3

    # Add a third scored value (red) -> 1 + 1 + 0 => 0.6667 yellow
    body = client.put(f"/api/day/{DAY}", json={"values": {"family_time": "none"}}).json()
    assert body["overall"] == {"status": "yellow", "score": 0.6667}


def test_db_uses_wal_and_single_days_table(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "lifeos.db"
    monkeypatch.setenv("LIFEOS_DB", str(path))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        c.put(f"/api/day/{DAY}", json={"values": {"vitamins": True}})
    assert path.exists()
    conn = sqlite3.connect(path)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        columns = [row[1] for row in conn.execute("PRAGMA table_info(days)")]
        row = conn.execute(
            "SELECT user_id, date, values_json, updated_at, closed, day_type FROM days"
        ).fetchone()
    finally:
        conn.close()
    assert mode.lower() == "wal"
    assert "days" in tables
    assert columns == [
        "user_id",
        "date",
        "values_json",
        "updated_at",
        "closed",
        "day_type",
    ]
    assert row[0] == "default"
    assert row[1] == DAY
    assert row[2] == '{"vitamins":true}'
    assert row[3]
    assert row[4] == 0
    assert row[5] is None


# --- v1.1: closed days ------------------------------------------------------


def test_put_closed_only_creates_closed_row(client):
    # Friday (weekday): work items are active scored items.
    res = client.put(f"/api/day/{FRIDAY}", json={"closed": True})
    assert res.status_code == 200
    body = res.json()
    assert body["date"] == FRIDAY
    assert body["closed"] is True
    assert body["values"] == {}
    assert isinstance(body["updated_at"], str) and body["updated_at"]

    # Closed day, all values missing: every active scored item is red except
    # weekly-target workout, whose first miss of the week is a rest.
    for item_id in SCORED_ITEM_IDS:
        if item_id == "workout":
            assert body["scores"][item_id] == {"status": "rest", "score": None}
        else:
            assert body["scores"][item_id] == {"status": "red", "score": 0.0}, item_id
    # Unscored items stay none.
    for item_id in ("stress", "energy", "mood", "note"):
        assert body["scores"][item_id] == {"status": "none", "score": None}, item_id
    assert body["overall"] == {"status": "red", "score": 0.0}

    # GET returns the same closed day.
    got = client.get(f"/api/day/{FRIDAY}").json()
    assert got["closed"] is True
    assert got["values"] == {}
    assert got["overall"] == {"status": "red", "score": 0.0}

    # Range includes closed + logged.
    day = client.get(f"/api/range?from={FRIDAY}&to={FRIDAY}").json()["days"][0]
    assert day["logged"] is True
    assert day["closed"] is True
    assert day["overall"] == {"status": "red", "score": 0.0}


def test_closed_day_missing_is_red_vs_open_past_none(client):
    # Open past day with one value: missing items stay none.
    body = client.put(f"/api/day/{FRIDAY}", json={"values": {"wake": "07:00"}}).json()
    assert body["closed"] is False
    assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert body["scores"]["vitamins"] == {"status": "none", "score": None}
    assert body["scores"]["water"] == {"status": "none", "score": None}
    assert body["overall"] == {"status": "none", "score": None}

    # Close it: the same values are kept, missing scored active items become red.
    body = client.put(f"/api/day/{FRIDAY}", json={"closed": True}).json()
    assert body["closed"] is True
    assert body["values"] == {"wake": "07:00"}
    assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert body["scores"]["vitamins"] == {"status": "red", "score": 0.0}
    assert body["scores"]["water"] == {"status": "red", "score": 0.0}
    assert body["scores"]["sugar"] == {"status": "red", "score": 0.0}
    assert body["scores"]["stress"] == {"status": "none", "score": None}
    # 10 active scored items; workout is a rest (excluded): 1 green + 8 reds
    # over 9 real scores = 0.1111.
    assert body["overall"] == {"status": "red", "score": 0.1111}

    # A values-only PUT on a closed day does not reopen it.
    body = client.put(f"/api/day/{FRIDAY}", json={"values": {"vitamins": True}}).json()
    assert body["closed"] is True
    assert body["scores"]["vitamins"] == {"status": "green", "score": 1.0}
    # workout rests (excluded): 2 greens + 7 reds over 9 real scores = 0.2222
    assert body["overall"] == {"status": "red", "score": 0.2222}
    assert body["values"] == {"wake": "07:00", "vitamins": True}


def test_closed_day_before_active_range_keeps_inactive(client):
    body = client.put(f"/api/day/{BEFORE_ACTIVE}", json={"closed": True}).json()
    assert body["closed"] is True
    assert body["scores"]["physio"] == {"status": "inactive", "score": None}
    assert body["scores"]["wake"] == {"status": "red", "score": 0.0}
    assert body["overall"] == {"status": "red", "score": 0.0}


def test_reopening_restores_open_scoring(client):
    client.put(
        f"/api/day/{FRIDAY}",
        json={
            "values": {
                "wake": "07:00",
                "vitamins": True,
                "water": {"glass_1": True},
            }
        },
    )
    closed_body = client.put(f"/api/day/{FRIDAY}", json={"closed": True}).json()
    assert closed_body["closed"] is True
    # Partial checklist (1/4) is a real red on a closed past day.
    assert closed_body["scores"]["water"] == {"status": "red", "score": 0.0}
    assert closed_body["scores"]["workout"] == {"status": "rest", "score": None}

    body = client.put(f"/api/day/{FRIDAY}", json={"closed": False}).json()
    assert body["closed"] is False
    assert body["values"] == closed_body["values"]
    assert body["scores"]["workout"] == {"status": "none", "score": None}
    assert body["scores"]["water"] == {"status": "red", "score": 0.0}
    # 3 scored values: wake 1 + vitamins 1 + water 0 = 0.6667 -> yellow
    assert body["overall"] == {"status": "yellow", "score": 0.6667}
    day = client.get(f"/api/range?from={FRIDAY}&to={FRIDAY}").json()["days"][0]
    assert day["closed"] is False and day["logged"] is True


def test_reopen_empty_closed_day_unlogs_it(client):
    client.put(f"/api/day/{SATURDAY}", json={"closed": True})
    body = client.put(f"/api/day/{SATURDAY}", json={"closed": False}).json()
    assert body["closed"] is False
    assert body["values"] == {}
    assert body["updated_at"] is None
    assert body["overall"] == {"status": "none", "score": None}
    day = client.get(f"/api/range?from={SATURDAY}&to={SATURDAY}").json()["days"][0]
    assert day["logged"] is False
    assert day["closed"] is False


def test_put_closed_false_on_unlogged_day_creates_nothing(client):
    body = client.put(f"/api/day/{SATURDAY}", json={"closed": False}).json()
    assert body["closed"] is False
    assert body["values"] == {}
    assert body["updated_at"] is None
    day = client.get(f"/api/range?from={SATURDAY}&to={SATURDAY}").json()["days"][0]
    assert day["logged"] is False


def test_range_reports_closed_per_day(client):
    client.put(f"/api/day/{FRIDAY}", json={"values": {"wake": "07:00"}, "closed": True})
    client.put(f"/api/day/{SATURDAY}", json={"values": {"wake": "07:00"}})
    days = client.get(f"/api/range?from={FRIDAY}&to={SUNDAY}").json()["days"]
    assert [d["date"] for d in days] == [FRIDAY, SATURDAY, SUNDAY]
    assert [d["closed"] for d in days] == [True, False, False]
    assert [d["logged"] for d in days] == [True, True, False]
    # closed: missing -> red; open past: missing -> none; unlogged: none
    assert days[0]["scores"]["vitamins"] == {"status": "red", "score": 0.0}
    assert days[1]["scores"]["vitamins"] == {"status": "none", "score": None}
    assert days[2]["scores"]["vitamins"] == {"status": "none", "score": None}
    # Friday is a weekday: work items normal; Saturday/Sunday weekend: off.
    assert days[0]["scores"]["work_start"] == {"status": "red", "score": 0.0}
    assert days[1]["scores"]["work_start"] == {"status": "off", "score": None}
    assert days[2]["scores"]["work_start"] == {"status": "off", "score": None}
    assert days[2]["scores"]["work_end"] == {"status": "off", "score": None}
    # Friday closed: 10 active scored items; workout rests, so wake green +
    # 8 reds over 9 real scores = 0.1111.
    assert days[0]["overall"] == {"status": "red", "score": 0.1111}
    assert days[1]["overall"] == {"status": "none", "score": None}
    assert days[2]["overall"] == {"status": "none", "score": None}


# --- v1.1: today "in progress" and LIFEOS_TZ ---------------------------------


def test_current_today_uses_lifeos_tz(monkeypatch):
    # 20:00 UTC on 2026-12-19 = 01:00 on 2026-12-20 in Asia/Karachi (UTC+5).
    moment = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)
    monkeypatch.delenv("LIFEOS_TZ", raising=False)
    assert main_module.current_today(moment) == "2026-12-20"  # default Asia/Karachi
    monkeypatch.setenv("LIFEOS_TZ", "UTC")
    assert main_module.current_today(moment) == "2026-12-19"
    monkeypatch.setenv("LIFEOS_TZ", "Pacific/Honolulu")
    assert main_module.current_today(moment) == "2026-12-19"  # 10:00 HST
    monkeypatch.setenv("LIFEOS_TZ", "Asia/Tokyo")
    assert main_module.current_today(moment) == "2026-12-20"  # 05:00 JST
    # Naive datetimes are treated as UTC.
    monkeypatch.setenv("LIFEOS_TZ", "Asia/Karachi")
    assert main_module.current_today(datetime(2026, 12, 19, 20, 0)) == "2026-12-20"


def test_today_open_is_in_progress_and_checklist_pending(today_client):
    client = today_client
    # Untouched today is still "in progress" (no pending items yet).
    body = client.get(f"/api/day/{DAY}").json()
    assert body["closed"] is False
    assert body["overall"] == {"status": "in_progress", "score": None}
    assert all(s == {"status": "none", "score": None} for s in body["scores"].values())

    res = client.put(
        f"/api/day/{DAY}",
        json={
            "values": {
                "wake": "07:00",  # green
                "vitamins": True,  # green
                "workout": False,  # weekly bool: first miss is a rest
                "water": {"glass_1": True},  # 1/4 -> red -> pending
                "physio": {"stretch": True, "strengthen": False},  # 1/2 -> yellow -> pending
                "sugar": {
                    "breakfast": "heavy",
                    "lunch": "heavy",
                    "dinner": "heavy",
                    "snacks": "none",
                },  # 6 points -> red (not a checklist)
                "family_time": "none",  # choice red (not a checklist)
                "stress": 3,
            }
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["closed"] is False
    # Real scores: wake 1, vitamins 1, sugar 0, family_time 0 -> 2/4 = 0.5.
    # workout False is the week's first miss -> rest, excluded.
    assert body["overall"] == {"status": "in_progress", "score": 0.5}
    assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert body["scores"]["vitamins"] == {"status": "green", "score": 1.0}
    assert body["scores"]["workout"] == {"status": "rest", "score": None}
    assert body["scores"]["sugar"] == {"status": "red", "score": 0.0}
    assert body["scores"]["family_time"] == {"status": "red", "score": 0.0}
    assert body["scores"]["water"] == {"status": "pending", "score": None}
    assert body["scores"]["physio"] == {"status": "pending", "score": None}
    assert body["scores"]["stress"] == {"status": "none", "score": None}
    assert body["scores"]["bedtime"] == {"status": "none", "score": None}

    day = client.get(f"/api/range?from={DAY}&to={DAY}").json()["days"][0]
    assert day["logged"] is True
    assert day["closed"] is False
    assert day["overall"] == {"status": "in_progress", "score": 0.5}
    assert day["scores"]["water"] == {"status": "pending", "score": None}


def test_today_open_other_types_keep_real_red_status(today_client):
    client = today_client
    body = client.put(
        f"/api/day/{DAY}",
        json={
            "values": {
                "wake": "08:30",  # late -> red
                "family_time": "none",  # choice red
                "sugar": {
                    "breakfast": "heavy",
                    "lunch": "heavy",
                    "dinner": "heavy",
                },  # 6 points -> red
                "vitamins": False,  # explicit false bool -> red
                "water": {
                    "glass_1": True,
                    "glass_2": True,
                    "glass_3": True,
                    "glass_4": True,
                },  # green stays green
                "physio": {"stretch": True},  # yellow -> pending
            }
        },
    ).json()
    assert body["overall"]["status"] == "in_progress"
    assert body["scores"]["wake"] == {"status": "red", "score": 0.0}
    assert body["scores"]["family_time"] == {"status": "red", "score": 0.0}
    assert body["scores"]["sugar"] == {"status": "red", "score": 0.0}
    assert body["scores"]["vitamins"] == {"status": "red", "score": 0.0}
    assert body["scores"]["water"] == {"status": "green", "score": 1.0}
    assert body["scores"]["physio"] == {"status": "pending", "score": None}
    # Real statuses: 4 reds + 1 green -> 1/5 = 0.2
    assert body["overall"] == {"status": "in_progress", "score": 0.2}


def test_today_in_progress_needs_three_real_scores_for_score(today_client):
    client = today_client
    body = client.put(
        f"/api/day/{DAY}",
        json={
            "values": {
                "wake": "07:00",
                "vitamins": True,
                "water": {"glass_1": True},  # pending, excluded
            }
        },
    ).json()
    assert body["overall"] == {"status": "in_progress", "score": None}
    assert body["scores"]["water"] == {"status": "pending", "score": None}

    body = client.put(f"/api/day/{DAY}", json={"values": {"family_time": "none"}}).json()
    assert body["overall"] == {"status": "in_progress", "score": 0.6667}


def test_closed_today_has_normal_scoring_not_in_progress(today_client):
    client = today_client
    body = client.put(
        f"/api/day/{DAY}",
        json={
            "closed": True,
            "values": {
                "water": {
                    "glass_1": True,
                    "glass_2": True,
                    "glass_3": True,
                    "glass_4": False,
                }
            },
        },
    ).json()
    assert body["closed"] is True
    assert body["overall"]["status"] != "in_progress"
    assert body["scores"]["water"] == {"status": "yellow", "score": 0.5}  # not pending
    assert body["scores"]["wake"] == {"status": "red", "score": 0.0}  # missing -> red
    # workout rests (excluded): 0.5 / 9 = 0.0556
    assert body["overall"] == {"status": "red", "score": 0.0556}


# --- v1.1: migration from an old DB without the closed column ---------------


def test_migrates_old_db_without_closed_column(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE days (date TEXT PRIMARY KEY, values_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO days (date, values_json, updated_at) VALUES (?, ?, ?)",
        (FRIDAY, '{"wake":"07:00","vitamins":true}', "2026-12-18T21:00:00Z"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("LIFEOS_DB", str(path))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        # Migration ran on startup: GET works and reports closed=false.
        body = c.get(f"/api/day/{FRIDAY}").json()
        assert body["closed"] is False
        assert body["values"] == {"wake": "07:00", "vitamins": True}
        assert body["updated_at"] == "2026-12-18T21:00:00Z"
        assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
        assert body["overall"] == {"status": "none", "score": None}

        # The migrated row can be closed and reopened.
        res = c.put(f"/api/day/{FRIDAY}", json={"closed": True})
        assert res.status_code == 200
        assert res.json()["closed"] is True
        # 10 active scored items; workout rests (excluded): 2 greens + 7 reds
        # over 9 real scores = 0.2222.
        assert res.json()["overall"] == {"status": "red", "score": 0.2222}
        res = c.put(f"/api/day/{FRIDAY}", json={"closed": False})
        assert res.json()["closed"] is False

    conn = sqlite3.connect(path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(days)")]
        migrated = conn.execute(
            "SELECT user_id, closed, day_type FROM days WHERE date = ?", (FRIDAY,)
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
    assert migrated == ("default", 0, None)


# --- v1.2: weekends ----------------------------------------------------------


def test_weekend_off_api_open_and_closed(client):
    # Open Saturday: log work items anyway -> stored/returned, status off.
    body = client.put(
        f"/api/day/{SATURDAY}",
        json={
            "values": {
                "work_start": "09:00",
                "work_end": "17:30",
                "wake": "08:00",  # weekend rule: <=08:45 green
            }
        },
    ).json()
    assert body["closed"] is False
    assert body["values"]["work_start"] == "09:00"
    assert body["values"]["work_end"] == "17:30"
    assert body["scores"]["work_start"] == {"status": "off", "score": None}
    assert body["scores"]["work_end"] == {"status": "off", "score": None}
    assert body["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert body["overall"] == {"status": "none", "score": None}  # only wake is scored

    # Close Saturday: off items never become red; other missing scored items red.
    body = client.put(f"/api/day/{SATURDAY}", json={"closed": True}).json()
    assert body["closed"] is True
    assert body["values"]["work_start"] == "09:00"  # still stored/returned
    assert body["values"]["work_end"] == "17:30"
    assert body["scores"]["work_start"] == {"status": "off", "score": None}
    assert body["scores"]["work_end"] == {"status": "off", "score": None}
    assert body["scores"]["vitamins"] == {"status": "red", "score": 0.0}
    assert body["scores"]["water"] == {"status": "red", "score": 0.0}
    # 8 active scored items on Saturday (10 minus 2 off); workout rests:
    # 1 green + 6 reds over 7 real scores = 0.1429.
    assert body["overall"] == {"status": "red", "score": 0.1429}


def test_weekend_vs_weekday_wake_and_bedtime_api(client):
    # Saturday 12-19: weekend rules.
    sat = client.put(
        f"/api/day/{SATURDAY}",
        json={"values": {"wake": "09:30", "bedtime": "00:30"}},
    ).json()
    assert sat["scores"]["wake"] == {"status": "yellow", "score": 0.5}  # <=09:30
    assert sat["scores"]["bedtime"] == {"status": "green", "score": 1.0}  # <=00:30

    # Sunday 12-20: still weekend rules (logged date is Sunday).
    sun = client.put(
        f"/api/day/{SUNDAY}",
        json={"values": {"wake": "08:45", "bedtime": "01:00"}},
    ).json()
    assert sun["scores"]["wake"] == {"status": "green", "score": 1.0}  # <=08:45
    assert sun["scores"]["bedtime"] == {"status": "yellow", "score": 0.5}  # <=01:00

    # Monday 12-21: weekday rules unchanged.
    mon = client.put(
        f"/api/day/{DAY}",
        json={
            "values": {
                "wake": "09:30",
                "bedtime": "00:30",
                "work_start": "09:00",
                "work_end": "17:30",
            }
        },
    ).json()
    assert mon["scores"]["wake"] == {"status": "red", "score": 0.0}  # >07:45
    assert mon["scores"]["bedtime"] == {"status": "red", "score": 0.0}  # >00:15
    assert mon["scores"]["work_start"] == {"status": "green", "score": 1.0}
    assert mon["scores"]["work_end"] == {"status": "green", "score": 1.0}


def test_weekend_off_today_open_not_pending(weekend_today_client):
    client = weekend_today_client
    body = client.get(f"/api/day/{SUNDAY}").json()
    assert body["closed"] is False
    assert body["scores"]["work_start"] == {"status": "off", "score": None}
    assert body["scores"]["work_end"] == {"status": "off", "score": None}
    assert body["scores"]["wake"] == {"status": "none", "score": None}
    assert body["overall"] == {"status": "in_progress", "score": None}

    body = client.put(
        f"/api/day/{SUNDAY}",
        json={
            "values": {
                "work_start": "09:00",
                "wake": "09:00",  # 08:45 < t <= 09:30 weekend -> yellow
                "water": {"glass_1": True},  # red -> pending
            }
        },
    ).json()
    assert body["values"]["work_start"] == "09:00"
    assert body["scores"]["work_start"] == {"status": "off", "score": None}
    assert body["scores"]["wake"] == {"status": "yellow", "score": 0.5}
    assert body["scores"]["water"] == {"status": "pending", "score": None}
    assert body["overall"] == {"status": "in_progress", "score": None}  # 1 real score < 3


def test_range_weekend_and_weekday(client):
    client.put(
        f"/api/day/{SATURDAY}",
        json={
            "values": {"wake": "08:30", "bedtime": "00:15", "work_start": "10:00"},
            "closed": True,
        },
    )
    client.put(
        f"/api/day/{DAY}",
        json={"values": {"wake": "07:00", "work_start": "09:00"}},
    )
    days = client.get(f"/api/range?from={SATURDAY}&to={DAY}").json()["days"]
    assert [d["date"] for d in days] == [SATURDAY, SUNDAY, DAY]
    sat, sun, mon = days

    assert sat["closed"] is True
    assert sat["scores"]["work_start"] == {"status": "off", "score": None}
    assert sat["scores"]["work_end"] == {"status": "off", "score": None}
    assert sat["scores"]["wake"] == {"status": "green", "score": 1.0}
    assert sat["scores"]["bedtime"] == {"status": "green", "score": 1.0}
    assert sat["scores"]["vitamins"] == {"status": "red", "score": 0.0}
    assert sat["values"]["work_start"] == "10:00"  # stored even though off
    # Saturday closed: 8 active scored items; workout rests, so wake 1 +
    # bedtime 1 + 5 reds over 7 real scores = 0.2857.
    assert sat["overall"] == {"status": "red", "score": 0.2857}

    assert sun["logged"] is False and sun["closed"] is False
    assert sun["scores"]["work_start"] == {"status": "off", "score": None}
    assert sun["scores"]["wake"] == {"status": "none", "score": None}
    assert sun["overall"] == {"status": "none", "score": None}

    assert mon["closed"] is False
    assert mon["scores"]["work_start"] == {"status": "green", "score": 1.0}
    assert mon["scores"]["work_end"] == {"status": "none", "score": None}
    assert mon["scores"]["wake"] == {"status": "green", "score": 1.0}
    # 2 scored values on Monday -> overall none.
    assert mon["overall"] == {"status": "none", "score": None}
