# SPDX-License-Identifier: MIT
"""Waiting in tests: for a condition, with a timeout, never for a fixed time."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

POLL = 0.01  # seconds between two looks at the condition

T = TypeVar("T")


async def until(condition: Callable[[], object], timeout: float) -> None:
    """Return once ``condition()`` is true; fail after ``timeout`` seconds."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(POLL)


async def within(awaitable: Awaitable[T], timeout: float) -> T:
    """Await ``awaitable``; fail after ``timeout`` seconds. In ``asyncio.wait_for``'s place,
    which can swallow a cancellation on Python 3.11 (python/cpython#86296)."""
    async with asyncio.timeout(timeout):
        return await awaitable
