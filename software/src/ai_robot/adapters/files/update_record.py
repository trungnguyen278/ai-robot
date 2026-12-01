# SPDX-License-Identifier: MIT
"""The robot's last failed install, in a JSON file."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from ai_robot.adapters.files import json_file
from ai_robot.core.data import read_json
from ai_robot.ports.updates import Install, InstallState, UpdateRecord

log = logging.getLogger(__name__)


class FileUpdateRecord(UpdateRecord):
    """Keeps the last failed install in the JSON file at ``path`` (``~`` is the user's
    home): its ``version``, its ``error`` and how far it went (``progress``), or ``null``
    once another install started.

    A file that cannot be read counts as none, and is logged: the cloud then sees no
    failure until the next one.
    """

    def __init__(self, *, path: str) -> None:
        if not path:
            raise ValueError("path must not be empty")
        self.path = Path(path).expanduser()

    async def load(self) -> Install | None:
        return await asyncio.to_thread(self._load)

    async def save(self, failed: Install | None) -> None:
        value: dict[str, Any] | None = None
        if failed is not None:
            value = {"version": failed.version, "error": str(failed.error)}
            if failed.progress is not None:
                value["progress"] = failed.progress
        await asyncio.to_thread(json_file.write, self.path, value)

    def _load(self) -> Install | None:
        try:
            data = read_json(self.path.read_bytes())  # a file of any content: nesting is bounded
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            log.error("cannot read the robot's last failed install in %s: %s", self.path, error)
            return None
        if data is None:
            return None
        try:
            if not isinstance(data, dict) or not isinstance(data.get("version"), str):
                raise ValueError("not an install")
            version, progress, error = data["version"], data.get("progress"), data.get("error")
            return Install(version, InstallState.FAILED, progress, error)
        except ValueError:
            log.error("the robot's last failed install in %s is not one", self.path)
            return None
