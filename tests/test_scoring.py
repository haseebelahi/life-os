"""Tests for the data-driven scoring rules (app/scoring.py + example config)."""

import pytest

from app import config, scoring

CONFIG = config.load_config()
ITEMS = CONFIG["items"]
WEEKEND_DAYS = CONFIG["weekend_days"]
BY_ID = {item["id"]: item for item in ITEMS}

# Weekday Monday (all example items active); weekend dates are Saturday/Sunday.
DAY = "2026-12-21"
FRIDAY = "2026-12-18"
SATURDAY = "2026-12-19"
SUNDAY = "2026-12-20"
BEFORE_ACTIVE = "2026-11-19"  # Thursday, before physio active_from
ACTIVE_FROM = "2026-11-20"  # Friday


def score(item_id: str, value, day: str = DAY) -> dict:
    return scoring.score_item(BY_ID[item_id], value, day, weekend_days=WEEKEND_DAYS)


def score_closed(item_id: str, value, day: str = DAY) -> dict:
    return scoring.score_item(
        BY_ID[item_id], value, day, closed=True, weekend_days=WEEKEND_DAYS
    )


def score_today(item_id: str, value, day: str = DAY) -> dict:
    return scoring.score_item(
        BY_ID[item_id], value, day, is_today=True, weekend_days=WEEKEND_DAYS
    )


# --- config sanity -----------------------------------------------------------


def test_items_config_shape():
    ids = [item["id"] for item in ITEMS]
    assert ids == [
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
    for item in ITEMS:
        assert item["section"] in {"morning", "day", "evening", "reflection"}
        assert item["label"]
        assert "kind" in item["rule"]
    assert [item["id"] for item in ITEMS if item["section"] == "morning"] == [
        "bedtime",
        "wake",
        "work_start",
        "vitamins",
        "physio",
    ]
    # Types cover every supported type.
    assert {item["type"] for item in ITEMS} == {
        "time",
        "bool",
        "checklist",
        "meal_levels",
        "choice",
        "scale",
        "text",
    }
    # Rule kinds cover every supported kind.
    assert {item["rule"]["kind"] for item in ITEMS} == {
        "time_max",
        "time_range",
        "checklist_count",
        "bool",
        "points_sum",
        "choice",
        "unscored",
    }
    assert CONFIG["weekend_days"] == ["sat", "sun"]
    assert BY_ID["work_start"]["weekend"] == "off"
    assert BY_ID["work_end"]["weekend"] == "off"
    assert BY_ID["wake"]["weekend"] == {
        "target": "08:30",
        "rule": {"kind": "time_max", "green_max": "08:45", "yellow_max": "09:30"},
    }
    assert BY_ID["bedtime"]["weekend"] == {
        "target": "00:30",
        "rule": {
            "kind": "time_max",
            "green_max": "00:30",
            "yellow_max": "01:00",
            "wrap_before": "12:00",
        },
    }
    assert BY_ID["physio"]["active_from"] == "2026-11-20"
    for item_id in ("water", "physio", "family_time"):
        for opt in BY_ID[item_id]["options"]:
            assert opt["id"] == opt["id"].lower()
            assert " " not in opt["id"] and opt["label"]
    assert [opt["id"] for opt in BY_ID["water"]["options"]] == [
        "glass_1",
        "glass_2",
        "glass_3",
        "glass_4",
    ]
    assert [m["id"] for m in BY_ID["sugar"]["meals"]] == [
        "breakfast",
        "lunch",
        "dinner",
        "snacks",
    ]
    assert [lvl["id"] for lvl in BY_ID["sugar"]["levels"]] == ["none", "some", "heavy"]
    for item_id in ("stress", "energy", "mood", "note"):
        assert BY_ID[item_id].get("scored", True) is False


# --- time_max (wake, work_start, bedtime) -----------------------------------


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("06:30", "green"),
        ("07:15", "green"),
        ("07:16", "yellow"),
        ("07:45", "yellow"),
        ("07:46", "red"),
        ("10:00", "red"),
    ],
)
def test_wake_time_max_weekday(value, status):
    assert score("wake", value)["status"] == status


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("08:30", "green"),
        ("09:15", "green"),
        ("09:16", "yellow"),
        ("09:45", "yellow"),
        ("09:46", "red"),
    ],
)
def test_work_start_time_max(value, status):
    assert score("work_start", value)["status"] == status


