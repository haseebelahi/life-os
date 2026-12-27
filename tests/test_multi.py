"""v2 multi-user backend tests: users config, PIN/session auth, migration, seeding."""

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, config, db
from app import main as main_module
from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_ITEMS = PROJECT_ROOT / "config" / "items.example.json"


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _minimal_items(path: Path, item_id: str) -> Path:
    return _write_json(
        path,
        {
            "weekend_days": ["sat", "sun"],
            "items": [
                {
                    "id": item_id,
                    "label": item_id.title(),
                    "section": "day",
                    "type": "bool",
                    "rule": {"kind": "bool", "true": "green", "false": "red"},
                }
            ],
        },
    )


def _write_users(path: Path, users: list[dict]) -> Path:
    return _write_json(path, {"users": users})


@pytest.fixture()
def multi_env(tmp_path, monkeypatch):
    alex_items = _minimal_items(tmp_path / "items-alex.json", "alpha")
    sam_items = _minimal_items(tmp_path / "items-sam.json", "beta")
    users_path = _write_users(
        tmp_path / "users.json",
        [
            {"id": "alex", "name": "Alex", "items": "items-alex.json"},
            {"id": "sam", "name": "Sam", "items": "items-sam.json"},
        ],
    )
    db_path = tmp_path / "multi.db"
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.setenv("LIFEOS_DB", str(db_path))
    monkeypatch.setattr(main_module, "current_today", lambda: "2026-12-21")
    with TestClient(app) as client:
        yield {
            "client": client,
            "users_path": users_path,
            "db_path": db_path,
            "tmp_path": tmp_path,
            "alex_items": alex_items,
            "sam_items": sam_items,
        }


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client, user_id: str, pin: str):
    return client.post("/api/session", json={"user_id": user_id, "pin": pin})


def _token_for(client, user_id: str = "alex", pin: str = "1234") -> str:
    res = _login(client, user_id, pin)
    assert res.status_code == 200, res.text
    return res.json()["token"]


# --- single-user mode unchanged ----------------------------------------------


def test_single_mode_users_endpoint_and_no_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "single.db"))
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "missing-users.json")
    with TestClient(app) as c:
        assert c.get("/api/users").json() == {"mode": "single", "users": []}
        assert c.get("/api/config").status_code == 200
        assert c.get("/api/day/2026-12-21").status_code == 200
        # Session endpoints are multi-user only.
        assert c.get("/api/session").status_code == 404
        assert c.post("/api/session", json={"user_id": "alex", "pin": "1234"}).status_code == 404
        assert c.delete("/api/session").status_code == 404


# --- users config loading / validation ---------------------------------------


def test_users_config_resolves_items_relative_to_users_file(tmp_path, monkeypatch):
    _minimal_items(tmp_path / "sub-items.json", "alpha")
    users_path = _write_users(
        tmp_path / "users.json",
        [{"id": "alex", "name": "Alex", "items": "sub-items.json"}],
    )
    users = config.load_users(users_path)
    assert users == [
        {
            "id": "alex",
            "name": "Alex",
            "items": "sub-items.json",
            "items_path": str((tmp_path / "sub-items.json").resolve()),
        }
    ]

    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    assert config.load_users()[0]["id"] == "alex"


@pytest.mark.parametrize(
    ("users", "match"),
    [
        (
            [{"id": "Alex", "name": "Alex", "items": "items.json"}],
            "invalid user id",
        ),
        (
            [{"id": "alex", "name": "   ", "items": "items.json"}],
            "non-empty name",
        ),
        (
            [
                {"id": "alex", "name": "Alex", "items": "items.json"},
                {"id": "alex", "name": "Alex Two", "items": "items.json"},
            ],
            "duplicate user id",
        ),
    ],
)
def test_users_config_validation_errors(tmp_path, users, match):
    _minimal_items(tmp_path / "items.json", "alpha")
    users_path = _write_users(tmp_path / "users.json", users)
    with pytest.raises(ValueError, match=match):
        config.load_users(users_path)


def test_users_config_missing_items_file_is_clear_error(tmp_path, monkeypatch):
    users_path = _write_users(
        tmp_path / "users.json",
        [{"id": "alex", "name": "Alex", "items": "missing-items.json"}],
    )
    with pytest.raises(ValueError, match="missing items file"):
        config.load_users(users_path)

    # Also surfaces as a clear startup error.
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.setenv("LIFEOS_DB", str(tmp_path / "startup-error.db"))
    with pytest.raises(ValueError, match="missing items file"):
        with TestClient(app):
            pass


