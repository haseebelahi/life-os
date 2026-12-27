"""v2.3 weekly targets: scoring, day/range API and config validation."""

import json
import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, scoring
from app import main as main_module
from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_ITEMS = PROJECT_ROOT / "config" / "items.example.json"
FIXED_TODAY = "2030-01-01"

# Monday..Sunday weeks used below:
WEEK = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
        "2026-12-25", "2026-12-26", "2026-12-27"]


def gym_item(**extra):
    item = {
        "id": "gym",
        "label": "Gym",
        "section": "evening",
        "type": "bool",
        "rule": {"kind": "bool", "true": "green", "false": "red"},
        "weekly_target": 4,
    }
    item.update(extra)
    return item


# --- config validation ------------------------------------------------------


@pytest.mark.parametrize("target", [1, 2, 3, 4, 5, 6])
def test_weekly_target_valid_values(tmp_path, target):
    item = {
        "id": "gym",
        "label": "Gym",
        "section": "day",
        "type": "bool",
        "rule": {"kind": "bool", "true": "green", "false": "red"},
        "weekly_target": target,
    }
    path = tmp_path / "items.json"
    path.write_text(
        json.dumps({"weekend_days": ["sat", "sun"], "items": [item]}), encoding="utf-8"
    )
    cfg = config.load_config(path)
    assert cfg["items"][0]["weekly_target"] == target


