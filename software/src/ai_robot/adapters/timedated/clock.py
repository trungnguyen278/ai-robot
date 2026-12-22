# SPDX-License-Identifier: MIT
"""The robot's clock, synchronized or not, as systemd-timedated says it on D-Bus
(org.freedesktop.timedate1(5)).

Its ``NTPSynchronized`` property says whether the kernel holds the time as synchronized:
systemd v259's timedated reads it from ``adjtimex``, as an estimated error below 16 s
(``timedated.c``, ``ntp_synced``), which chrony sets once it has synchronized the clock
(484d5c5's ``sys_timex.c``, ``set_sync_status``; both read 2026-12-22). The property
emits no signal when it changes, so the robot reads it each time it needs the time.
"""

from __future__ import annotations

import time

from dbus_fast.aio import MessageBus

from ai_robot.adapters.dbus import call, connect
from ai_robot.ports.clock import Clock

# Fixed by systemd-timedated and D-Bus (org.freedesktop.timedate1(5)).
TIMEDATE = "org.freedesktop.timedate1"
TIMEDATE_PATH = "/org/freedesktop/timedate1"
PROPERTIES = "org.freedesktop.DBus.Properties"


class TimedatedClock(Clock):
    """The system's clock, through systemd-timedated on the D-Bus ``bus``: ``system``, or
    the address of another bus, as the tests use."""

    def __init__(self, *, bus: str) -> None:
        self.bus_address = bus
        self._bus: MessageBus | None = None

    async def open(self) -> None:
        self._bus = await connect(self.bus_address)

    async def close(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None

    async def now(self) -> float | None:
        assert self._bus is not None, "the clock is not open"
        (value,) = await call(
            self._bus,
            TIMEDATE,
            TIMEDATE_PATH,
            PROPERTIES,
            "Get",
            "ss",
            [TIMEDATE, "NTPSynchronized"],
        )
        if value.signature != "b":
            raise OSError("systemd-timedated's NTPSynchronized is not true or false")
        return time.time() if value.value else None