def test_time_score_values():
    assert score("wake", "07:00") == {"status": "green", "score": 1.0}
    assert score("wake", "07:30") == {"status": "yellow", "score": 0.5}
    assert score("wake", "09:00") == {"status": "red", "score": 0.0}


# --- bedtime after-midnight handling (weekday) -------------------------------


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("22:00", "green"),
        ("23:30", "green"),
        ("23:45", "yellow"),
        ("00:00", "yellow"),
        ("00:15", "yellow"),
        ("00:16", "red"),
        ("01:00", "red"),
        ("05:59", "red"),
    ],
)
def test_bedtime_after_midnight(value, status):
    assert score("bedtime", value)["status"] == status


# --- time_range (work_end) ---------------------------------------------------


@pytest.mark.parametrize(
    ("value", "status"),
    [
        ("17:00", "green"),
        ("17:30", "green"),
        ("18:00", "green"),
        ("16:30", "yellow"),
        ("16:59", "yellow"),
        ("18:01", "yellow"),
        ("18:45", "yellow"),
        ("16:29", "red"),
        ("18:46", "red"),
        ("12:00", "red"),
    ],
)
def test_work_end_time_range(value, status):
    assert score("work_end", value)["status"] == status


# --- checklist_count (water, physio) ----------------------------------------


def _water(n: int) -> dict:
    ids = ["glass_1", "glass_2", "glass_3", "glass_4"]
    return {opt: i < n for i, opt in enumerate(ids)}


@pytest.mark.parametrize(
    ("count", "status"),
    [(4, "green"), (3, "yellow"), (2, "red"), (1, "red"), (0, "red")],
)
def test_water_checklist_count(count, status):
    result = score("water", _water(count))
    assert result["status"] == status
    assert result["score"] == scoring.STATUS_SCORES[status]


def test_checklist_partial_ticks_are_valid_values():
    # Missing keys count as false, but a partially filled object is a value.
    assert (
        score("water", {"glass_1": True, "glass_2": True, "glass_3": True})["status"]
        == "yellow"
    )
    assert score("water", {"glass_1": True})["status"] == "red"
    assert score("water", {"glass_1": False, "glass_2": False})["status"] == "red"


def test_checklist_empty_object_is_none():
    assert score("water", {}) == {"status": "none", "score": None}
    assert score("physio", {}) == {"status": "none", "score": None}


def test_physio_checklist_count():
    both = {"stretch": True, "strengthen": True}
    one = {"stretch": True, "strengthen": False}
    none_ticked = {"stretch": False, "strengthen": False}
    assert score("physio", both)["status"] == "green"
    assert score("physio", one)["status"] == "yellow"
    assert score("physio", none_ticked)["status"] == "red"


# --- bool items -------------------------------------------------------------


def test_bool_items():
    # Plain bool item without weekly_target (vitamins): scored exactly as before.
    assert score("vitamins", True) == {"status": "green", "score": 1.0}
    assert score("vitamins", False) == {"status": "red", "score": 0.0}
    assert score("vitamins", None) == {"status": "none", "score": None}
    # Weekly-target bool (workout, target 4): done -> green; first miss is a rest.
    assert score("workout", True) == {"status": "green", "score": 1.0}
    assert score("workout", False) == {"status": "rest", "score": None}
    assert score("workout", None) == {"status": "none", "score": None}


# --- active_from (physio) ---------------------------------------------------


