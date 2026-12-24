# SPDX-License-Identifier: MIT
"""What the robot keeps of set-up, in a JSON file."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from ai_robot.adapters.files import json_file
from ai_robot.core.data import read_json
from ai_robot.ports.setup import SetupKept, SetupRecord

log = logging.getLogger(__name__)


class FileSetupRecord(SetupRecord):
    """Keeps what the robot keeps of set-up in the JSON file at ``path`` (``~`` is the
    user's home): an object whose ``failures`` counts the failed attempts in the windows
    that set-up opened by itself.

    A file that cannot be read counts as nothing kept, and is logged: the robot then
    counts from zero, as after someone asked for set-up. Only the robot writes it, whole
    or not at all (``json_file.write``).
    """

    def __init__(self, *, path: str) -> None:
        if not path:
            raise ValueError("path must not be empty")
        self.path = Path(path).expanduser()

    async def load(self) -> SetupKept:
        return await asyncio.to_thread(self._load)

    async def save(self, kept: SetupKept) -> None:
        await asyncio.to_thread(json_file.write, self.path, {"failures": kept.failures})

    def _load(self) -> SetupKept:
        try:
            data = read_json(self.path.read_bytes())  # a file of any content: nesting is bounded
        except FileNotFoundError:
            return SetupKept()
        except (OSError, ValueError) as error:
            log.error("cannot read what the robot keeps of set-up in %s: %s", self.path, error)
            return SetupKept()
        failures = data.get("failures") if isinstance(data, dict) else None
        # A bool is an int in Python, and no count.
        if not isinstance(failures, int) or isinstance(failures, bool) or failures < 0:
            log.error("what the robot keeps of set-up in %s is not readable", self.path)
            return SetupKept()
        return SetupKept(failures)