def test_users_endpoint_multi_no_secret_fields(multi_env):
    c = multi_env["client"]
    res = c.get("/api/users")
    assert res.status_code == 200
    body = res.json()
    assert body == {
        "mode": "multi",
        "users": [
            {"id": "alex", "name": "Alex", "has_pin": False},
            {"id": "sam", "name": "Sam", "has_pin": False},
        ],
    }
    for user in body["users"]:
        assert set(user.keys()) == {"id", "name", "has_pin"}


# --- PIN claim / sessions ----------------------------------------------------


def test_first_claim_sets_pin_and_session(multi_env):
    c = multi_env["client"]
    db_path = multi_env["db_path"]

    # Protected endpoints reject missing / invalid bearer tokens.
    for method, path in [
        ("get", "/api/config"),
        ("get", "/api/day/2026-12-21"),
        ("put", "/api/day/2026-12-21"),
        ("get", "/api/range?from=2026-12-21&to=2026-12-21"),
        ("get", "/api/session"),
    ]:
        kwargs = {"json": {"values": {"alpha": True}}} if method == "put" else {}
        res = getattr(c, method)(path, **kwargs)
        assert res.status_code == 401, (method, path)
        res = getattr(c, method)(
            path, headers=_auth("not-a-real-token"), **kwargs
        )
        assert res.status_code == 401, (method, path)

    res = _login(c, "alex", "1234")
    assert res.status_code == 200
    body = res.json()
    assert set(body.keys()) == {"token", "user"}
    assert body["user"] == {"id": "alex", "name": "Alex"}
    token = body["token"]
    assert isinstance(token, str) and len(token) >= 40

    # has_pin flips to true; /api/users never exposes secrets/token/pin.
    users_res = c.get("/api/users")
    assert "1234" not in users_res.text
    assert token not in users_res.text
    assert "salt" not in users_res.json()["users"][0]
    assert "hash" not in users_res.json()["users"][0]
    assert users_res.json()["users"][0]["has_pin"] is True

    # PIN is stored as PBKDF2-HMAC-SHA256 (200k) with a random salt.
    conn = sqlite3.connect(db_path)
    try:
        pin_row = conn.execute(
            "SELECT salt, hash, set_at FROM pins WHERE user_id = 'alex'"
        ).fetchone()
    finally:
        conn.close()
    assert pin_row is not None
    salt, stored_hash, set_at = pin_row
    assert isinstance(salt, bytes) and len(salt) >= 16
    assert isinstance(stored_hash, bytes)
    assert stored_hash != b"1234"
    assert "1234".encode() not in stored_hash
    expected = hashlib.pbkdf2_hmac("sha256", b"1234", salt, 200_000)
    assert hmac.compare_digest(stored_hash, expected)
    assert isinstance(set_at, str) and set_at

    # Session stores only the SHA-256 of the token, not the token itself.
    conn = sqlite3.connect(db_path)
    try:
        sess_row = conn.execute(
            "SELECT token_hash, user_id, created_at, last_seen FROM sessions"
        ).fetchone()
    finally:
        conn.close()
    assert sess_row is not None
    token_hash, sess_user, created_at, last_seen = sess_row
    assert sess_user == "alex"
    assert token_hash == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token_hash != token
    assert token not in token_hash
    assert created_at and last_seen

    # Token grants access to the user's config/day/range and /api/session.
    headers = _auth(token)
    cfg = c.get("/api/config", headers=headers)
    assert cfg.status_code == 200
    assert [item["id"] for item in cfg.json()["items"]] == ["alpha"]

    day = c.get("/api/day/2026-12-20", headers=headers)
    assert day.status_code == 200
    assert day.json()["values"] == {}

    rng = c.get("/api/range?from=2026-12-20&to=2026-12-21", headers=headers)
    assert rng.status_code == 200
    assert len(rng.json()["days"]) == 2

    sess = c.get("/api/session", headers=headers)
    assert sess.status_code == 200
    assert sess.json() == {"user": {"id": "alex", "name": "Alex"}}


