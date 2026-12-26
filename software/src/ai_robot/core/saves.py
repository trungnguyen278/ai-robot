# SPDX-License-Identifier: MIT
"""Saving what a module keeps across restarts, in the order asked, and never after a
factory reset erased it (docs/decisions/0039-the-erase-waits-for-the-saves.md)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ai_robot.core.module import Module
from ai_robot.core.tasks import start_task
from ai_robot.messages import Resetting, SavesBegan, SavesEnded


class Saves:
    """The saves of one module, of what a factory reset erases: one at a time, in the
    order asked, each a task of its own.

    Create it in the module's ``__init__``, so that it hears a reset before any module
    starts; ``begin`` in ``start``, before the first save; ``run`` each save; run
    ``serve`` in ``run``, and ``close`` it in ``stop``.

    A save runs in a thread, which nothing stops once it has begun (``Future.cancel``,
    concurrent.futures).

    - **At a stop,** the app cancels each module's ``run``. If a save's caller were
      cancelled with it, the next save could start beside it and land first, and a save
      that waited for its turn would never run: the file would miss the last change. Here
      a caller that is cancelled leaves its save to run, and ``close`` waits for the last
      one asked, as Android completes the writes in flight before a component stops
      (``SharedPreferences.Editor.apply``, API level 9, read 2026-12-26).
    - **Once a factory reset began** (``Resetting``), no save begins: nothing of what it
      erases may come back (PRIV-6). Once those under way have landed, or failed, the
      reset hears so (``SavesEnded``), and erases only then.
    """

    def __init__(self, module: Module, what: str) -> None:
        self.what = what
        self._module = module
        self._resets = module.bus.subscribe(Resetting)
        self._begun = False
        self._ended = False  # a factory reset began
        self._turns = asyncio.Lock()  # wakes its first waiter: saves land in the order asked
        self._pending: set[asyncio.Task[None]] = set()

    def begin(self) -> None:
        """Tell the reset that this module saves: it waits for the last one."""
        self._begun = True
        self._module.bus.publish(SavesBegan(self._module.name))

    async def run(self, save: Callable[[], Awaitable[None]]) -> None:
        """Run ``save`` once those asked before have landed, and wait for it. ``save``
        reads what it saves when its turn comes, so that the last to land holds the
        latest. Its failure is raised here, and logged even if nobody waits for it. Once
        a factory reset began, it does not run."""
        if not self._begun:
            raise RuntimeError(f"module {self._module.name!r} saves before it said that it does")
        task = start_task(self._turn(save), f"saving {self.what}", self._module.log)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        await asyncio.shield(task)  # cancelled, the caller leaves the save to run

    async def _turn(self, save: Callable[[], Awaitable[None]]) -> None:
        async with self._turns:
            # The reset's news may still wait to be read, as when a save's turn comes first.
            if not self._ended and not self._resets.pending:
                await save()

    async def serve(self) -> None:
        """Once a factory reset begins, begin no more saves, and tell it once those under
        way have landed, or failed."""
        await self._resets.get()
        self._ended = True
        await self._landed()
        self._module.bus.publish(SavesEnded(self._module.name))

    async def close(self) -> None:
        """Wait until every save asked has landed, or failed, within the time that the app
        gives a module's ``stop`` (``[app] shutdown_step_timeout``)."""
        await self._landed()
        self._resets.close()

    async def _landed(self) -> None:
        while self._pending:
            await asyncio.wait(set(self._pending))
