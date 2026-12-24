# SPDX-License-Identifier: MIT
"""A simulated shutdown: the system goes on, and the robot with it."""

from __future__ import annotations

import logging

from ai_robot.ports.shutdown import Blocker, Shutdown, ShutdownRefused

log = logging.getLogger(__name__)


class SimShutdown(Shutdown):
    """Counts the shutdowns asked, so that tests can see them; while ``refusing``, refuses
    them, as a system that does not allow the robot's user to shut it down, naming the
    ``blockers`` as what blocks it."""

    def __init__(self) -> None:
        self.asked = 0
        self.refusing = False
        self.blockers: list[Blocker] = []

    async def power_off(self) -> None:
        self.asked += 1
        if self.refusing:
            raise ShutdownRefused("the simulated system refuses to shut down", self.blockers)
        log.info("the simulated system would shut down now")
