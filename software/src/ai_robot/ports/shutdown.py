# SPDX-License-Identifier: MIT
"""Shutting the robot down: its system stops every service, the robot's among them, and
powers off (docs/decisions/0033-set-up-from-the-power-button.md), or refuses and says what
blocks it (docs/decisions/0034-the-words-of-a-refused-shutdown.md)."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass

from ai_robot.ports.base import Port


@dataclass(frozen=True)
class Blocker:
    """What blocks a shutdown: another program's lock, with ``who`` and ``why`` as it gave
    them, or one of the robot's own, by its ``reason``, whose words are the screen's."""

    who: str = ""
    why: str = ""
    reason: str | None = None


class ShutdownRefused(ConnectionError):
    """The system refused the shutdown: ``blockers`` are what blocks it, in the order the
    system lists them, and empty when it names none."""

    def __init__(self, text: str, blockers: Iterable[Blocker] = ()) -> None:
        super().__init__(text)
        self.blockers = tuple(blockers)


class Shutdown(Port):
    """Asks the system to shut the robot down cleanly and power it off."""

    @abstractmethod
    async def power_off(self) -> None:
        """Ask for the shutdown; it goes on once this returns, and stops the robot's
        software with the rest. ``ShutdownRefused`` if the system refuses, and another
        ``ConnectionError`` if it does not answer."""