def test_physio_scoring_and_active_range():
    both = {"stretch": True, "strengthen": True}
    one = {"stretch": True, "strengthen": False}
    none_ticked = {"stretch": False, "strengthen": False}

    # Before active_from: inactive, even when values are supplied.
    assert score("physio", both, BEFORE_ACTIVE) == {"status": "inactive", "score": None}
    assert score("physio", None, BEFORE_ACTIVE) == {"status": "inactive", "score": None}

    # On and after active_from: scored normally.
    assert score("physio", both, ACTIVE_FROM)["status"] == "green"
    assert score("physio", one, ACTIVE_FROM)["status"] == "yellow"
    assert score("physio", none_ticked, ACTIVE_FROM)["status"] == "red"
    assert score("physio", both, DAY)["status"] == "green"
    assert score("physio", None, ACTIVE_FROM) == {"status": "none", "score": None}
    assert score("physio", None, DAY) == {"status": "none", "score": None}


def test_active_to_boundary():
    item = dict(BY_ID["vitamins"], active_to="2026-11-20")
    assert scoring.score_item(item, True, "2026-11-20", weekend_days=WEEKEND_DAYS)["status"] == "green"
    assert scoring.score_item(item, True, "2026-11-21", weekend_days=WEEKEND_DAYS)["status"] == "inactive"


# --- meal_levels / sugar points ----------------------------------------------


def test_sugar_points():
    def sugar(**levels):
        base = {"breakfast": "none", "lunch": "none", "dinner": "none", "snacks": "none"}
        base.update(levels)
        return base

    # level_points: none -> 0, some -> 1, heavy -> 2; green <= 2, yellow <= 4, red >= 5
    assert score("sugar", sugar())["status"] == "green"  # 0
    assert score("sugar", sugar(breakfast="some"))["status"] == "green"  # 1
    assert score("sugar", sugar(breakfast="heavy"))["status"] == "green"  # 2
    assert score("sugar", sugar(lunch="some", dinner="some"))["status"] == "green"  # 2
    assert score("sugar", sugar(breakfast="heavy", lunch="some"))["status"] == "yellow"  # 3
    assert score("sugar", sugar(breakfast="heavy", lunch="heavy"))["status"] == "yellow"  # 4
    assert score("sugar", sugar(breakfast="heavy", lunch="heavy", dinner="some"))["status"] == "red"  # 5
    assert score(
        "sugar",
        sugar(breakfast="heavy", lunch="heavy", dinner="heavy", snacks="heavy"),
    )["status"] == "red"  # 8
    assert score("sugar", {}) == {"status": "none", "score": None}
    # Partial meal maps sum only the meals provided (missing meals = 0 points).
    assert score("sugar", {"breakfast": "heavy"})["status"] == "green"
    assert score("sugar", {"breakfast": "heavy", "lunch": "heavy"})["status"] == "yellow"
    assert score("sugar", {"breakfast": "heavy", "lunch": "heavy", "dinner": "some"})["status"] == "red"


# --- choice (family_time) ---------------------------------------------------


@pytest.mark.parametrize(
    ("value", "status"),
    [("good", "green"), ("some", "yellow"), ("none", "red")],
)
def test_family_time_choice(value, status):
    assert score("family_time", value) == {"status": status, "score": scoring.STATUS_SCORES[status]}


# --- unscored items (scale, text) -------------------------------------------


def test_unscored_items_are_tracked_not_scored():
    for item_id, value in [("stress", 4), ("energy", 2), ("mood", 3), ("note", "hello")]:
        assert score(item_id, value) == {"status": "none", "score": None}
        assert score(item_id, None) == {"status": "none", "score": None}


# --- missing != failed ------------------------------------------------------


def test_missing_value_is_none_not_red():
    for item in ITEMS:
        result = score(item["id"], None)
        expected = "none" if scoring.is_active(item, DAY) else "inactive"
        assert result == {"status": expected, "score": None}


def test_score_day_unlogged_day():
    scores, overall = scoring.score_day(ITEMS, {}, DAY, weekend_days=WEEKEND_DAYS)
    assert set(scores) == set(BY_ID)
    assert all(entry == {"status": "none", "score": None} for entry in scores.values())
    assert overall == {"status": "none", "score": None}


def test_score_day_partial_day_does_not_penalise_missing_items():
    values = {"wake": "07:00", "vitamins": False}
    scores, overall = scoring.score_day(ITEMS, values, DAY, weekend_days=WEEKEND_DAYS)
    assert scores["wake"]["status"] == "green"
    assert scores["vitamins"]["status"] == "red"
    assert scores["water"] == {"status": "none", "score": None}
    assert scores["sugar"] == {"status": "none", "score": None}
    # Only two scored values -> overall none.
    assert overall == {"status": "none", "score": None}