def test_second_login_verifies_existing_pin(multi_env):
    c = multi_env["client"]
    first_token = _token_for(c, "alex", "1234")
    # Existing PIN: wrong PIN fails, correct PIN succeeds.
    assert _login(c, "alex", "0000").status_code == 401
    res = _login(c, "alex", "1234")
    assert res.status_code == 200
    assert res.json()["token"] != first_token  # new session token
    conn = sqlite3.connect(multi_env["db_path"])
    try:
        count = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id='alex'").fetchone()[0]
    finally:
        conn.close()
    assert count == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"user_id": "alex", "pin": "123"},
        {"user_id": "alex", "pin": "12345"},
        {"user_id": "alex", "pin": "abcd"},
        {"user_id": "alex", "pin": "12 4"},
        {"user_id": "alex", "pin": "12a4"},
        {"user_id": "alex", "pin": 1234},
        {"user_id": "alex", "pin": None},
        {"user_id": "alex"},
        {"user_id": "ALEX", "pin": "1234"},
        {"user_id": "alex!", "pin": "1234"},
        {"user_id": "", "pin": "1234"},
        {"user_id": 5, "pin": "1234"},
        {"pin": "1234"},
    ],
)
def test_session_bad_format_returns_400(multi_env, payload):
    res = multi_env["client"].post("/api/session", json=payload)
    assert res.status_code == 400, res.text


def test_session_unknown_user_returns_404(multi_env):
    res = _login(multi_env["client"], "ghost", "1234")
    assert res.status_code == 404


def test_session_non_object_body_returns_400(multi_env):
    res = multi_env["client"].post("/api/session", json=["alex", "1234"])
    assert res.status_code == 400


def test_wrong_pin_lockout_and_counter_reset(multi_env):
    c = multi_env["client"]
    db_path = multi_env["db_path"]
    _token_for(c, "alex", "1234")  # claim PIN

    # A couple of failures followed by success resets the counter.
    assert _login(c, "alex", "0000").status_code == 401
    assert _login(c, "alex", "1111").status_code == 401
    assert _login(c, "alex", "1234").status_code == 200

    # After the reset, four more failures are still plain 401s.
    for _ in range(4):
        res = _login(c, "alex", "9999")
        assert res.status_code == 401
        assert "retry_after_seconds" not in res.json()

    # The 5th consecutive wrong PIN locks the user for 15 minutes.
    res = _login(c, "alex", "9999")
    assert res.status_code == 423
    body = res.json()
    assert isinstance(body["retry_after_seconds"], int)
    assert 1 <= body["retry_after_seconds"] <= 900

    # Even the correct PIN is refused while locked.
    res = _login(c, "alex", "1234")
    assert res.status_code == 423
    assert 1 <= res.json()["retry_after_seconds"] <= 900

    # Other users are unaffected.
    assert _login(c, "sam", "5678").status_code == 200

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT count, locked_until FROM pin_failures WHERE user_id='alex'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == 5
    assert row[1]

    # Simulate the 15 minutes passing: the next correct PIN works and clears failures.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE pin_failures SET locked_until = '2000-01-01T00:00:00Z' "
            "WHERE user_id = 'alex'"
        )
        conn.commit()
    finally:
        conn.close()
    assert _login(c, "alex", "1234").status_code == 200
    conn = sqlite3.connect(db_path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM pin_failures WHERE user_id='alex'"
            ).fetchone()[0]
            == 0
        )
    finally:
        conn.close()


