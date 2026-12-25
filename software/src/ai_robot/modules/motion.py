# SPDX-License-Identifier: MIT
"""Motion: the tracks, the neck and the arms."""

from __future__ import annotations

from ai_robot.core.module import Module, ModuleContext
from ai_robot.ports import Body, RangeSensor


class MotionModule(Module):
    """Moves the body.

    Every drive command expires (see ``DriveBase.drive``), the body controller stops the
    robot on its own when the Pi goes silent, and the body refuses to move from the press
    of its emergency stop until a person restarts it (``Body``); this module adds the
    checks the Pi can make. Planned: motion requests from behavior, gestures, turning the
    head towards a person, stopping for obstacles, and the restart, which a person asks
    for (docs/decisions/0036-the-emergency-stop.md).
    """

    owns = ("body", "range")

    def __init__(self, ctx: ModuleContext) -> None:
        super().__init__(ctx)
        self.body = self.port("body", Body)
        self.range_sensor = self.port("range", RangeSensor)

    async def start(self) -> None:
        await self.body.chassis.stop()

    async def stop(self) -> None:
        try:
            await self.body.chassis.stop()
        finally:
            await self.body.joints.hold()
