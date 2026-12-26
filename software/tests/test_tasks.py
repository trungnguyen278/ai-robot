# SPDX-License-Identifier: MIT
"""The tasks that run beside what started them (core/tasks.py)."""

from __future__ import annotations

import asyncio
import gc
import logging
import weakref

import pytest
from waiting import until

from ai_robot.core.tasks import start_task

TIMEOUT = 5.0
log = logging.getLogger("ai_robot.tests")


def test_a_failure_is_logged_while_the_task_is_kept(caplog: pytest.LogCaptureFixture) -> None:
    async def fail() -> None:
        raise RuntimeError("planted")

    async def main() -> None:
        task = start_task(fail(), "the test's work", log)
        await until(task.done, TIMEOUT)
        await asyncio.sleep(0)  # the turn that runs its callbacks
        [record] = caplog.records  # with the task still kept, so asyncio says nothing
        assert (record.name, record.getMessage()) == (log.name, "the test's work failed")
        assert record.exc_info is not None and record.exc_info[1] is task.exception()

    asyncio.run(main())


def test_what_ends_well_or_is_cancelled_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    async def answer() -> int:
        return 42

    async def main() -> None:
        assert await start_task(answer(), "an answer", log) == 42
        waiting = start_task(asyncio.sleep(TIMEOUT), "a wait", log)
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    asyncio.run(main())
    assert caplog.records == []


def test_a_task_that_nobody_keeps_is_kept_until_it_ends() -> None:
    """asyncio holds its tasks weakly, so the collector may take one that waits for what
    only it refers to."""
    ended: list[bool] = []

    async def work() -> None:
        own = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(0.05):  # its timer is what ends the wait
                await own
        except TimeoutError:
            ended.append(True)

    async def forgotten() -> None:
        never = asyncio.Event()
        try:
            await never.wait()
        except GeneratorExit:
            ended.append(False)
            raise

    async def main() -> None:
        task = weakref.ref(start_task(work(), "work", log))
        start_task(forgotten(), "forgotten", log)
        await asyncio.sleep(0)
        gc.collect()
        assert ended == []
        await until(lambda: ended, TIMEOUT)
        assert ended == [True]
        await asyncio.sleep(0)  # the turn that runs its callbacks
        gc.collect()
        assert task() is None  # nor is it kept once it ended

    asyncio.run(main())