# --- overall score ----------------------------------------------------------


def test_overall_requires_at_least_three_values():
    two = {"wake": "07:00", "vitamins": True}
    assert scoring.score_day(ITEMS, two, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "none",
        "score": None,
    }

    # Unscored items do not count toward the three-value minimum.
    two_plus_unscored = dict(two, stress=3, energy=4, mood=5, note="x")
    assert scoring.score_day(ITEMS, two_plus_unscored, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "none",
        "score": None,
    }

    three = dict(two, workout=True)
    scores, overall = scoring.score_day(ITEMS, three, DAY, weekend_days=WEEKEND_DAYS)
    assert overall == {"status": "green", "score": 1.0}


def test_overall_thresholds():
    # 1 + 0.5 + 0 = 0.5 -> red
    red_values = {"wake": "07:30", "vitamins": True, "family_time": "none"}
    assert scoring.score_day(ITEMS, red_values, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "red",
        "score": 0.5,
    }

    # 1 + 1 + 0 = 0.6667 -> yellow (>= 0.55)
    yellow_values = {"wake": "07:00", "vitamins": True, "family_time": "none"}
    assert scoring.score_day(ITEMS, yellow_values, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "yellow",
        "score": 0.6667,
    }

    # 3 greens = 1.0 -> green
    green_values = {"wake": "07:00", "vitamins": True, "workout": True}
    assert scoring.score_day(ITEMS, green_values, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "green",
        "score": 1.0,
    }

    # Exactly 0.8 (4 green + 1 red) -> green
    boundary_green = {
        "wake": "07:00",
        "vitamins": True,
        "workout": True,
        "family_time": "good",
        "water": _water(2),
    }
    assert scoring.score_day(ITEMS, boundary_green, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "green",
        "score": 0.8,
    }

    # 0.3333 is below 0.55 -> red
    boundary_red = {"wake": "07:00", "vitamins": False, "family_time": "none"}
    assert scoring.score_day(ITEMS, boundary_red, DAY, weekend_days=WEEKEND_DAYS)[1] == {
        "status": "red",
        "score": 0.3333,
    }


def test_overall_excludes_inactive_items():
    # Before physio active_from: physio inactive; only 2 scored values -> overall none.
    values = {
        "physio": {"stretch": True, "strengthen": True},
        "wake": "07:00",
        "vitamins": True,
    }
    scores, overall = scoring.score_day(
        ITEMS, values, BEFORE_ACTIVE, weekend_days=WEEKEND_DAYS
    )
    assert scores["physio"] == {"status": "inactive", "score": None}
    assert overall == {"status": "none", "score": None}

    # On active_from: 3 scored values -> overall green.
    scores, overall = scoring.score_day(
        ITEMS, values, ACTIVE_FROM, weekend_days=WEEKEND_DAYS
    )
    assert scores["physio"]["status"] == "green"
    assert overall == {"status": "green", "score": 1.0}


def test_thresholds_are_read_from_item_data():
    # Tweaking thresholds in the item dict changes the result, no code change.
    custom = dict(
        BY_ID["wake"], rule={"kind": "time_max", "green_max": "06:00", "yellow_max": "06:30"}
    )
    assert scoring.score_item(custom, "07:00", DAY, weekend_days=WEEKEND_DAYS)["status"] == "red"
    assert scoring.score_item(custom, "06:15", DAY, weekend_days=WEEKEND_DAYS)["status"] == "yellow"


# --- v1.1: closed days ------------------------------------------------------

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