@pytest.mark.parametrize(
    "bad",
    [0, 7, -1, 2.5, "4", True, False, None, [], {}],
)
def test_weekly_target_invalid_values_raise_config_error(tmp_path, bad):
    item = {
        "id": "gym",
        "label": "Gym",
        "section": "day",
        "type": "bool",
        "rule": {"kind": "bool", "true": "green", "false": "red"},
        "weekly_target": bad,
    }
    path = tmp_path / "items.json"
    path.write_text(
        json.dumps({"weekend_days": ["sat", "sun"], "items": [item]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="weekly_target"):
        config.load_config(path)


@pytest.mark.parametrize("item_type", ["time", "checklist", "choice", "scale"])
def test_weekly_target_only_allowed_on_bool_items(tmp_path, item_type):
    item = {
        "id": "gym",
        "label": "Gym",
        "section": "day",
        "type": item_type,
        "weekly_target": 4,
    }
    path = tmp_path / "items.json"
    path.write_text(
        json.dumps({"weekend_days": ["sat", "sun"], "items": [item]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="weekly_target"):
        config.load_config(path)


def test_example_config_has_weekly_target_on_workout():
    cfg = config.load_config(EXAMPLE_ITEMS)
    by_id = {item["id"]: item for item in cfg["items"]}
    assert by_id["workout"]["weekly_target"] == 4
    assert all(
        "weekly_target" not in item
        for item in cfg["items"]
        if item["id"] != "workout"
    )


# --- scoring: rest vs red, done, boundaries ---------------------------------


def test_target_4_misses_1_to_3_are_rest_and_4th_and_later_are_red():
    item = gym_item()
    # Each date closed with no value so every weekday is a miss.
    contexts = {
        WEEK[0]: {"values": {}, "closed": True, "day_type": None},
        WEEK[1]: {"values": {}, "closed": True, "day_type": None},
        WEEK[2]: {"values": {}, "closed": True, "day_type": None},
        WEEK[3]: {"values": {}, "closed": True, "day_type": None},
        WEEK[4]: {"values": {}, "closed": True, "day_type": None},
        WEEK[5]: {"values": {}, "closed": True, "day_type": None},
    }
    expected = ["rest", "rest", "rest", "red", "red", "red", "red"]
    for i, iso in enumerate(WEEK):
        result = scoring.score_item(
            item, None, iso, closed=True, week_context=contexts
        )
        assert result["status"] == expected[i], (iso, result)
        if result["status"] == "rest":
            assert result["score"] is None
        else:
            assert result["score"] == 0.0

    # A miss on an open day (explicit false) follows the same sequence.
    week_values = {}
    for iso in WEEK:
        week_values[iso] = {"values": {"gym": False}, "closed": False, "day_type": None}
    for i, iso in enumerate(WEEK[:4]):
        result = scoring.score_item(
            item, False, iso, week_context=week_values
        )
        assert result["status"] == ["rest", "rest", "rest", "red"][i]


def test_done_is_green_even_after_red_misses():
    item = gym_item()
    context = {
        WEEK[0]: {"values": {"gym": False}, "closed": False, "day_type": None},
        WEEK[1]: {"values": {"gym": False}, "closed": False, "day_type": None},
        WEEK[2]: {"values": {"gym": False}, "closed": False, "day_type": None},
        WEEK[3]: {"values": {"gym": False}, "closed": False, "day_type": None},
    }
    # 4th miss on Thursday is red.
    assert scoring.score_item(item, False, WEEK[3], week_context=context) == {
        "status": "red",
        "score": 0.0,
    }
    # Doing it on Friday is green regardless of the earlier red misses.
    assert scoring.score_item(item, True, WEEK[4], week_context=context) == {
        "status": "green",
        "score": 1.0,
    }
    # Later misses are red too (5th+).
    context[WEEK[4]] = {"values": {"gym": True}, "closed": False, "day_type": None}
    assert scoring.score_item(item, False, WEEK[5], week_context=context) == {
        "status": "red",
        "score": 0.0,
    }


def test_week_boundary_sunday_to_monday_resets_misses():
    item = gym_item()
    sunday_context = {
        iso: {"values": {"gym": False}, "closed": False, "day_type": None}
        for iso in WEEK[:6]
    }
    assert scoring.score_item(item, False, WEEK[6], week_context=sunday_context) == {
        "status": "red",
        "score": 0.0,
    }
    # Next Monday is a fresh week: the previous week's misses do not carry over.
    next_monday = "2026-12-28"
    assert scoring.week_bounds(next_monday) == ("2026-12-28", "2027-01-03")
    assert scoring.score_item(
        item,
        False,
        next_monday,
        week_context={
            **sunday_context,
            WEEK[6]: {"values": {"gym": False}, "closed": False, "day_type": None},
        },
    ) == {"status": "rest", "score": None}
    # Rest days are back to 3 for the new week.
    _, info = scoring._score_weekly_item(
        item,
        next_monday,
        {"gym": False},
        week_context={**sunday_context, WEEK[6]: {"values": {"gym": False}, "closed": False, "day_type": None}},
    )
    assert info == {"done": 0, "target": 4, "rests_left": 2}


def test_year_boundary_week_runs_monday_to_sunday():
    item = gym_item()
    assert scoring.week_dates("2027-01-01") == [
        "2026-12-28",
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
        "2027-01-01",
        "2027-01-02",
        "2027-01-03",
    ]
    contexts = {
        "2026-12-28": {"values": {"gym": False}, "closed": False, "day_type": None},
        "2026-12-29": {"values": {"gym": False}, "closed": False, "day_type": None},
        "2026-12-30": {"values": {"gym": False}, "closed": False, "day_type": None},
    }
    # 4th miss falls on New Year's Eve.
    assert scoring.score_item(item, False, "2026-12-31", week_context=contexts)["status"] == "red"
    assert scoring.score_item(item, False, "2027-01-01", week_context=contexts)["status"] == "red"
    contexts["2026-12-31"] = {"values": {"gym": False}, "closed": False, "day_type": None}
    assert scoring.score_item(item, True, "2027-01-01", week_context=contexts) == {
        "status": "green",
        "score": 1.0,
    }
    # New week starting 2027-01-04 resets.
    assert scoring.score_item(item, False, "2027-01-04", week_context=contexts) == {
        "status": "rest",
        "score": None,
    }


def test_open_untouched_days_are_not_counted():
    item = gym_item()
    context = {
        WEEK[0]: {"values": {"gym": False}, "closed": False, "day_type": None},
        # Tuesday/Saturday open untouched: neither done nor missed.
        WEEK[1]: {"values": {}, "closed": False, "day_type": None},
        WEEK[2]: {"values": {"gym": False}, "closed": False, "day_type": None},
    }
    # Tuesday open untouched -> none, not a miss.
    assert scoring.score_item(item, None, WEEK[1], week_context=context) == {
        "status": "none",
        "score": None,
    }
    # Wednesday is only the 2nd miss (not 3rd): rests_left is 1, not 0.
    _, info = scoring._score_weekly_item(
        item, WEEK[2], {"gym": False}, week_context=context
    )
    assert info == {"done": 0, "target": 4, "rests_left": 1}
    # Wednesday status is rest.
    assert scoring.score_item(item, False, WEEK[2], week_context=context)["status"] == "rest"


def test_explicit_false_on_open_day_is_counted():
    item = gym_item()
    context = {}
    for i, iso in enumerate(WEEK[:3]):
        context[iso] = {"values": {"gym": False}, "closed": False, "day_type": None}
    # Monday, Tuesday, Wednesday open explicit false = 3 misses -> 0 rests left.
    for i, iso in enumerate(WEEK[:3]):
        result, info = scoring._score_weekly_item(item, iso, {"gym": False}, week_context=context)
        assert result["status"] == "rest"
        assert info["rests_left"] == 2 - i
    # Thursday open explicit false is the 4th miss -> red, rests_left clamped at 0.
    result, info = scoring._score_weekly_item(
        item, WEEK[3], {"gym": False}, week_context=context
    )
    assert result == {"status": "red", "score": 0.0}
    assert info == {"done": 0, "target": 4, "rests_left": 0}
    # Sunday closed untouched extra miss also stays at 0.
    context[WEEK[3]] = {"values": {"gym": False}, "closed": False, "day_type": None}
    _, info_sun = scoring._score_weekly_item(
        item, WEEK[6], {}, closed=True, week_context=context
    )
    assert info_sun["rests_left"] == 0


def test_rest_excluded_from_overall():
    items = [
        {
            "id": name,
            "label": name,
            "section": "day",
            "type": "bool",
            "rule": {"kind": "bool", "true": "green", "false": "red"},
        }
        for name in ("a", "b", "c")
    ] + [gym_item()]
    values = {"a": True, "b": True, "c": False, "gym": False}
    scores, overall = scoring.score_day(items, values, WEEK[0])
    assert scores["gym"] == {"status": "rest", "score": None}
    # Overall only averages a, b, c = 2/3 = 0.6667 (a rest would drag it to 0.5).
    assert overall == {"status": "yellow", "score": 0.6667}

    # Rest days are excluded from completion too: only 2 real scores -> none.
    scores2, overall2 = scoring.score_day(
        items, {"a": True, "b": True, "gym": False}, WEEK[0]
    )
    assert scores2["gym"]["status"] == "rest"
    assert overall2 == {"status": "none", "score": None}


def test_off_and_inactive_days_are_ignored_for_weekly_items():
    item = gym_item(
        active_from="2026-12-22",
        weekend="off",
    )
    ctx = {
        # Monday inactive, Wednesday false, Saturday off (weekend default off).
        WEEK[0]: {"values": {"gym": False}, "closed": True, "day_type": None},
        WEEK[2]: {"values": {"gym": False}, "closed": False, "day_type": None},
        WEEK[5]: {"values": {"gym": False}, "closed": True, "day_type": None},
    }
    # Monday before active_from -> inactive.
    assert scoring.score_item(item, False, WEEK[0], weekend_days=["sat", "sun"], week_context=ctx) == {
        "status": "inactive",
        "score": None,
    }
    # Saturday weekend off -> off; ignored and not a miss.
    assert scoring.score_item(item, False, WEEK[5], weekend_days=["sat", "sun"], week_context=ctx) == {
        "status": "off",
        "score": None,
    }
    # Wednesday's only counted miss is #1 -> rest with 2 left, despite Mon+Sat.
    result, info = scoring._score_weekly_item(
        item, WEEK[2], {"gym": False}, weekend_days=["sat", "sun"], week_context=ctx
    )
    assert result == {"status": "rest", "score": None}
    assert info == {"done": 0, "target": 4, "rests_left": 2}


def test_items_without_weekly_target_scored_exactly_as_before():
    item = {
        "id": "vitamins",
        "label": "Vitamins",
        "section": "morning",
        "type": "bool",
        "rule": {"kind": "bool", "true": "green", "false": "red"},
    }
    assert scoring.weekly_target_of(item) is None
    assert scoring.score_item(item, True, WEEK[0]) == {"status": "green", "score": 1.0}
    assert scoring.score_item(item, False, WEEK[0]) == {"status": "red", "score": 0.0}
    assert scoring.score_item(item, None, WEEK[0], closed=True) == {
        "status": "red",
        "score": 0.0,
    }
    # With 4 prior misses in the week, a plain bool False is still red (not rest).
    ctx = {
        iso: {"values": {"vitamins": False}, "closed": False, "day_type": None}
        for iso in WEEK[:4]
    }
    assert scoring.score_item(item, False, WEEK[4], week_context=ctx) == {
        "status": "red",
        "score": 0.0,
    }
    assert scoring.weekly_summary(
        [item], WEEK[0], {"vitamins": True}
    ) == {}


# --- API: day endpoint, weekly info -----------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "weekly.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        yield c


def test_day_response_adds_weekly_info(client):
    body = client.get(f"/api/day/{WEEK[0]}").json()
    assert body["weekly"] == {"workout": {"done": 0, "target": 4, "rests_left": 3}}

    body = client.put(
        f"/api/day/{WEEK[0]}", json={"values": {"workout": True}}
    ).json()
    assert body["scores"]["workout"] == {"status": "green", "score": 1.0}
    assert body["weekly"]["workout"] == {"done": 1, "target": 4, "rests_left": 3}

    body = client.put(
        f"/api/day/{WEEK[1]}", json={"values": {"workout": False}}
    ).json()
    assert body["scores"]["workout"] == {"status": "rest", "score": None}
    assert body["weekly"]["workout"] == {"done": 1, "target": 4, "rests_left": 2}


def test_day_response_weekly_empty_when_no_weekly_items(tmp_path, monkeypatch):
    items_path = tmp_path / "nos-weekly.json"
    items_path.write_text(
        json.dumps(
            {
                "weekend_days": ["sat", "sun"],
                "items": [
                    {
                        "id": "vitamins",
                        "label": "Vitamins",
                        "section": "morning",
                        "type": "bool",
                        "rule": {"kind": "bool", "true": "green", "false": "red"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIFEOS_ITEMS", str(items_path))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "no-weekly.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)
    with TestClient(app) as c:
        body = c.get(f"/api/day/{WEEK[0]}").json()
        assert body["weekly"] == {}
        assert body["scores"]["vitamins"] == {"status": "none", "score": None}


def test_closing_and_reopening_earlier_day_changes_later_day_status(client):
    # Monday open untouched initially: not a miss.
    client.put(f"/api/day/{WEEK[1]}", json={"values": {"workout": False}})
    client.put(f"/api/day/{WEEK[2]}", json={"values": {"workout": False}})
    client.put(f"/api/day/{WEEK[3]}", json={"values": {"workout": False}})
    # Tuesday/Wednesday/Thursday are misses #1..#3 while Monday is open untouched.
    thu = client.get(f"/api/day/{WEEK[3]}").json()
    assert thu["scores"]["workout"] == {"status": "rest", "score": None}
    assert thu["weekly"]["workout"] == {"done": 0, "target": 4, "rests_left": 0}

    # Closing Monday makes Monday the 1st miss -> Thursday becomes the 4th miss (red).
    client.put(f"/api/day/{WEEK[0]}", json={"closed": True})
    thu = client.get(f"/api/day/{WEEK[3]}").json()
    assert thu["scores"]["workout"] == {"status": "red", "score": 0.0}
    assert thu["weekly"]["workout"] == {"done": 0, "target": 4, "rests_left": 0}
    # Earlier days reflect the same shift.
    mon = client.get(f"/api/day/{WEEK[0]}").json()
    assert mon["scores"]["workout"] == {"status": "rest", "score": None}

    # Reopening Monday removes that miss again -> Thursday returns to rest.
    client.put(f"/api/day/{WEEK[0]}", json={"closed": False})
    thu = client.get(f"/api/day/{WEEK[3]}").json()
    assert thu["scores"]["workout"] == {"status": "rest", "score": None}
    mon = client.get(f"/api/day/{WEEK[0]}").json()
    assert mon["scores"]["workout"] == {"status": "none", "score": None}


def test_range_starting_midweek_matches_day_endpoint_for_every_date(client):
    # Build a mixed week: misses, done, closed, open untouched.
    client.put(f"/api/day/{WEEK[0]}", json={"closed": True})                      # miss 1
    client.put(f"/api/day/{WEEK[1]}", json={"values": {"workout": True}})         # done
    client.put(f"/api/day/{WEEK[2]}", json={"closed": True})                      # miss 2
    client.put(f"/api/day/{WEEK[3]}", json={"values": {"workout": False}})        # miss 3
    # Friday left open untouched (neither done nor miss).
    client.put(f"/api/day/{WEEK[5]}", json={"closed": True})                      # miss 4 -> red
    client.put(f"/api/day/{WEEK[6]}", json={"values": {"workout": True}})         # green

    expected_statuses = ["rest", "green", "rest", "rest", "none", "red", "green"]
    day_bodies = {}
    for iso, expected in zip(WEEK, expected_statuses):
        day = client.get(f"/api/day/{iso}").json()
        assert day["scores"]["workout"]["status"] == expected, iso
        day_bodies[iso] = day

    # Range starts midweek (Wed) yet must see Mon/Tue; also check ranges
    # starting later (Thu, Fri) which rely on days outside the range entirely.
    for start_idx in (2, 3, 4):
        start, end = WEEK[start_idx], WEEK[6]
        days = client.get(f"/api/range?from={start}&to={end}").json()["days"]
        assert [d["date"] for d in days] == WEEK[start_idx:]
        for row in days:
            iso = row["date"]
            assert row["scores"] == day_bodies[iso]["scores"], (start_idx, iso)
            assert row["overall"] == day_bodies[iso]["overall"], (start_idx, iso)
            assert row["closed"] == day_bodies[iso]["closed"]

    # Weekly info for each day up to the date.
    assert day_bodies[WEEK[0]]["weekly"]["workout"] == {
        "done": 0, "target": 4, "rests_left": 2
    }
    assert day_bodies[WEEK[3]]["weekly"]["workout"] == {
        "done": 1, "target": 4, "rests_left": 0
    }
    assert day_bodies[WEEK[6]]["weekly"]["workout"] == {
        "done": 2, "target": 4, "rests_left": 0
    }


def test_range_across_year_boundary_matches_day_endpoint(client):
    client.put("/api/day/2026-12-28", json={"values": {"workout": False}})
    client.put("/api/day/2026-12-29", json={"values": {"workout": False}})
    client.put("/api/day/2026-12-30", json={"values": {"workout": False}})
    client.put("/api/day/2026-12-31", json={"values": {"workout": False}})
    days = client.get(
        "/api/range?from=2026-12-30&to=2027-01-03"
    ).json()["days"]
    assert [d["date"] for d in days] == [
        "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"
    ]
    # 3rd miss rest, 4th miss red, then open untouched days none.
    assert days[0]["scores"]["workout"]["status"] == "rest"
    assert days[1]["scores"]["workout"]["status"] == "red"
    assert days[2]["scores"]["workout"]["status"] == "none"
    assert days[3]["scores"]["workout"]["status"] == "none"
    # Monday 2027-01-04 is a new week.
    mon = client.get("/api/day/2027-01-04").json()
    assert mon["weekly"]["workout"] == {"done": 0, "target": 4, "rests_left": 3}


# --- API: per-user isolation ------------------------------------------------


def test_per_user_isolation_of_weekly_scoring(tmp_path, monkeypatch):
    items_path = tmp_path / "weekly-items.json"
    items_path.write_text(
        json.dumps(
            {
                "weekend_days": ["sat", "sun"],
                "items": [gym_item()],
            }
        ),
        encoding="utf-8",
    )
    users_path = tmp_path / "users.json"
    users_path.write_text(
        json.dumps(
            {
                "users": [
                    {"id": "alex", "name": "Alex", "items": "weekly-items.json"},
                    {"id": "sam", "name": "Sam", "items": "weekly-items.json"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "multi-weekly.db"))
    monkeypatch.setattr(main_module, "current_today", lambda: FIXED_TODAY)

    with TestClient(app) as c:
        alex = c.post("/api/session", json={"user_id": "alex", "pin": "1234"}).json()["token"]
        sam = c.post("/api/session", json={"user_id": "sam", "pin": "2468"}).json()["token"]
        ah = {"Authorization": f"Bearer {alex}"}
        sh = {"Authorization": f"Bearer {sam}"}

        # Alex has 4 misses by Thursday -> Thursday red, 0 rests left.
        for iso in WEEK[:4]:
            c.put(f"/api/day/{iso}", json={"values": {"gym": False}}, headers=ah)
        alex_thu = c.get(f"/api/day/{WEEK[3]}", headers=ah).json()
        assert alex_thu["scores"]["gym"] == {"status": "red", "score": 0.0}
        assert alex_thu["weekly"]["gym"] == {
            "done": 0, "target": 4, "rests_left": 0
        }

        # Sam has only one completed day and one miss; Alex's history must not leak.
        c.put(f"/api/day/{WEEK[0]}", json={"values": {"gym": True}}, headers=sh)
        c.put(f"/api/day/{WEEK[1]}", json={"values": {"gym": False}}, headers=sh)
        sam_thu = c.get(f"/api/day/{WEEK[3]}", headers=sh).json()
        assert sam_thu["scores"]["gym"] == {"status": "none", "score": None}
        assert sam_thu["weekly"]["gym"] == {
            "done": 1, "target": 4, "rests_left": 2
        }
        sam_mon = c.get(f"/api/day/{WEEK[0]}", headers=sh).json()
        assert sam_mon["scores"]["gym"] == {"status": "green", "score": 1.0}
        assert sam_mon["weekly"]["gym"] == {
            "done": 1, "target": 4, "rests_left": 3
        }

        # Sam closing his earlier Monday must not change Alex's Thursday.
        c.put(f"/api/day/{WEEK[0]}", json={"closed": False}, headers=sh)
        alex_thu_again = c.get(f"/api/day/{WEEK[3]}", headers=ah).json()
        assert alex_thu_again["scores"]["gym"] == {"status": "red", "score": 0.0}
        assert alex_thu_again["weekly"]["gym"] == {
            "done": 0, "target": 4, "rests_left": 0
        }

        # Range endpoint is per user too.
        sam_range = c.get(
            f"/api/range?from={WEEK[0]}&to={WEEK[3]}", headers=sh
        ).json()["days"]
        assert [d["scores"]["gym"]["status"] for d in sam_range] == [
            "green", "rest", "none", "none"
        ]
        alex_range = c.get(
            f"/api/range?from={WEEK[0]}&to={WEEK[3]}", headers=ah
        ).json()["days"]
        assert [d["scores"]["gym"]["status"] for d in alex_range] == [
            "rest", "rest", "rest", "red"
        ]


def test_seed_demo_generates_sensible_weekly_target_values(tmp_path):
    db_path = tmp_path / "seed-weekly.db"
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
            "35",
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
        rows = {
            date: (json.loads(values), bool(closed), day_type)
            for date, values, closed, day_type in conn.execute(
                "SELECT date, values_json, closed, day_type FROM days ORDER BY date"
            )
        }
    finally:
        conn.close()

    cfg = config.load_config(EXAMPLE_ITEMS)
    item = next(i for i in cfg["items"] if i["id"] == "workout")
    target = item["weekly_target"]
    weeks = defaultdict(list)
    for iso in rows:
        monday, _ = scoring.week_bounds(iso)
        weeks[monday].append(iso)
    assert len(weeks) == 5

    statuses = []
    for monday, dates in sorted(weeks.items()):
        done = sum(1 for d in dates if rows[d][0].get("workout") is True)
        misses = sum(1 for d in dates if rows[d][0].get("workout") is False)
        untouched = sum(1 for d in dates if rows[d][0].get("workout") is None)
        # Sensible weekly habit: full seeded weeks finish right around the
        # target (target or one short), with explicit rest/miss days; today's
        # open partial row may leave the item untouched.
        assert done in (target - 1, target), (monday, done)
        assert misses == len(dates) - done - untouched, (monday, done, misses)
        assert untouched <= 1
        for iso in dates:
            values, closed, day_type = rows[iso]
            week_ctx = {
                x: {
                    "values": rows[x][0],
                    "closed": rows[x][1],
                    "day_type": rows[x][2],
                }
                for x in scoring.week_dates(iso)
                if x in rows
            }
            result = scoring.score_item(
                item,
                values.get("workout"),
                iso,
                closed=closed,
                weekend_days=cfg["weekend_days"],
                day_type=day_type,
                week_context=week_ctx,
            )
            statuses.append(result["status"])

    # Seeded history exercises green, neutral rest and untouched open days.
    assert "green" in statuses
    assert "rest" in statuses
