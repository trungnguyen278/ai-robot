# SPDX-License-Identifier: MIT
"""Simulated buttons, which tests press."""

from __future__ import annotations

import asyncio

from ai_robot.ports.buttons import Button, ButtonEvent, Buttons


class SimButtons(Buttons):
    """Tells the presses and releases that ``press`` and ``release`` make, in that order,
    each at the time given, or else at the moment it is made; after ``lose``, the buttons
    can no longer be read."""

    def __init__(self) -> None:
        self._events: asyncio.Queue[ButtonEvent | None] = asyncio.Queue()
        self.lost = False

    async def event(self) -> ButtonEvent:
        if self.lost:
            raise ConnectionError("the simulated buttons can no longer be read")
        return self._told(await self._events.get())

    def event_nowait(self) -> ButtonEvent | None:
        if self.lost:
            raise ConnectionError("the simulated buttons can no longer be read")
        try:
            return self._told(self._events.get_nowait())
        except asyncio.QueueEmpty:
            return None

    def press(self, button: Button = Button.POWER, *, at: float | None = None) -> None:
        self._events.put_nowait(ButtonEvent(button, pressed=True, time=self._time(at)))

    def release(self, button: Button = Button.POWER, *, at: float | None = None) -> None:
        self._events.put_nowait(ButtonEvent(button, pressed=False, time=self._time(at)))

    def lose(self) -> None:
        self.lost = True
        self._events.put_nowait(None)  # for a wait under way

    @staticmethod
    def _told(event: ButtonEvent | None) -> ButtonEvent:
        if event is None:
            raise ConnectionError("the simulated buttons can no longer be read")
        return event

    @staticmethod
    def _time(at: float | None) -> float:
        return asyncio.get_running_loop().time() if at is None else at
