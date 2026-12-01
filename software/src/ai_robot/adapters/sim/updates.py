# SPDX-License-Identifier: MIT
"""A simulated updater, and the robot's last failed install kept in memory."""

from __future__ import annotations

import asyncio
import logging

from ai_robot.ports.updates import Install, Updater, UpdateRecord, UpdateState

log = logging.getLogger(__name__)


class SimUpdater(Updater):
    """Follows ``channel``, which offers ``offers`` (in SemVer; ``""`` for nothing), and
    installs updates by itself if ``automatic``, as the robot's owner allows. It installs
    nothing: each look finds the same offer. Tests drive it (``become``)."""

    def __init__(self, *, channel: str, automatic: bool, offers: str) -> None:
        self.current = UpdateState(channel, automatic, offers or None)
        self.looks = 0  # how many times it was asked to look at its channel
        self._states: asyncio.Queue[UpdateState] = asyncio.Queue()
        self._states.put_nowait(self.current)

    async def state(self) -> UpdateState:
        return await self._states.get()

    async def check(self) -> None:
        self.looks += 1
        log.info("the simulated updater looks at its channel, %s", self.current.channel)

    def become(self, state: UpdateState) -> None:
        """The updater's state changes to ``state``."""
        self.current = state
        self._states.put_nowait(state)


class SimUpdateRecord(UpdateRecord):
    """Starts with no failed install kept; forgets on stop."""

    def __init__(self) -> None:
        self.failed: Install | None = None
        self.saves = 0  # how many times it was asked to keep one, or none

    async def load(self) -> Install | None:
        return self.failed

    async def save(self, failed: Install | None) -> None:
        self.saves += 1
        self.failed = failed
