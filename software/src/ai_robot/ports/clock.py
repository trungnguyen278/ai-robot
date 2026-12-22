# SPDX-License-Identifier: MIT
"""The time, as far as the robot can trust it."""

from __future__ import annotations

from abc import abstractmethod

from ai_robot.ports.base import Port


class Clock(Port):
    """The robot's clock, once the system has synchronized it. The Pi 5's real-time
    clock keeps time only with power or a battery of its own, and the robot's parts list
    none (hardware/components/raspberry-pi-5.md; hardware/bom.csv), so a boot after its
    power was cut runs on a time that it cannot trust until NTP has set it. What counts
    time across restarts, such as the hold on its installs, reads it here
    (docs/decisions/0029-download-then-install.md, decision 8)."""

    @abstractmethod
    async def now(self) -> float | None:
        """The time now, in seconds since the epoch, if the system says that its clock is
        synchronized; ``None`` if it does not. An exception, such as ``OSError``, if the
        system cannot say."""
