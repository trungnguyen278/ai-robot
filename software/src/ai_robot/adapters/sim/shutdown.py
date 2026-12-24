# SPDX-License-Identifier: MIT
"""A simulated shutdown: the system goes on, and the robot with it."""

from __future__ import annotations

import logging

from ai_robot.ports.shutdown import Shutdown

log = logging.getLogger(__name__)


class SimShutdown(Shutdown):
    """Counts the shutdowns asked, so that tests can see them; while ``refusing``, refuses
    them, as a system that does not allow the robot's user to shut it down."""

    def __init__(self) -> None:
        self.asked = 0
        self.refusing = False

    async def power_off(self) -> None:
        self.asked += 1
        if self.refusing:
            raise ConnectionError("the simulated system refuses to shut down")
        log.info("the simulated system would shut down now")