def test_salt_and_token_are_random(multi_env):
    c = multi_env["client"]
    a_token = _token_for(c, "alex", "1234")
    s_token = _token_for(c, "sam", "5678")
    assert a_token != s_token
    conn = sqlite3.connect(multi_env["db_path"])
    try:
        rows = conn.execute(
            "SELECT user_id, salt, hash FROM pins ORDER BY user_id"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    assert rows[0][1] != rows[1][1]  # independent random salts
    assert rows[0][2] != rows[1][2]


def test_show_day_type_is_per_user_in_multi_mode(multi_env):
    c = multi_env["client"]
    sam_cfg = json.loads(multi_env["sam_items"].read_text(encoding="utf-8"))
    sam_cfg["show_day_type"] = False
    multi_env["sam_items"].write_text(json.dumps(sam_cfg), encoding="utf-8")
    a_token = _token_for(c, "alex", "1234")
    s_token = _token_for(c, "sam", "5678")

    alex_cfg = c.get("/api/config", headers=_auth(a_token))
    sam_res = c.get("/api/config", headers=_auth(s_token))
    assert alex_cfg.status_code == 200 and sam_res.status_code == 200
    # Always present; defaults to true for Alex, false passes through for Sam.
    assert alex_cfg.json()["show_day_type"] is True
    assert sam_res.json()["show_day_type"] is False
    assert "show_day_type" in alex_cfg.json() and "show_day_type" in sam_res.json()


# --- data scoping and session deletion ---------------------------------------


def test_data_is_strictly_scoped_per_user(multi_env):
    c = multi_env["client"]
    a_token = _token_for(c, "alex", "1234")
    s_token = _token_for(c, "sam", "5678")
    ha, hs = _auth(a_token), _auth(s_token)

    # Each user's config is their own items file.
    assert [i["id"] for i in c.get("/api/config", headers=ha).json()["items"]] == ["alpha"]
    assert [i["id"] for i in c.get("/api/config", headers=hs).json()["items"]] == ["beta"]

    # Unknown item ids are rejected per user's config.
    assert (
        c.put("/api/day/2026-12-20", headers=hs, json={"values": {"alpha": True}}).status_code
        == 400
    )
    assert (
        c.put("/api/day/2026-12-20", headers=ha, json={"values": {"beta": True}}).status_code
        == 400
    )

    # Same date, different users: rows stay separate.
    assert (
        c.put("/api/day/2026-12-20", headers=ha, json={"values": {"alpha": True}}).status_code
        == 200
    )
    assert (
        c.put("/api/day/2026-12-20", headers=hs, json={"values": {"beta": False}}).status_code
        == 200
    )
    alex_day = c.get("/api/day/2026-12-20", headers=ha).json()
    sam_day = c.get("/api/day/2026-12-20", headers=hs).json()
    assert alex_day["values"] == {"alpha": True}
    assert sam_day["values"] == {"beta": False}
    assert "beta" not in alex_day["values"] and "alpha" not in sam_day["values"]

    # A's write never leaks into B's range or vice versa.
    c.put("/api/day/2026-12-19", headers=ha, json={"values": {"alpha": False}})
    c.put("/api/day/2026-12-22", headers=hs, json={"values": {"beta": True}})
    a_range = c.get("/api/range?from=2026-12-19&to=2026-12-22", headers=ha).json()["days"]
    s_range = c.get("/api/range?from=2026-12-19&to=2026-12-22", headers=hs).json()["days"]
    assert [(d["date"], d["logged"], d["values"]) for d in a_range] == [
        ("2026-12-19", True, {"alpha": False}),
        ("2026-12-20", True, {"alpha": True}),
        ("2026-12-21", False, {}),
        ("2026-12-22", False, {}),
    ]
    assert [(d["date"], d["logged"], d["values"]) for d in s_range] == [
        ("2026-12-19", False, {}),
        ("2026-12-20", True, {"beta": False}),
        ("2026-12-21", False, {}),
        ("2026-12-22", True, {"beta": True}),
    ]

    # B cannot write user A's stored row: writing B's day for the same date
    # only changes B's row.
    c.put("/api/day/2026-12-20", headers=hs, json={"values": {"beta": True}})
    assert c.get("/api/day/2026-12-20", headers=ha).json()["values"] == {"alpha": True}
    assert c.get("/api/day/2026-12-20", headers=hs).json()["values"] == {"beta": True}

    conn = sqlite3.connect(multi_env["db_path"])
    try:
        rows = conn.execute(
            "SELECT user_id, date, values_json FROM days ORDER BY user_id, date"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        ("alex", "2026-12-19", '{"alpha":false}'),
        ("alex", "2026-12-20", '{"alpha":true}'),
        ("sam", "2026-12-20", '{"beta":true}'),
        ("sam", "2026-12-22", '{"beta":true}'),
    ]


def test_delete_session_only_removes_current_token(multi_env):
    c = multi_env["client"]
    a1 = _token_for(c, "alex", "1234")
    a2 = _token_for(c, "alex", "1234")
    s1 = _token_for(c, "sam", "5678")

    res = c.delete("/api/session", headers=_auth(a1))
    assert res.status_code == 200
    assert res.json() == {"ok": True}
    assert c.get("/api/session", headers=_auth(a1)).status_code == 401
    assert c.get("/api/config", headers=_auth(a1)).status_code == 401
    # Other sessions (same user and other user) remain valid.
    assert c.get("/api/session", headers=_auth(a2)).status_code == 200
    assert c.get("/api/session", headers=_auth(s1)).json()["user"]["id"] == "sam"

    conn = sqlite3.connect(multi_env["db_path"])
    try:
        hashes = {
            row[0] for row in conn.execute("SELECT token_hash FROM sessions").fetchall()
        }
    finally:
        conn.close()
    assert auth.token_hash_for(a1) not in hashes
    assert auth.token_hash_for(a2) in hashes
    assert auth.token_hash_for(s1) in hashes


def test_day_type_is_isolated_per_user(multi_env):
    c = multi_env["client"]
    alex = _auth(_token_for(c, "alex", "1234"))
    sam = _auth(_token_for(c, "sam", "5678"))
    date_ = "2026-12-18"

    # Alex sets an explicit type; Sam still sees the default for the same date.
    res = c.put(
        f"/api/day/{date_}",
        headers=alex,
        json={"day_type": "off", "values": {"alpha": True}},
    )
    assert res.status_code == 200
    assert res.json()["day_type"] == "off"
    assert res.json()["day_type_set"] is True

    sam_day = c.get(f"/api/day/{date_}", headers=sam).json()
    assert sam_day["day_type"] == "work"
    assert sam_day["day_type_set"] is False
    assert sam_day["values"] == {}

    # Sam sets a different explicit type on their own row.
    res = c.put(
        f"/api/day/{date_}",
        headers=sam,
        json={"day_type": "first_half_off", "values": {"beta": True}},
    )
    assert res.status_code == 200
    alex_day = c.get(f"/api/day/{date_}", headers=alex).json()
    assert alex_day["day_type"] == "off"
    assert alex_day["day_type_set"] is True
    assert alex_day["values"] == {"alpha": True}
    assert c.get(f"/api/day/{date_}", headers=sam).json()["day_type"] == "first_half_off"

    # Day_type-only row for Alex does not appear as set for Sam.
    only_type_date = "2026-12-17"
    res = c.put(
        f"/api/day/{only_type_date}", headers=alex, json={"day_type": "second_half_off"}
    )
    assert res.status_code == 200
    alex_range = c.get(
        f"/api/range?from={only_type_date}&to={only_type_date}", headers=alex
    ).json()["days"][0]
    sam_range = c.get(
        f"/api/range?from={only_type_date}&to={only_type_date}", headers=sam
    ).json()["days"][0]
    assert alex_range["logged"] is False
    assert alex_range["day_type"] == "second_half_off"
    assert alex_range["day_type_set"] is True
    assert sam_range["logged"] is False
    assert sam_range["day_type"] == "work"
    assert sam_range["day_type_set"] is False

    conn = sqlite3.connect(multi_env["db_path"])
    try:
        rows = conn.execute(
            "SELECT user_id, date, day_type FROM days WHERE date IN (?, ?) "
            "ORDER BY user_id, date",
            (only_type_date, date_),
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        ("alex", only_type_date, "second_half_off"),
        ("alex", date_, "off"),
        ("sam", date_, "first_half_off"),
    ]


def test_nothing_logs_pin_or_token(multi_env, caplog):
    c = multi_env["client"]
    caplog.set_level(logging.DEBUG)
    res = _login(c, "alex", "4826")
    token = res.json()["token"]
    _login(c, "alex", "0000")
    c.get("/api/config", headers=_auth(token))
    c.get("/api/users")
    assert "4826" not in caplog.text
    assert "0000" not in caplog.text
    assert token not in caplog.text


# --- reset_pin.py ------------------------------------------------------------


def test_reset_pin_script_deletes_auth_for_one_user(multi_env):
    c = multi_env["client"]
    db_path = multi_env["db_path"]
    c.post("/api/session", json={"user_id": "alex", "pin": "4826"})
    # a2 token
    assert _login(c, "alex", "4826").status_code == 200
    a_token = _login(c, "alex", "4826").json()["token"]
    s_token = _token_for(c, "sam", "5678")
    # create a failure counter for alex (2 wrong PINs)
    assert _login(c, "alex", "0000").status_code == 401
    assert _login(c, "alex", "1111").status_code == 401

    env = dict(os.environ, LIFEOS_DB=str(db_path))
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "reset_pin.py"), "--user", "alex"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(proc.stdout.strip().splitlines()) == 1
    assert "alex" in proc.stdout
    assert "4826" not in proc.stdout
    assert a_token not in proc.stdout and s_token not in proc.stdout

    conn = sqlite3.connect(db_path)
    try:
        alex_pin = conn.execute("SELECT COUNT(*) FROM pins WHERE user_id='alex'").fetchone()[0]
        alex_fail = conn.execute(
            "SELECT COUNT(*) FROM pin_failures WHERE user_id='alex'"
        ).fetchone()[0]
        alex_sessions = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE user_id='alex'"
        ).fetchone()[0]
        sam_pin = conn.execute("SELECT COUNT(*) FROM pins WHERE user_id='sam'").fetchone()[0]
        sam_sessions = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE user_id='sam'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert alex_pin == 0
    assert alex_fail == 0
    assert alex_sessions == 0
    assert sam_pin == 1
    assert sam_sessions == 1

    # Old tokens are dead; sam is unaffected; alex can set a fresh PIN.
    assert c.get("/api/config", headers=_auth(a_token)).status_code == 401
    assert c.get("/api/config", headers=_auth(s_token)).status_code == 200
    alex = next(u for u in c.get("/api/users").json()["users"] if u["id"] == "alex")
    assert alex["has_pin"] is False
    res = _login(c, "alex", "9090")
    assert res.status_code == 200
    assert c.get("/api/config", headers=_auth(res.json()["token"])).status_code == 200


