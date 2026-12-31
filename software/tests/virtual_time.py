# SPDX-License-Identifier: MIT
"""Virtual time in tests: an event loop whose clock jumps to its next timer as soon as it
has nothing else to do. A test of waits is then exact, whatever the runner's speed, and
takes only the time of its work.

- **As Trio's** ``MockClock(autojump_threshold=0)`` does, which "will jump whenever all
  tasks are blocked" (trio.testing, read on 2026-12-27). On asyncio, the loop's
  ``time()`` is virtual, and so is its selector's wait: ``BaseEventLoop._run_once`` asks
  the selector to wait until its next timer, by ``time()`` (CPython 3.11 to 3.14). This
  selector looks at what is ready without waiting, and moves the clock to the timer when
  nothing is.
- **Threads:** no time passes while one works for the loop (``run_in_executor``, which
  ``asyncio.to_thread`` and ``getaddrinfo`` use, and the executor's shutdown): the loop
  waits for it as it would. A thread whose waiter was cancelled is not waited for: the
  clock may jump while it still works.
- **Input and output** that the loop does not do itself, as a server in another thread
  or process, would find the clock jumped ahead: a test on virtual time keeps all of
  its own in the loop.
- **A test that is stuck fails at once** (``Stuck``): with no timer set, no thread at work
  for the loop and nothing to hear from, nothing can happen in it any more. On the wall
  clock, it would wait without end. It cannot see what wakes the loop from elsewhere: a
  thread of the test's own, a signal, or on Python 3.11 the end of a subprocess. A test
  that waits for one of these runs on the wall clock.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import selectors
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

T = TypeVar("T")


class Stuck(RuntimeError):
    """Nothing can happen in the loop any more."""


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop on virtual time, which starts at zero."""

    def __init__(self) -> None:
        self.virtual_now = 0.0
        self.thread_work = 0  # what threads do for the loop, not yet back
        super().__init__(_Jumping(self))
        # The loop runs at once a timer due within its clock's resolution (``_run_once``),
        # which is 15.6 ms on Windows until Python 3.13 (its What's New, ``time``): virtual
        # time keeps only enough to absorb the rounding of a jump. It must also change the
        # clock when added to it, or CPython 3.11 to 3.14 spin for ever: 1e-9 no longer does
        # after 194 days (2**24 s; python/cpython#145703), 1e-6 does for 500 years. CPython
        # 3.16 has no such attribute, and needs none (python/cpython#161032).
        self._clock_resolution = 1e-6

    def time(self) -> float:
        return self.virtual_now

    def run_in_executor(
        self, executor: concurrent.futures.Executor | None, func: Callable[..., T], *args: Any
    ) -> asyncio.Future[T]:
        future = super().run_in_executor(executor, func, *args)
        self.thread_work += 1
        future.add_done_callback(self._back)
        return future

    async def shutdown_default_executor(self, *args: Any) -> None:
        self.thread_work += 1  # it joins the executor's threads in a thread of its own
        try:
            await super().shutdown_default_executor(*args)
        finally:
            self.thread_work -= 1

    def _back(self, _: asyncio.Future[Any]) -> None:
        self.thread_work -= 1


class _Jumping(selectors.DefaultSelector):
    """The selector of a loop on virtual time."""

    def __init__(self, loop: VirtualTimeLoop) -> None:
        super().__init__()
        self._loop = loop

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if ready or (timeout is not None and timeout <= 0):
            return ready
        if timeout is None and not self._loop.thread_work and len(self.get_map()) == 1:
            # Only the loop's own pipe is left, with which a thread wakes it. A task's repr
            # says where it waits.
            tasks = "\n".join(map(repr, asyncio.all_tasks(self._loop)))
            raise Stuck(f"no timer, no thread and nothing to hear from, while these wait:\n{tasks}")
        if timeout is None or self._loop.thread_work:
            return super().select(timeout)  # what only the system can end
        self._loop.virtual_now += timeout
        return []


def run(main: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run(main)``, on virtual time."""
    with asyncio.Runner(loop_factory=VirtualTimeLoop) as runner:
        return runner.run(main)
