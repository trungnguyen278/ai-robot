# SPDX-License-Identifier: MIT
"""What the robot keeps of its updates, in a JSON file."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from ai_robot.adapters.files import json_file
from ai_robot.core.data import read_json
from ai_robot.ports.updates import Install, Kept, UpdateRecord

log = logging.getLogger(__name__)

# The fields that every release writes, each null when nothing is kept of it: a record
# without one is not the robot's.
FIELDS = ("channel", "automatic", "skipped", "install", "origin")
# The fields of its install that the robot reads: a version and a state, with an error if
# any. It keeps no progress, which only the cloud needs, and reads past one: a release
# before the cloud link 3.13 kept a failure's, as 3.12 counted it, which no install that
# fails carries since (Updates, progress).
INSTALL_FIELDS = ("version", "state", "error")


class FileUpdateRecord(UpdateRecord):
    """Keeps what the robot keeps of its updates in the JSON file at ``path`` (``~`` is
    the user's home): an object of its owner's ``channel``, ``automatic`` switch and
    ``skipped`` version, and of its ``install`` (its ``version``, ``state`` and ``error``)
    with its ``origin``, each ``null`` when none is kept; whether the hold
    on its own installs goes on (``holding``) and since when (``holding_since``); the
    version that it ran last (``software``); and the version whose write a cut stopped
    once (``cut``).

    A file that cannot be read counts as nothing kept, and is logged: the robot then
    starts from its defaults, and the cloud sees no failure until the next one.

    **The release before reads it,** since a fallback runs that release on the same file
    (docs/decisions/0025-power-loss.md, decision 5). So a record holds every field that
    an earlier release needs, and the robot reads past the fields that it does not know,
    as a later release may add them. A record without ``holding`` was written by a
    release that holds nothing: its hold has ended. Releases before this one read only
    their exact fields, but no robot can fall back to one: the images that a robot
    installs and falls back between come with ADR-0025's follow-up.
    """

    def __init__(self, *, path: str) -> None:
        if not path:
            raise ValueError("path must not be empty")
        self.path = Path(path).expanduser()

    async def load(self) -> Kept:
        return await asyncio.to_thread(self._load)

    async def save(self, kept: Kept) -> None:
        install: dict[str, Any] | None = None
        if kept.install is not None:
            install = {"version": kept.install.version, "state": str(kept.install.state)}
            if kept.install.error is not None:
                install["error"] = str(kept.install.error)
        value = {
            "channel": kept.channel,
            "automatic": kept.automatic,
            "skipped": kept.skipped,
            "install": install,
            "origin": None if kept.origin is None else str(kept.origin),
            "holding": kept.holding,
            "holding_since": kept.holding_since,
            "software": kept.software,
            "cut": kept.cut,
        }
        await asyncio.to_thread(json_file.write, self.path, value)

    def _load(self) -> Kept:
        try:
            data = read_json(self.path.read_bytes())  # a file of any content: nesting is bounded
        except FileNotFoundError:
            return Kept()
        except (OSError, ValueError) as error:
            log.error("cannot read what the robot keeps of its updates in %s: %s", self.path, error)
            return Kept()
        try:
            if not isinstance(data, dict) or not set(FIELDS) <= set(data):
                raise ValueError("not what the robot keeps")
            install = data["install"]
            if install is not None:
                if not isinstance(install, dict) or not isinstance(install.get("version"), str):
                    raise ValueError("not an install")
                install = Install(**{name: install.get(name) for name in INSTALL_FIELDS})
            return Kept(
                data["channel"],
                data["automatic"],
                data["skipped"],
                install,
                data["origin"],
                holding=data.get("holding", False),
                holding_since=data.get("holding_since"),
                software=data.get("software"),
                cut=data.get("cut"),
            )
        except (ValueError, TypeError):
            log.error("what the robot keeps of its updates in %s is not readable", self.path)
            return Kept()
