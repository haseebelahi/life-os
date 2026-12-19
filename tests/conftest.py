"""Make tests use the public example items config, never the private one."""

import os
from pathlib import Path

EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config" / "items.example.json"
os.environ["LIFEOS_ITEMS"] = str(EXAMPLE_CONFIG)
