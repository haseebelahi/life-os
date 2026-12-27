"""Config path resolution tests (LIFEOS_ITEMS > items.json > example)."""

import json
from pathlib import Path

import pytest

from app import config


def _write(path: Path, item_id: str) -> Path:
    payload = {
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
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_tests_use_public_example_config():
    cfg = config.load_config()
    assert "physio" in {item["id"] for item in cfg["items"]}
    # The example config file itself is part of the repo.
    assert config.EXAMPLE_ITEMS_PATH.exists()


def test_lifeos_items_env_takes_precedence(tmp_path, monkeypatch):
    env_file = _write(tmp_path / "env.json", "from_env")
    other = _write(tmp_path / "other.json", "from_other")
    monkeypatch.setenv("LIFEOS_ITEMS", str(env_file))
    monkeypatch.setattr(config, "ITEMS_PATH", other)
    cfg = config.load_config()
    assert [item["id"] for item in cfg["items"]] == ["from_env"]


def test_falls_back_to_items_json_then_example(tmp_path, monkeypatch):
    monkeypatch.delenv("LIFEOS_ITEMS", raising=False)
    items_json = _write(tmp_path / "items.json", "local")
    example_json = _write(tmp_path / "items.example.json", "example")
    monkeypatch.setattr(config, "ITEMS_PATH", items_json)
    monkeypatch.setattr(config, "EXAMPLE_ITEMS_PATH", example_json)

    # Personal items.json exists -> it wins (no env set).
    assert [item["id"] for item in config.load_items()] == ["local"]

    # No personal file -> example config is used.
    items_json.unlink()
    assert [item["id"] for item in config.load_items()] == ["example"]
    assert config.load_weekend_days() == ["sat", "sun"]


def test_explicit_path_overrides_env(tmp_path, monkeypatch):
    env_file = _write(tmp_path / "env.json", "from_env")
    explicit = _write(tmp_path / "explicit.json", "explicit")
    monkeypatch.setenv("LIFEOS_ITEMS", str(env_file))
    assert [item["id"] for item in config.load_items(explicit)] == ["explicit"]


def test_invalid_weekend_days_raises(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps({"weekend_days": ["funday"], "items": []}), encoding="utf-8"
    )
    with pytest.raises(ValueError):
        config.load_config(path)


def test_show_day_type_defaults_true(tmp_path):
    path = _write(tmp_path / "items.json", "x")
    assert config.load_config(path)["show_day_type"] is True


def test_show_day_type_false_passes_through(tmp_path):
    path = _write(tmp_path / "items.json", "x")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["show_day_type"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = config.load_config(path)
    assert cfg["show_day_type"] is False
    assert cfg["weekend_days"] == ["sat", "sun"]


@pytest.mark.parametrize("bad", ["false", "true", 0, 1, None, [], {}])
def test_show_day_type_non_boolean_raises(tmp_path, bad):
    path = _write(tmp_path / "bad.json", "x")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["show_day_type"] = bad
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="show_day_type"):
        config.load_config(path)
