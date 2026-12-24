# SPDX-License-Identifier: MIT
"""The robot's buttons, as people press and release them
(docs/decisions/0033-set-up-from-the-power-button.md)."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from ai_robot.ports.base import Port


class Button(StrEnum):
    """A button of the robot."""

    POWER = "power"  # its power button: the Pi 5's own, or a switch on the board's J2 pads


@dataclass(frozen=True, slots=True)
class ButtonEvent:
    """``button`` went down (``pressed``), or came back up, at ``time``: when the button
    changed, not when the robot read it, on the clock of the robot's event loop
    (``loop.time()``), as Android's input system keeps the time the kernel gave each key
    event (frameworks/native, services/inputflinger/reader/EventHub.cpp; read
    2026-12-24)."""

    button: Button
    pressed: bool
    time: float


class Buttons(Port):
    """Tells each press and release of the robot's buttons, in the order they came.

    An adapter that reads a button in the system's place, as the power button is read in
    logind's, gives it back to the system once it can no longer read it, and when it
    closes: a robot whose software has stopped still shuts down on a press.
    """

    @abstractmethod
    async def event(self) -> ButtonEvent:
        """Wait for the next press or release; a wait cancelled, as by a timeout, loses
        none. ``ConnectionError`` once the buttons can no longer be read, then at each
        call."""

    @abstractmethod
    def event_nowait(self) -> ButtonEvent | None:
        """The next press or release if one has come already, or ``None``, without
        waiting: what a timeout ending a wait in the same moment would otherwise hide.
        ``ConnectionError`` as ``event``."""