# --- migration ---------------------------------------------------------------


def _make_old_db(path: Path, with_closed: bool) -> None:
    conn = sqlite3.connect(path)
    if with_closed:
        conn.execute(
            "CREATE TABLE days ("
            "date TEXT PRIMARY KEY, "
            "values_json TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, "
            "closed INTEGER NOT NULL DEFAULT 0)"
        )
    else:
        conn.execute(
            "CREATE TABLE days ("
            "date TEXT PRIMARY KEY, "
            "values_json TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        )
    rows = [
        ("2026-12-19", '{"wake":"07:00"}', "2026-12-19T21:00:00Z"),
        ("2026-12-20", '{"wake":"07:30","vitamins":true}', "2026-12-20T22:00:00Z"),
    ]
    if with_closed:
        conn.executemany(
            "INSERT INTO days (date, values_json, updated_at, closed) VALUES (?, ?, ?, ?)",
            [
                ("2026-12-19", '{"wake":"07:00"}', "2026-12-19T21:00:00Z", 0),
                ("2026-12-20", '{"wake":"07:30","vitamins":true}', "2026-12-20T22:00:00Z", 1),
                ("2026-12-21", "{}", "2026-12-21T23:00:00Z", 1),
            ],
        )
    else:
        conn.executemany(
            "INSERT INTO days (date, values_json, updated_at) VALUES (?, ?, ?)", rows
        )
    conn.commit()
    conn.close()


def _old_rows(path: Path, with_closed: bool):
    conn = sqlite3.connect(path)
    try:
        cols = "date, values_json, updated_at" + (", closed" if with_closed else "")
        return conn.execute(f"SELECT {cols} FROM days ORDER BY date").fetchall()
    finally:
        conn.close()


def _dump_days(path: Path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT user_id, date, values_json, updated_at, closed, day_type FROM days "
            "ORDER BY user_id, date"
        ).fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("with_closed", [False, True])
def test_migration_without_users_or_env_defaults_to_default_user(tmp_path, monkeypatch, with_closed):
    db_path = tmp_path / "old.db"
    _make_old_db(db_path, with_closed)
    before = _old_rows(db_path, with_closed)
    assert len(before) == (3 if with_closed else 2)

    monkeypatch.setenv("LIFEOS_DB", str(db_path))
    monkeypatch.delenv("LIFEOS_MIGRATE_USER", raising=False)
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "no-users.json")

    db.init_db()

    after = _dump_days(db_path)
    assert len(after) == len(before)
    for old, new in zip(before, after):
        # old: (date, values, updated_at, [closed]) -> new: (user_id, date, ...)
        assert new[0] == "default"
        assert new[1] == old[0]
        assert new[2] == old[1]
        assert new[3] == old[2]
        if with_closed:
            assert new[4] == old[3]
        else:
            assert new[4] == 0
        assert new[5] is None

    conn = sqlite3.connect(db_path)
    try:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(days)")]
        pk = [
            r[1]
            for r in sorted(
                (row for row in conn.execute("PRAGMA table_info(days)") if row[5]),
                key=lambda r: r[5],
            )
        ]
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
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
    assert {"days", "pins", "pin_failures", "sessions"} <= tables

    # Idempotent: running again leaves everything unchanged.
    db.init_db()
    assert _dump_days(db_path) == after