def test_closed_day_missing_scored_items_are_red():
    for item_id in SCORED_ITEM_IDS:
        if item_id == "workout":
            # v2.3: first miss in a week is a rest day, never red.
            assert score_closed(item_id, None) == {"status": "rest", "score": None}
        else:
            assert score_closed(item_id, None) == {"status": "red", "score": 0.0}, item_id
    # Unscored items stay none even when closed.
    for item_id in ("stress", "energy", "mood", "note"):
        assert score_closed(item_id, None) == {"status": "none", "score": None}, item_id
        assert score_closed(item_id, 3) == {"status": "none", "score": None}, item_id
    # Inactive items stay inactive even when closed.
    assert score_closed("physio", None, BEFORE_ACTIVE) == {"status": "inactive", "score": None}
    assert score_closed("physio", {"stretch": True}, BEFORE_ACTIVE) == {
        "status": "inactive",
        "score": None,
    }


def test_closed_day_logged_values_score_normally():
    assert score_closed("wake", "07:15") == {"status": "green", "score": 1.0}
    assert score_closed("wake", "07:30") == {"status": "yellow", "score": 0.5}
    assert score_closed("wake", "08:00") == {"status": "red", "score": 0.0}
    assert score_closed("vitamins", True) == {"status": "green", "score": 1.0}
    assert score_closed("vitamins", False) == {"status": "red", "score": 0.0}
    assert score_closed("water", _water(3)) == {"status": "yellow", "score": 0.5}
    assert score_closed("sugar", {"breakfast": "some"}) == {"status": "green", "score": 1.0}
    # Empty containers / unusable values count as missed on a closed day.
    assert score_closed("water", {}) == {"status": "red", "score": 0.0}
    assert score_closed("sugar", {}) == {"status": "red", "score": 0.0}
    assert score_closed("wake", "not-a-time") == {"status": "red", "score": 0.0}


def test_open_past_missing_stays_none():
    past = "2026-12-01"
    scores, overall = scoring.score_day(
        ITEMS, {"wake": "07:00", "vitamins": True}, past, weekend_days=WEEKEND_DAYS
    )
    assert scores["wake"]["status"] == "green"
    assert scores["vitamins"]["status"] == "green"
    assert scores["water"] == {"status": "none", "score": None}
    assert scores["sugar"] == {"status": "none", "score": None}
    assert overall == {"status": "none", "score": None}


def test_closed_day_overall_counts_missing_as_zero():
    scores, overall = scoring.score_day(
        ITEMS, {"wake": "07:00"}, DAY, closed=True, weekend_days=WEEKEND_DAYS
    )
    assert scores["wake"] == {"status": "green", "score": 1.0}
    assert scores["vitamins"] == {"status": "red", "score": 0.0}
    # Monday: 10 active scored items, but workout's first miss is a rest
    # (excluded): 1 green + 8 reds over 9 real scores = 0.1111.
    assert overall == {"status": "red", "score": 0.1111}

    # All missing on a closed day -> all real misses red -> 0.0 red (not none)
    _, all_missing = scoring.score_day(
        ITEMS, {}, DAY, closed=True, weekend_days=WEEKEND_DAYS
    )
    assert all_missing == {"status": "red", "score": 0.0}

    # Before physio active_from only 9 scored items are active.
    scores_before, overall_before = scoring.score_day(
        ITEMS, {}, BEFORE_ACTIVE, closed=True, weekend_days=WEEKEND_DAYS
    )
    assert scores_before["physio"] == {"status": "inactive", "score": None}
    assert overall_before == {"status": "red", "score": 0.0}


def test_closed_day_ignores_today_open_rules():
    # Closed today is scored like any closed day: no in_progress, no pending.
    scores, overall = scoring.score_day(
        ITEMS, {}, DAY, closed=True, is_today=True, weekend_days=WEEKEND_DAYS
    )
    assert overall == {"status": "red", "score": 0.0}
    assert scores["wake"] == {"status": "red", "score": 0.0}
    assert scoring.score_item(
        BY_ID["water"], _water(3), DAY, closed=True, is_today=True, weekend_days=WEEKEND_DAYS
    ) == {"status": "yellow", "score": 0.5}
    assert scoring.score_item(
        BY_ID["water"], _water(2), DAY, closed=True, is_today=True, weekend_days=WEEKEND_DAYS
    ) == {"status": "red", "score": 0.0}


