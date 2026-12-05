"""Thresholds and spend caps, read from ../config.json."""
import json
from pathlib import Path

CONFIG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text(encoding="utf-8"))
