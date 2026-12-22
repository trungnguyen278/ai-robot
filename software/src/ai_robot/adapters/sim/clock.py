# SPDX-License-Identifier: MIT
"""A simulated clock: this computer's, synchronized or not as set."""

from __future__ import annotations

import time

from ai_robot.ports.clock import Clock


class SimClock(Clock):
    """This computer's time, ``ahead`` by as many seconds as a test moves it, while
    ``synchronized``."""

    def __init__(self, *, synchronized: bool) -> None:
        if not isinstance(synchronized, bool):
            raise ValueError("synchronized must be true or false")
        self.synchronized = synchronized
        self.ahead = 0.0

    async def now(self) -> float | None:
        return time.time() + self.ahead if self.synchronized else None
