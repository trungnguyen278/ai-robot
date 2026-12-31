# SPDX-License-Identifier: MIT
"""The event loop on virtual time that tests of waits run on (virtual_time.py)."""

from __future__ import annotations

import asyncio
import contextlib
import select
import socket
import threading
import time

import pytest
import virtual_time

TIMEOUT = 5.0  # for what comes over this computer's network


def test_the_clock_jumps_to_each_timer_once_nothing_else_is_to_do() -> None:
    """Waits of an hour take no hour here, and end in order, each at its time."""

    async def main() -> list[float]:
        loop = asyncio.get_running_loop()
        ended: list[float] = []

        async def wait(seconds: float) -> None:
            await asyncio.sleep(seconds)
            ended.append(loop.time())

        assert loop.time() == 0
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(wait(3600))
            tasks.create_task(wait(60))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(30):  # what never comes ends at its time limit
                await asyncio.Event().wait()
        ended.append(loop.time())
        return ended

    assert virtual_time.run(main()) == [60, 3600, 3630]


def test_no_time_passes_while_a_thread_works_for_the_loop() -> None:
    """Nor while the executor's threads end, as the loop closes: past the time limit of
    that end, Python 3.12 and later would warn."""

    async def main() -> None:
        loop = asyncio.get_running_loop()
        timer = asyncio.ensure_future(asyncio.sleep(1))
        await asyncio.to_thread(time.sleep, 0.05)  # had the clock jumped, the timer first
        assert loop.time() == 0 and not timer.done()
        await timer
        assert loop.time() == 1

    virtual_time.run(main())


def test_the_clock_still_runs_after_years() -> None:
    """Where a clock of 1e-9 s would stand still, and the loop spin for ever."""

    async def main() -> float:
        await asyncio.sleep(10 * 366 * 86_400)
        return asyncio.get_running_loop().time()

    assert virtual_time.run(main()) == 10 * 366 * 86_400


def test_a_test_that_is_stuck_fails_at_once_and_says_where_it_waits() -> None:
    async def main() -> None:
        await asyncio.sleep(1)
        await asyncio.Event().wait()

    with pytest.raises(virtual_time.Stuck, match=r"main\(\) running at .*test_virtual_time\.py"):
        virtual_time.run(main())


def test_a_test_that_waits_for_a_thread_or_a_socket_is_not_stuck() -> None:
    """Though no timer is set."""
    first, second = socket.socketpair()
    sender = threading.Timer(0.05, second.sendall, [b"!"])  # no thread of the loop's

    async def main() -> bytes:
        await asyncio.to_thread(time.sleep, 0.05)
        loop = asyncio.get_running_loop()
        heard = loop.create_future()
        loop.add_reader(first, lambda: heard.set_result(first.recv(1)))
        sender.start()
        try:
            return await heard
        finally:
            loop.remove_reader(first)

    with first, second:
        assert virtual_time.run(main()) == b"!"
        sender.join()


def test_what_is_ready_comes_before_the_clock_jumps() -> None:
    """A socket with something to read is read before a timer that is not yet due."""
    first, second = socket.socketpair()
    with first, second:
        second.sendall(b"!")
        readable, _, _ = select.select([first], [], [], TIMEOUT)
        assert readable == [first]  # it has come, over this computer's network

        async def main() -> None:
            loop = asyncio.get_running_loop()
            heard = loop.create_future()
            loop.add_reader(first, heard.set_result, None)
            try:
                async with asyncio.timeout(10):
                    await heard
            finally:
                loop.remove_reader(first)
            assert loop.time() == 0

        virtual_time.run(main())
