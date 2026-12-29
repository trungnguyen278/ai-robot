# SPDX-License-Identifier: MIT
"""The robot's time zone and its clock: simulated, and the system's through
systemd-timedated, on a private D-Bus with a fake timedated (local_dbus.py)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from local_dbus import lose, private_bus
from waiting import until, within

from ai_robot.adapters.sim.clock import SimClock
from ai_robot.adapters.sim.time_zone import SimTimeZone

TIMEOUT = 10.0  # seconds that a test waits for what it needs, far above what that takes


def test_the_simulated_time_zone_takes_the_zones_python_knows() -> None:
    async def main() -> None:
        zone = SimTimeZone(zone="UTC")
        assert await zone.current() == "UTC"
        await zone.set("Asia/Ho_Chi_Minh")
        assert await zone.current() == "Asia/Ho_Chi_Minh"
        with pytest.raises(ValueError, match="not a time zone"):
            await zone.set("Mars/Olympus_Mons")
        assert await zone.current() == "Asia/Ho_Chi_Minh"

    asyncio.run(main())


def test_the_simulated_time_zone_starts_at_a_real_zone() -> None:
    with pytest.raises(ValueError, match="not a time zone"):
        SimTimeZone(zone="Asia/Saigon City")


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[str]:
    with private_bus(tmp_path) as address:
        yield address


@contextlib.asynccontextmanager
async def started(bus: str) -> AsyncIterator[tuple[Any, Any]]:
    from fake_timedated import FakeTimedated

    from ai_robot.adapters.timedated.time_zone import TimedatedTimeZone

    service = FakeTimedated(bus)
    await service.start()
    zone = TimedatedTimeZone(bus=bus)
    await zone.open()
    try:
        yield service, zone
    finally:
        await zone.close()
        await service.stop()


def test_timedated_reads_and_sets_the_time_zone(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (service, zone):
            assert await zone.current() == "UTC"
            await zone.set("Asia/Ho_Chi_Minh")
            assert service.zone == await zone.current() == "Asia/Ho_Chi_Minh"
            assert service.interactive == [False]  # nobody is asked to authenticate

    asyncio.run(main())


def test_timedated_refuses_a_zone_it_does_not_know(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (service, zone):
            with pytest.raises(ValueError, match="not a time zone the system knows"):
                await zone.set("Mars/Olympus_Mons")
            assert service.zone == "UTC"

    asyncio.run(main())


def test_a_robot_polkit_does_not_allow_cannot_set_it(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (service, zone):
            service.allowed = False
            with pytest.raises(OSError, match=r"refused the time zone: .*AccessDenied"):
                await zone.set("Europe/Paris")
            assert service.zone == "UTC"

    asyncio.run(main())


def test_the_time_zone_cannot_be_set_once_the_bus_is_lost(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (_, zone):
            await lose(bus)
            await until(lambda: not zone._bus.connected, TIMEOUT)
            with pytest.raises(OSError, match="cannot reach systemd-timedated"):
                await within(zone.set("Europe/Paris"), TIMEOUT)

    asyncio.run(main())


# ---- the clock, which says the time once the system synchronized it ----


def test_the_simulated_clock_says_the_time_only_while_synchronized() -> None:
    async def main() -> None:
        clock = SimClock(synchronized=False)
        assert await clock.now() is None
        clock.synchronized, clock.ahead = True, 3600.0
        now = await clock.now()
        assert now is not None and abs(now - 3600.0 - time.time()) < 1.0

    asyncio.run(main())


def test_the_simulated_clock_takes_only_true_or_false() -> None:
    with pytest.raises(ValueError, match="synchronized must be true or false"):
        SimClock(synchronized=1)  # type: ignore[arg-type]


def test_timedated_says_the_time_once_the_clock_is_synchronized(bus: str) -> None:
    async def main() -> None:
        from dbus_fast import Variant

        from ai_robot.adapters.timedated.clock import TimedatedClock

        async with started(bus) as (service, _):
            clock = TimedatedClock(bus=bus)
            await clock.open()
            try:
                assert await clock.now() is None
                service.synchronized = Variant("b", True)
                now = await clock.now()
                assert now is not None and abs(now - time.time()) < 1.0
                service.synchronized = Variant("s", "yes")
                with pytest.raises(OSError, match="NTPSynchronized is not true or false"):
                    await clock.now()
                await service.stop()  # no timedated on the bus: the system cannot say
                with pytest.raises(OSError, match=r"Properties\.Get failed"):
                    await clock.now()
            finally:
                await clock.close()

    asyncio.run(main())
