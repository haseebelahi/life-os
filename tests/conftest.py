"""Make tests deterministic and use the public example items config.

Existing tests run in single-user mode (no users.json) against the example
items file; multi-user tests set LIFEOS_USERS explicitly via monkeypatch.
"""

import os
from pathlib import Path

from app import config as app_config

EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config" / "items.example.json"
os.environ["LIFEOS_ITEMS"] = str(EXAMPLE_CONFIG)
os.environ.pop("LIFEOS_USERS", None)
os.environ.pop("LIFEOS_MIGRATE_USER", None)
# Keep the existing single-user tests single-user even if a private
# config/users.json exists on the developer's machine.
app_config.USERS_PATH = Path(__file__).resolve().parent / "_no_users_config.json"
