# SPDX-License-Identifier: MIT
"""What a module saves (core/saves.py): in the order asked, whole at a stop, and never
after a factory reset erased it (docs/decisions/0039)."""

from __future__ import annotations

import asyncio
import logging

import pytest
from buses import QUEUE
from waiting import within

from ai_robot.core.bus import Bus
from ai_robot.core.module import Module, ModuleContext, RobotInfo
from ai_robot.core.saves import Saves
from ai_robot.messages import ResetStage, Resetting, SavesBegan, SavesEnded

TIMEOUT = 5.0
log = logging.getLogger("ai_robot.tests")


class Keeper:
    """A module that saves ``value``; the first save it begins lands only once ``go``."""

    def __init__(self) -> None:
        self.bus = Bus(QUEUE)
        self.began = self.bus.subscribe(SavesBegan)
        self.ended = self.bus.subscribe(SavesEnded)
        robot = RobotInfo(display_name="Robot", kind="robot", model="concept-v0")
        self.saves = Saves(Module(ModuleContext("keeper", self.bus, {}, robot, log)), "a value")
        self.value = 1
        self.landed: list[int] = []
        self.begun, self.go = asyncio.Event(), asyncio.Event()

    async def save(self) -> None:
        value = self.value  # what it saves, read when its turn comes
        first = not self.begun.is_set()
        self.begun.set()
        if first:
            await self.go.wait()
        self.landed.append(value)

    def ask(self) -> asyncio.Task[None]:
        return asyncio.create_task(self.saves.run(self.save))


def test_saves_land_in_the_order_asked_though_their_callers_are_cancelled() -> None:
    """As a save in a thread runs on once begun, one whose caller is cancelled, as at a
    stop, still runs; the next starts only once it has landed, and runs though its caller
    is cancelled too; ``close`` waits for both."""

    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()
        first = keeper.ask()
        await within(keeper.begun.wait(), TIMEOUT)
        keeper.value = 2
        second = keeper.ask()
        await asyncio.sleep(0)  # it waits for its turn
        first.cancel()
        second.cancel()
        keeper.go.set()
        await within(keeper.saves.close(), TIMEOUT)
        assert keeper.landed == [1, 2]
        for caller in (first, second):
            with pytest.raises(asyncio.CancelledError):
                await caller

    asyncio.run(main())


def test_a_stop_waits_for_a_save_asked_meanwhile_then_hears_no_more() -> None:
    """As one of a task that the module cancels as it stops."""

    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()

        async def slowly() -> None:
            for _ in range(10):  # turns enough for a wait of the first alone to end
                await asyncio.sleep(0)
            keeper.landed.append(2)

        first = keeper.ask()
        await within(keeper.begun.wait(), TIMEOUT)
        closing = asyncio.create_task(keeper.saves.close())
        await asyncio.sleep(0)  # it waits for the first
        second = asyncio.create_task(keeper.saves.run(slowly))
        await asyncio.sleep(0)
        keeper.go.set()
        await within(closing, TIMEOUT)
        assert keeper.landed == [1, 2]
        await within(asyncio.gather(first, second), TIMEOUT)
        keeper.bus.publish(Resetting(ResetStage.LEAVING))
        assert keeper.saves._resets.pending == 0

    asyncio.run(main())


def test_a_save_that_fails_fails_its_caller_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail() -> None:
        raise RuntimeError("planted")

    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()
        with pytest.raises(RuntimeError, match="planted"):
            await keeper.saves.run(fail)
        await asyncio.sleep(0)  # the turn that runs its callbacks
        [record] = caplog.records
        assert (record.name, record.getMessage()) == (log.name, "saving a value failed")
        await within(keeper.saves.close(), TIMEOUT)  # none left

    asyncio.run(main())


def test_once_a_reset_began_the_saves_end_with_the_one_under_way() -> None:
    """The reset hears that they have ended only once that one has landed; one that waits
    for its turn never runs, nor does one asked later."""

    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()
        assert await within(keeper.began.get(), TIMEOUT) == SavesBegan("keeper")
        serving = asyncio.create_task(keeper.saves.serve())
        under_way = keeper.ask()
        await within(keeper.begun.wait(), TIMEOUT)
        keeper.value = 2
        waiting = keeper.ask()
        await asyncio.sleep(0)  # it waits for its turn
        keeper.bus.publish(Resetting(ResetStage.LEAVING))
        for _ in range(10):  # turns enough to answer, were it not to wait
            await asyncio.sleep(0)
        assert keeper.ended.pending == 0 and keeper.landed == []
        keeper.go.set()
        assert await within(keeper.ended.get(), TIMEOUT) == SavesEnded("keeper")
        assert keeper.landed == [1]
        await within(asyncio.gather(serving, under_way, waiting), TIMEOUT)
        await within(keeper.saves.run(keeper.save), TIMEOUT)
        assert keeper.landed == [1] and keeper.ended.pending == 0

    asyncio.run(main())


def test_a_save_that_fails_ends_too_once_a_reset_began() -> None:
    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()
        serving = asyncio.create_task(keeper.saves.serve())
        begun = asyncio.Event()

        async def fail() -> None:
            begun.set()
            await keeper.go.wait()
            raise OSError("no space left on device")

        saving = asyncio.create_task(keeper.saves.run(fail))
        await within(begun.wait(), TIMEOUT)
        keeper.bus.publish(Resetting(ResetStage.LEAVING))
        keeper.go.set()
        assert await within(keeper.ended.get(), TIMEOUT) == SavesEnded("keeper")
        await within(serving, TIMEOUT)
        with pytest.raises(OSError):
            await saving

    asyncio.run(main())


def test_no_save_begins_while_the_reset_s_news_still_waits() -> None:
    """As at start, where a reset cut short says so before the modules run."""

    async def main() -> None:
        keeper = Keeper()
        keeper.saves.begin()
        keeper.go.set()
        keeper.bus.publish(Resetting(ResetStage.LEAVING))
        await within(keeper.saves.run(keeper.save), TIMEOUT)
        assert keeper.landed == []

    asyncio.run(main())


def test_a_module_that_never_said_that_it_saves_cannot_save() -> None:
    """The reset would not wait for it."""

    async def main() -> None:
        keeper = Keeper()
        keeper.go.set()
        with pytest.raises(RuntimeError, match="'keeper' saves before it said that it does"):
            await keeper.saves.run(keeper.save)
        assert keeper.landed == []

    asyncio.run(main())
