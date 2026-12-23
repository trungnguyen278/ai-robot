# SPDX-License-Identifier: MIT
"""Shutting the robot down: its system stops every service, the robot's among them, and
powers off (docs/decisions/0033-set-up-from-the-power-button.md)."""

from __future__ import annotations

from abc import abstractmethod

from ai_robot.ports.base import Port


class Shutdown(Port):
    """Asks the system to shut the robot down cleanly and power it off."""

    @abstractmethod
    async def power_off(self) -> None:
        """Ask for the shutdown; it goes on once this returns, and stops the robot's
        software with the rest. ``ConnectionError`` if the system refuses, or does not
        answer."""
