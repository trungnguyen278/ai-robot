# SPDX-License-Identifier: MIT
"""The fake cloud itself: what the tests of the cloud link rely on it to do."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest
from aiohttp import WSMessage, WSMsgType
from fake_cloud import TIMEOUT, CloudSide, FakeCloud
from waiting import until

# Seconds in which a side that still read would have read a frame that reached it.
READ_WITHIN = 0.5


def client_frame(opcode: int, payload: bytes) -> bytes:
    """A whole frame from a client: FIN set and masked, with a key of zeros, which leaves the
    payload as it is (RFC 6455, 5.2 and 5.3)."""
    assert len(payload) < 126  # a 7-bit length
    return bytes([0x80 | opcode, 0x80 | len(payload)]) + bytes(4) + payload


PING = client_frame(0x1, json.dumps({"type": "ping", "received": 0}).encode())
CLOSE = client_frame(0x8, (1000).to_bytes(2, "big"))


@contextlib.asynccontextmanager
async def connected() -> AsyncIterator[tuple[CloudSide, asyncio.Transport]]:
    """The fake cloud's side of a connection, and the client's transport, which writes the
    test's frames as they are."""
    cloud = FakeCloud({})
    await cloud.start()
    cloud.tokens.add("token")
    try:
        async with (
            aiohttp.ClientSession() as http,
            http.ws_connect(
                cloud.url + "/device/v3/link", headers={"Authorization": "Bearer token"}
            ) as ws,
        ):
            yield await cloud.connection(), ws._writer.transport
    finally:
        await cloud.stop()
    assert cloud.problems == []


@pytest.mark.parametrize("held", ["ping", "close"])
def test_a_stalled_side_takes_nothing_that_reached_it_before(held: str) -> None:
    """Two frames come in one read, and the side stalls once it has taken the first: the
    second stays held, as does a Close sent after, until the side reads again."""

    async def main() -> None:
        async with connected() as (side, transport):
            take = side._take

            async def take_then_stall(message: dict[str, Any]) -> None:
                await take(message)
                side._take = take  # type: ignore[method-assign]
                side.stall()

            side._take = take_then_stall  # type: ignore[method-assign]
            # One write, which reaches the side in one read, both frames together.
            transport.write(PING + (PING if held == "ping" else CLOSE))
            await until(lambda: side.stalled, TIMEOUT)
            if held == "ping":
                transport.write(CLOSE)
            await asyncio.sleep(READ_WITHIN)
            assert len(side.pings) == 1
            assert not side.ws.closed  # a Close it took would have been answered

            side.unstall()
            await until(side.closed.is_set, TIMEOUT)
            assert len(side.pings) == (2 if held == "ping" else 1)
            assert side.close_code == 1000

    asyncio.run(main())


def test_a_side_stalled_while_it_waits_reads_nothing_more() -> None:
    """The side stalls while it waits for a frame, with none held, as when a test stalls it
    between the robot's pings: a ping sent then reaches it only once it reads again."""

    async def main() -> None:
        async with connected() as (side, transport):
            side.stall()
            transport.write(PING)
            await asyncio.sleep(READ_WITHIN)
            assert side.pings == []

            side.unstall()
            await until(lambda: side.pings, TIMEOUT)
            transport.write(CLOSE)
            await until(side.closed.is_set, TIMEOUT)

    asyncio.run(main())


def test_a_frame_handed_over_as_the_side_stalls_waits_until_it_reads_again() -> None:
    """A frame that reaches the side's ``receive`` in the same step as the stall, as one
    the robot sent just then: the side takes it only once it reads again."""

    async def main() -> None:
        async with connected() as (side, transport):
            await until(lambda: side.ws._waiting, TIMEOUT)  # run() waits in receive()
            reader = side.ws._reader
            assert reader is not None
            # No await between the two: receive() gets the frame after the stall.
            ping = json.dumps({"type": "ping", "received": 0})
            reader.feed_data(WSMessage(WSMsgType.TEXT, ping, None), 0)
            side.stall()
            await asyncio.sleep(READ_WITHIN)
            assert side.pings == []

            side.unstall()
            await until(lambda: side.pings, TIMEOUT)
            transport.write(CLOSE)
            await until(side.closed.is_set, TIMEOUT)

    asyncio.run(main())
