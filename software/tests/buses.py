"""What the tests' buses keep for each subscriber: the robot's ``[app] bus_queue``, as
config/base.toml ships it, read once."""

from __future__ import annotations

import tomllib
from pathlib import Path

QUEUE: int = tomllib.loads(
    (Path(__file__).parents[1] / "config" / "base.toml").read_text(encoding="utf-8")
)["app"]["bus_queue"]
