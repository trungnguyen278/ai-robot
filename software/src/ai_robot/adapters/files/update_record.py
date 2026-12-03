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

# The fields of the file, each null when nothing is kept of it.
FIELDS = ("channel", "automatic", "skipped", "install", "origin")
# The fields of its install: a version and a state, with a progress and an error if any.
INSTALL_FIELDS = frozenset({"version", "state", "progress", "error"})


class FileUpdateRecord(UpdateRecord):
    """Keeps what the robot keeps of its updates in the JSON file at ``path`` (``~`` is
    the user's home): an object of its owner's ``channel``, ``automatic`` switch and
    ``skipped`` version, and of its ``install`` (its ``version``, ``state``, ``progress``
    and ``error``) with its ``origin``, each ``null`` when none is kept.

    A file that cannot be read counts as nothing kept, and is logged: the robot then
    starts from its defaults, and the cloud sees no failure until the next one.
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
            if kept.install.progress is not None:
                install["progress"] = kept.install.progress
            if kept.install.error is not None:
                install["error"] = str(kept.install.error)
        value = {
            "channel": kept.channel,
            "automatic": kept.automatic,
            "skipped": kept.skipped,
            "install": install,
            "origin": None if kept.origin is None else str(kept.origin),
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
            if not isinstance(data, dict) or set(data) != set(FIELDS):
                raise ValueError("not what the robot keeps")
            install = data["install"]
            if install is not None:
                if (
                    not isinstance(install, dict)
                    or not set(install) <= INSTALL_FIELDS
                    or not isinstance(install.get("version"), str)
                ):
                    raise ValueError("not an install")
                install = Install(
                    install["version"],
                    install.get("state"),
                    install.get("progress"),
                    install.get("error"),
                )
            return Kept(
                data["channel"], data["automatic"], data["skipped"], install, data["origin"]
            )
        except (ValueError, TypeError):
            log.error("what the robot keeps of its updates in %s is not readable", self.path)
            return Kept()
