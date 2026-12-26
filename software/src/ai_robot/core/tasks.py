# SPDX-License-Identifier: MIT
"""Tasks that run beside what started them, outside a ``TaskGroup``, whose failure the
owner would not see by itself."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Coroutine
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