@pytest.mark.parametrize("with_closed", [False, True])
def test_migration_uses_first_user_from_users_json(tmp_path, monkeypatch, with_closed):
    db_path = tmp_path / "old.db"
    _make_old_db(db_path, with_closed)
    before = _old_rows(db_path, with_closed)
    _minimal_items(tmp_path / "items-alex.json", "alpha")
    _minimal_items(tmp_path / "items-sam.json", "beta")
    users_path = _write_users(
        tmp_path / "users.json",
        [
            {"id": "alex", "name": "Alex", "items": "items-alex.json"},
            {"id": "sam", "name": "Sam", "items": "items-sam.json"},
        ],
    )
    monkeypatch.setenv("LIFEOS_DB", str(db_path))
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.delenv("LIFEOS_MIGRATE_USER", raising=False)

    db.init_db()
    after = _dump_days(db_path)
    assert len(after) == len(before)
    assert {row[0] for row in after} == {"alex"}
    assert [row[1] for row in after] == [row[0] for row in before]
    assert [row[2] for row in after] == [row[1] for row in before]
    assert [row[3] for row in after] == [row[2] for row in before]
    if with_closed:
        assert [row[4] for row in after] == [row[3] for row in before]
    else:
        assert all(row[4] == 0 for row in after)

    # Idempotent and other users still have no rows.
    db.init_db()
    assert _dump_days(db_path) == after