def test_today_open_checklist_yellow_or_red_becomes_pending():
    assert score_today("water", _water(3)) == {"status": "pending", "score": None}  # yellow
    assert score_today("water", _water(2)) == {"status": "pending", "score": None}  # red
    assert score_today("water", _water(0)) == {"status": "pending", "score": None}  # red
    assert score_today("physio", {"stretch": True, "strengthen": False}) == {
        "status": "pending",
        "score": None,
    }
    # Greens stay green.
    assert score_today("water", _water(4)) == {"status": "green", "score": 1.0}
    assert score_today("physio", {"stretch": True, "strengthen": True}) == {
        "status": "green",
        "score": 1.0,
    }
    # Missing checklist stays none (not pending, not red).
    assert score_today("water", None) == {"status": "none", "score": None}
    assert score_today("water", {}) == {"status": "none", "score": None}
    # Inactive checklist stays inactive.
    assert score_today("physio", {"stretch": True}, BEFORE_ACTIVE) == {
        "status": "inactive",
        "score": None,
    }


def test_today_open_non_checklist_explicit_reds_stay_red():
    assert score_today("vitamins", False) == {"status": "red", "score": 0.0}
    # Weekly bool: an explicit miss on today is a rest while rests remain.
    assert score_today("workout", False) == {"status": "rest", "score": None}
    assert score_today("wake", "08:30") == {"status": "red", "score": 0.0}
    assert score_today(
        "sugar", {"breakfast": "heavy", "lunch": "heavy", "dinner": "some"}
    ) == {"status": "red", "score": 0.0}
    assert score_today("family_time", "none") == {"status": "red", "score": 0.0}
    # On an open past day, checklist reds are real reds (no pending).
    assert score("water", _water(2), FRIDAY) == {"status": "red", "score": 0.0}
    assert score("water", _water(3), FRIDAY) == {"status": "yellow", "score": 0.5}


def test_today_open_overall_is_in_progress():
    # Untouched today -> in_progress, score null, nothing pending.
    scores, overall = scoring.score_day(
        ITEMS, {}, DAY, is_today=True, weekend_days=WEEKEND_DAYS
    )
    assert overall == {"status": "in_progress", "score": None}
    assert all(s == {"status": "none", "score": None} for s in scores.values())

    # Pending checklist items are excluded from the overall mean.
    values = {
        "wake": "07:00",  # green
        "vitamins": True,  # green
        "family_time": "none",  # explicit red
        "water": _water(3),  # yellow -> pending
    }
    scores, overall = scoring.score_day(
        ITEMS, values, DAY, is_today=True, weekend_days=WEEKEND_DAYS
    )
    assert scores["water"] == {"status": "pending", "score": None}
    assert scores["family_time"] == {"status": "red", "score": 0.0}
    # Mean of wake, vitamins, family_time = (1 + 1 + 0) / 3 = 0.6667, in_progress.
    assert overall == {"status": "in_progress", "score": 0.6667}

    # Fewer than 3 real (non-pending) scored values -> in_progress with null score.
    values2 = {"wake": "07:00", "vitamins": True, "water": _water(2)}
    _, overall2 = scoring.score_day(
        ITEMS, values2, DAY, is_today=True, weekend_days=WEEKEND_DAYS
    )
    assert overall2 == {"status": "in_progress", "score": None}

    # The same values on an open past weekday keep normal scoring (no in_progress/pending).
    scores3, overall3 = scoring.score_day(
        ITEMS, values, FRIDAY, weekend_days=WEEKEND_DAYS
    )
    assert scores3["water"] == {"status": "yellow", "score": 0.5}
    assert overall3 == {"status": "yellow", "score": 0.625}


# --- v1.2: weekends ----------------------------------------------------------


