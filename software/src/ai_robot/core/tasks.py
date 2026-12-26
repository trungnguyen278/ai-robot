# SPDX-License-Identifier: MIT
"""Tasks that run beside what started them, outside a ``TaskGroup``, whose failure the
owner would not see by itself."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, TypeVar

T = TypeVar("T")

_running: set[asyncio.Task[Any]] = set()


def start_task(work: Coroutine[Any, Any, T], name: str, log: logging.Logger) -> asyncio.Task[T]:
    """Run ``work`` as the task ``name``, and log its failure as soon as it fails.

    asyncio alone does neither of these. It reports a failure nobody awaited only when the
    task is garbage collected (``Future.__del__``), so a task that its owner keeps ends
    unseen; and it holds only weak references to its tasks, so one that nobody keeps may
    disappear while it runs (``asyncio.create_task``'s documentation).
    """
    task = asyncio.create_task(work, name=name)
    _running.add(task)
    task.add_done_callback(_running.discard)
    task.add_done_callback(functools.partial(_report, log))
    return task


def _report(log: logging.Logger, task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        log.error("%s failed", task.get_name(), exc_info=error)


class Saves:
    """The saves of what a module keeps in a file: one at a time, in the order asked,
    each a task of its own, so that a stop cuts none short and loses none.

    A save runs in a thread, which nothing stops once it has begun (``Future.cancel``,
    concurrent.futures). If its caller were cancelled, as the app cancels each module's
    ``run`` at a stop, the next save could start beside it and land first, and a save that
    waited for its turn would never run: the file would miss the last change. Here a
    caller that is cancelled leaves its save to run, and the module's ``stop`` waits for
    the last one asked (``landed``), as Android completes the writes in flight before a
    component stops (``SharedPreferences.Editor.apply``, API level 9, read 2026-12-26).
    """

    def __init__(self, what: str, log: logging.Logger) -> None:
        self.what = what
        self.log = log
        self._turns = asyncio.Lock()  # wakes its first waiter: saves land in the order asked
        self._pending: set[asyncio.Task[None]] = set()

    async def run(self, save: Callable[[], Awaitable[None]]) -> None:
        """Run ``save`` once those asked before have landed, and wait for it. ``save``
        reads what it saves when its turn comes, so that the last to land holds the
        latest. Its failure is raised here, and logged even if nobody waits for it."""
        task = start_task(self._turn(save), f"saving {self.what}", self.log)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        await asyncio.shield(task)  # cancelled, the caller leaves the save to run

    async def _turn(self, save: Callable[[], Awaitable[None]]) -> None:
        async with self._turns:
            await save()

    async def landed(self) -> None:
        """Wait until every save asked has landed, or failed: a module's ``stop`` does,
        which the app gives ``[app] shutdown_step_timeout``."""
        while self._pending:
            await asyncio.wait(set(self._pending))