@pytest.mark.parametrize("with_closed", [False, True])
def test_migration_uses_lifeos_migrate_user_env_override(tmp_path, monkeypatch, with_closed):
    db_path = tmp_path / "old.db"
    _make_old_db(db_path, with_closed)
    before = _old_rows(db_path, with_closed)
    _minimal_items(tmp_path / "items-alex.json", "alpha")
    users_path = _write_users(
        tmp_path / "users.json",
        [{"id": "alex", "name": "Alex", "items": "items-alex.json"}],
    )
    monkeypatch.setenv("LIFEOS_DB", str(db_path))
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.setenv("LIFEOS_MIGRATE_USER", "grandfathered")

    db.init_db()
    after = _dump_days(db_path)
    assert len(after) == len(before)
    assert {row[0] for row in after} == {"grandfathered"}
    assert [row[1] for row in after] == [row[0] for row in before]
    assert [row[2] for row in after] == [row[1] for row in before]
    assert [row[3] for row in after] == [row[2] for row in before]
    if with_closed:
        assert [row[4] for row in after] == [row[3] for row in before]
    else:
        assert all(row[4] == 0 for row in after)


def test_migration_startup_in_multi_mode_serves_migrated_rows(tmp_path, monkeypatch):
    """Old DB + users.json, app starts, migrated rows belong to the first user."""
    db_path = tmp_path / "old.db"
    _make_old_db(db_path, True)
    _minimal_items(tmp_path / "items-alex.json", "alpha")
    _minimal_items(tmp_path / "items-sam.json", "beta")
    users_path = _write_users(
        tmp_path / "users.json",
        [
            {"id": "alex", "name": "Alex", "items": "items-alex.json"},
            {"id": "sam", "name": "Sam", "items": "items-sam.json"},
        ],
    )
    monkeypatch.setenv("LIFEOS_DB", str(db_path))
    monkeypatch.setenv("LIFEOS_USERS", str(users_path))
    monkeypatch.delenv("LIFEOS_MIGRATE_USER", raising=False)
    monkeypatch.setattr(main_module, "current_today", lambda: "2026-12-21")
    with TestClient(app) as c:
        alex = _token_for(c, "alex", "1234")
        sam = _token_for(c, "sam", "5678")
        alex_range = c.get(
            "/api/range?from=2026-12-19&to=2026-12-21", headers=_auth(alex)
        ).json()["days"]
        sam_range = c.get(
            "/api/range?from=2026-12-19&to=2026-12-21", headers=_auth(sam)
        ).json()["days"]
        assert [d["logged"] for d in alex_range] == [True, True, True]
        assert all(d["logged"] is False for d in sam_range)
        # Scores use alex's own items config (only "alpha" exists).
        assert set(alex_range[0]["scores"]) == {"alpha"}