def test_weekend_off_on_open_and_closed_days():
    for day in (SATURDAY, SUNDAY):
        # Open weekend: missing or logged value -> off, score null.
        assert scoring.score_item(
            BY_ID["work_start"], None, day, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        assert scoring.score_item(
            BY_ID["work_start"], "09:00", day, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        assert scoring.score_item(
            BY_ID["work_end"], "17:30", day, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        # Closed weekend: off stays off, never red.
        assert scoring.score_item(
            BY_ID["work_start"], None, day, closed=True, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        assert scoring.score_item(
            BY_ID["work_start"], "09:00", day, closed=True, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        assert scoring.score_item(
            BY_ID["work_end"], None, day, closed=True, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}
        # Today-open weekend: off is not pending either.
        assert scoring.score_item(
            BY_ID["work_start"], None, day, is_today=True, weekend_days=WEEKEND_DAYS
        ) == {"status": "off", "score": None}

    # Weekday: work items are scored normally (unchanged).
    assert scoring.score_item(
        BY_ID["work_start"], None, DAY, weekend_days=WEEKEND_DAYS
    ) == {"status": "none", "score": None}
    assert scoring.score_item(
        BY_ID["work_start"], None, DAY, closed=True, weekend_days=WEEKEND_DAYS
    ) == {"status": "red", "score": 0.0}
    assert scoring.score_item(
        BY_ID["work_start"], "09:00", DAY, weekend_days=WEEKEND_DAYS
    ) == {"status": "green", "score": 1.0}
    assert scoring.score_item(
        BY_ID["work_start"], "09:50", DAY, weekend_days=WEEKEND_DAYS
    ) == {"status": "red", "score": 0.0}
    assert scoring.score_item(
        BY_ID["work_end"], "17:30", DAY, weekend_days=WEEKEND_DAYS
    ) == {"status": "green", "score": 1.0}
    assert scoring.score_item(
        BY_ID["work_end"], "19:30", DAY, weekend_days=WEEKEND_DAYS
    ) == {"status": "red", "score": 0.0}


def test_weekend_days_is_configurable():
    # Friday treated as the weekend, Saturday as a weekday.
    assert scoring.score_item(BY_ID["work_start"], None, FRIDAY, weekend_days=["fri"]) == {
        "status": "off",
        "score": None,
    }
    assert scoring.score_item(BY_ID["work_start"], None, SATURDAY, weekend_days=["fri"]) == {
        "status": "none",
        "score": None,
    }
    assert scoring.score_item(BY_ID["wake"], "08:30", FRIDAY, weekend_days=["fri"]) == {
        "status": "green",
        "score": 1.0,
    }
    assert scoring.score_item(BY_ID["wake"], "07:30", SATURDAY, weekend_days=["fri"]) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["bedtime"], "00:45", FRIDAY, weekend_days=["fri"]) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["bedtime"], "00:45", SATURDAY, weekend_days=["fri"]) == {
        "status": "red",
        "score": 0.0,
    }


def test_weekend_wake_thresholds():
    for day in (SATURDAY, SUNDAY):
        # Weekend wake: <=08:45 green, <=09:30 yellow, later red.
        assert scoring.score_item(BY_ID["wake"], "08:45", day, weekend_days=WEEKEND_DAYS) == {
            "status": "green",
            "score": 1.0,
        }
        assert scoring.score_item(BY_ID["wake"], "08:46", day, weekend_days=WEEKEND_DAYS) == {
            "status": "yellow",
            "score": 0.5,
        }
        assert scoring.score_item(BY_ID["wake"], "09:30", day, weekend_days=WEEKEND_DAYS) == {
            "status": "yellow",
            "score": 0.5,
        }
        assert scoring.score_item(BY_ID["wake"], "09:31", day, weekend_days=WEEKEND_DAYS) == {
            "status": "red",
            "score": 0.0,
        }
        assert scoring.score_item(BY_ID["wake"], "08:30", day, weekend_days=WEEKEND_DAYS) == {
            "status": "green",
            "score": 1.0,
        }
    # Weekday unchanged: <=07:15 green, <=07:45 yellow, later red.
    assert scoring.score_item(BY_ID["wake"], "07:15", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "green",
        "score": 1.0,
    }
    assert scoring.score_item(BY_ID["wake"], "07:16", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["wake"], "07:45", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["wake"], "07:46", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "red",
        "score": 0.0,
    }
    assert scoring.score_item(BY_ID["wake"], "08:30", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "red",
        "score": 0.0,
    }


def test_weekend_bedtime_thresholds_with_after_midnight_wrap():
    # Weekend rule applies to the logged date being Sat/Sun (Fri/Sat nights).
    for day in (SATURDAY, SUNDAY):
        assert scoring.score_item(BY_ID["bedtime"], "23:45", day, weekend_days=WEEKEND_DAYS) == {
            "status": "green",
            "score": 1.0,
        }
        assert scoring.score_item(BY_ID["bedtime"], "00:00", day, weekend_days=WEEKEND_DAYS) == {
            "status": "green",
            "score": 1.0,
        }
        assert scoring.score_item(BY_ID["bedtime"], "00:30", day, weekend_days=WEEKEND_DAYS) == {
            "status": "green",
            "score": 1.0,
        }
        assert scoring.score_item(BY_ID["bedtime"], "00:31", day, weekend_days=WEEKEND_DAYS) == {
            "status": "yellow",
            "score": 0.5,
        }
        assert scoring.score_item(BY_ID["bedtime"], "01:00", day, weekend_days=WEEKEND_DAYS) == {
            "status": "yellow",
            "score": 0.5,
        }
        assert scoring.score_item(BY_ID["bedtime"], "01:01", day, weekend_days=WEEKEND_DAYS) == {
            "status": "red",
            "score": 0.0,
        }
        assert scoring.score_item(BY_ID["bedtime"], "05:00", day, weekend_days=WEEKEND_DAYS) == {
            "status": "red",
            "score": 0.0,
        }
    # Weekday unchanged: <=23:30 green, <=00:15 yellow, later red.
    assert scoring.score_item(BY_ID["bedtime"], "23:30", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "green",
        "score": 1.0,
    }
    assert scoring.score_item(BY_ID["bedtime"], "23:45", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["bedtime"], "00:15", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "yellow",
        "score": 0.5,
    }
    assert scoring.score_item(BY_ID["bedtime"], "00:16", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "red",
        "score": 0.0,
    }
    assert scoring.score_item(BY_ID["bedtime"], "00:30", DAY, weekend_days=WEEKEND_DAYS) == {
        "status": "red",
        "score": 0.0,
    }


def test_weekend_off_excluded_from_overall_and_never_red():
    # Closed Saturday: off items excluded; missing other scored items are red.
    scores, overall = scoring.score_day(
        ITEMS, {"wake": "08:30"}, SATURDAY, closed=True, weekend_days=WEEKEND_DAYS
    )
    assert scores["work_start"] == {"status": "off", "score": None}
    assert scores["work_end"] == {"status": "off", "score": None}
    assert scores["wake"] == {"status": "green", "score": 1.0}
    assert scores["vitamins"] == {"status": "red", "score": 0.0}
    # 8 active scored items on Saturday (10 minus 2 off); workout's first miss
    # is a rest, so 1 green + 6 reds over 7 real scores = 0.1429.
    assert overall == {"status": "red", "score": 0.1429}

    # Logged off values on an open Saturday stay off and are not counted.
    scores2, overall2 = scoring.score_day(
        ITEMS,
        {"work_start": "09:00", "work_end": "17:30", "wake": "08:30"},
        SATURDAY,
        weekend_days=WEEKEND_DAYS,
    )
    assert scores2["work_start"] == {"status": "off", "score": None}
    assert scores2["work_end"] == {"status": "off", "score": None}
    assert overall2 == {"status": "none", "score": None}  # only wake is scored

    # Today-open Sunday: logged off value is off (not pending/red); water pending.
    scores3, overall3 = scoring.score_day(
        ITEMS,
        {"work_start": "09:00", "water": _water(3)},
        SUNDAY,
        is_today=True,
        weekend_days=WEEKEND_DAYS,
    )
    assert scores3["work_start"] == {"status": "off", "score": None}
    assert scores3["water"] == {"status": "pending", "score": None}
    assert overall3 == {"status": "in_progress", "score": None}

    # On a weekday the work item is normal again (closed missing -> red).
    scores4, _ = scoring.score_day(
        ITEMS, {}, DAY, closed=True, weekend_days=WEEKEND_DAYS
    )
    assert scores4["work_start"] == {"status": "red", "score": 0.0}