# --- seed_demo.py --user / multi-user seeding --------------------------------


def _copy_example(src: Path, dest: Path) -> Path:
    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return dest


def _seed_env(**extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("LIFEOS_USERS", None)
    env.pop("LIFEOS_ITEMS", None)
    env.update(extra)
    return env


def test_seed_demo_multi_mode_seeds_each_user_from_own_items(tmp_path):
    alex_items = _copy_example(EXAMPLE_ITEMS, tmp_path / "items-alex.json")
    sam_items = _minimal_items(tmp_path / "items-sam.json", "beta")
    users_path = _write_users(
        tmp_path / "users.json",
        [
            {"id": "alex", "name": "Alex", "items": "items-alex.json"},
            {"id": "sam", "name": "Sam", "items": "items-sam.json"},
        ],
    )
    db_path = tmp_path / "demo.db"
    env = _seed_env(LIFEOS_USERS=str(users_path))
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_demo.py"),
            "--db",
            str(db_path),
            "--days",
            "10",
            "--end",
            "2026-12-20",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert "for user alex" in proc.stdout
    assert "for user sam" in proc.stdout

    conn = sqlite3.connect(db_path)
    try:
        counts = dict(
            conn.execute(
                "SELECT user_id, COUNT(*) FROM days GROUP BY user_id ORDER BY user_id"
            ).fetchall()
        )
        sample = json.loads(
            conn.execute(
                "SELECT values_json FROM days WHERE user_id='alex' ORDER BY date LIMIT 1"
            ).fetchone()[0]
        )
        sam_values = json.loads(
            conn.execute(
                "SELECT values_json FROM days WHERE user_id='sam' ORDER BY date LIMIT 1"
            ).fetchone()[0]
        )
    finally:
        conn.close()
    assert set(counts) == {"alex", "sam"}
    assert counts["alex"] > 0 and counts["sam"] > 0
    # Alex uses the full example items (e.g. water/bedtime), Sam only "beta".
    assert "water" in sample or "bedtime" in sample
    assert set(sam_values) <= {"beta"}

    # --user only re-seeds that user; the other user's rows are preserved.
    conn = sqlite3.connect(db_path)
    try:
        sam_before = conn.execute(
            "SELECT date, values_json, closed FROM days WHERE user_id='sam' ORDER BY date"
        ).fetchall()
    finally:
        conn.close()
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_demo.py"),
            "--db",
            str(db_path),
            "--days",
            "4",
            "--end",
            "2026-12-20",
            "--user",
            "alex",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    conn = sqlite3.connect(db_path)
    try:
        alex_dates = [
            r[0]
            for r in conn.execute(
                "SELECT date FROM days WHERE user_id='alex' ORDER BY date"
            ).fetchall()
        ]
        sam_after = conn.execute(
            "SELECT date, values_json, closed FROM days WHERE user_id='sam' ORDER BY date"
        ).fetchall()
    finally:
        conn.close()
    assert min(alex_dates) == "2026-12-17"  # 4 days ending 2026-12-20
    assert sam_after == sam_before


def test_seed_demo_single_mode_with_user_flag(tmp_path):
    db_path = tmp_path / "single-custom.db"
    env = _seed_env(LIFEOS_ITEMS=str(EXAMPLE_ITEMS))
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "seed_demo.py"),
            "--db",
            str(db_path),
            "--days",
            "5",
            "--end",
            "2026-12-20",
            "--user",
            "alice",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    conn = sqlite3.connect(db_path)
    try:
        user_ids = {
            r[0] for r in conn.execute("SELECT DISTINCT user_id FROM days").fetchall()
        }
    finally:
        conn.close()
    assert user_ids == {"alice"}
