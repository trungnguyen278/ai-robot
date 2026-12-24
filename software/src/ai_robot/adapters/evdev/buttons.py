# SPDX-License-Identifier: MIT
"""The power button, read from its input device in logind's place
(docs/decisions/0033-set-up-from-the-power-button.md).

On the Pi 5, the board's power button, and a switch on its J2 pads, are the GPIO key
that its device tree names ``pwr_button``, and which the kernel's gpio-keys driver
reports as ``KEY_POWER`` (arch/arm64/boot/dts/broadcom/bcm2712-rpi-5-b.dts and
drivers/input/keyboard/gpio_keys.c, in Ubuntu's linux-raspi 7.0.0-1022.22; read
2026-12-24). logind reads that device too, and shuts the system down on a press: the
robot holds logind's ``handle-power-key`` lock for as long as it reads the key
(``adapters/systemd/logind.py``), and gives it back once it can no longer read it.

Each read of an input device returns whole events, ``struct input_event``
(Documentation/input/input.rst, include/uapi/linux/input.h); after ``SYN_DROPPED``, the
events up to the next ``SYN_REPORT`` are to be ignored
(Documentation/input/event-codes.rst). Each event has the time the kernel stamped it with,
on the wall clock unless the reader asks for another with ``EVIOCSCLOCKID``
(drivers/input/evdev.c, Linux v7.0). All read 2026-12-24.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import struct
import time
from pathlib import Path

from ai_robot.adapters.systemd import logind
from ai_robot.core.checks import positive
from ai_robot.ports.buttons import Button, ButtonEvent, Buttons

log = logging.getLogger(__name__)

# struct input_event as a 64-bit program reads it: the time, as a struct timeval, then
# the event's type, code and value (include/uapi/linux/input.h).
EVENT = struct.Struct("@llHHi")
READ_EVENTS = 64  # events read at once, more than a press and its release make
# include/uapi/linux/input-event-codes.h
EV_SYN = 0x00
EV_KEY = 0x01
SYN_REPORT = 0
SYN_DROPPED = 3
KEY_POWER = 116
RELEASED, PRESSED = 0, 1  # a key's values; 2, its autorepeat, says nothing new
MICROSECONDS = 1_000_000  # in a second, the unit of an event's time after its seconds
# EVIOCSCLOCKID, _IOW('E', 0xa0, int) in include/uapi/linux/input.h, encoded as
# include/uapi/asm-generic/ioctl.h encodes it: the direction (1, write) from bit 30, the
# argument's size from bit 16, the type from bit 8, the number from bit 0 (Linux v7.0).
EVIOCSCLOCKID = (1 << 30) | (struct.calcsize("@i") << 16) | (ord("E") << 8) | 0xA0
POWER_KEY_LOCK = "handle-power-key"
POWER_KEY_REASON = "power_key"  # of logind.REASONS


class EvdevButtons(Buttons):
    """Reads the power button from the input device named ``power``, found among the
    input class's devices in sysfs under ``sysfs`` and opened under ``devices``; asks
    logind, on the D-Bus ``bus`` (``system``, or another bus's address, as the tests use),
    for its lock on the power key, which it must grant within ``timeout`` seconds."""

    def __init__(self, *, power: str, sysfs: str, devices: str, bus: str, timeout: float) -> None:
        for name, value in (("power", power), ("sysfs", sysfs), ("devices", devices), ("bus", bus)):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must not be empty")
        self.power = power
        self.sysfs = Path(sysfs)
        self.devices = Path(devices)
        self.bus_address = bus
        self.timeout = positive("timeout", timeout)
        self._device: int | None = None  # the device's descriptor, while it is read
        self._lock: int | None = None  # the descriptor that holds logind's lock
        self._events: asyncio.Queue[ButtonEvent | None] = asyncio.Queue()
        self._dropped = False  # the device dropped events: ignore those up to SYN_REPORT
        self._lost = False

    async def open(self) -> None:
        path = await asyncio.to_thread(self._find)
        device = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # never blocks
        try:
            _keep_monotonic_time(device)
            # Only once the robot can read the key does logind stop handling it.
            lock = await logind.inhibit(
                self.bus_address, POWER_KEY_LOCK, POWER_KEY_REASON, self.timeout
            )
        except BaseException:
            os.close(device)
            raise
        self._device, self._lock = device, lock
        self._events = asyncio.Queue()
        self._dropped = self._lost = False
        asyncio.get_running_loop().add_reader(device, self._readable)

    async def close(self) -> None:
        self._release()

    async def event(self) -> ButtonEvent:
        if self._lost:
            raise ConnectionError("the power button can no longer be read")
        return _told(await self._events.get())

    def event_nowait(self) -> ButtonEvent | None:
        if self._device is not None and self._events.empty():
            self._readable()  # what the kernel holds that the loop has not read yet
        if self._lost:
            raise ConnectionError("the power button can no longer be read")
        try:
            return _told(self._events.get_nowait())
        except asyncio.QueueEmpty:
            return None

    def _find(self) -> Path:
        """The device node of the input device named ``power``, as its sysfs ``name``
        attribute says (drivers/input/input.c), with its trailing white space ignored, as
        udev's ``ATTRS`` ignores it (udev(7), systemd v259). A name is bytes: one that a
        program gives its own device through uinput need not be text."""
        power = self.power.encode()
        for entry in sorted(self.sysfs.glob("event*")):
            try:
                name = (entry / "device" / "name").read_bytes().rstrip()
            except OSError:  # gone since, or not an input device
                continue
            if name == power:
                return self.devices / entry.name
        raise ConnectionError("no input device has the name that the power setting gives")

    def _readable(self) -> None:
        assert self._device is not None
        try:
            data = os.read(self._device, EVENT.size * READ_EVENTS)
        except BlockingIOError:
            return
        except OSError as error:
            self._lose(f"the power button's device failed: {error.strerror}")
            return
        if not data:
            self._lose("the power button's device has closed")
            return
        if len(data) % EVENT.size:
            self._lose("the power button's device sent part of an event")
            return
        for seconds, microseconds, kind, code, value in EVENT.iter_unpack(data):
            self._take(kind, code, value, seconds + microseconds / MICROSECONDS)

    def _take(self, kind: int, code: int, value: int, stamp: float) -> None:
        if kind == EV_SYN:
            if code == SYN_DROPPED:
                log.warning("the power button's device dropped events: a press may be lost")
                self._dropped = True
            elif code == SYN_REPORT:
                self._dropped = False
            return
        if self._dropped or kind != EV_KEY or code != KEY_POWER or value not in (RELEASED, PRESSED):
            return
        self._events.put_nowait(ButtonEvent(Button.POWER, pressed=value == PRESSED, time=stamp))

    def _lose(self, why: str) -> None:
        log.error("%s: logind handles the power button again", why)
        self._release()
        self._lost = True
        self._events.put_nowait(None)  # for a wait under way

    def _release(self) -> None:
        """Stop reading the device, and give the key back to logind."""
        device, self._device = self._device, None
        lock, self._lock = self._lock, None
        if device is not None:
            asyncio.get_running_loop().remove_reader(device)
            with contextlib.suppress(OSError):
                os.close(device)
        if lock is not None:
            with contextlib.suppress(OSError):
                os.close(lock)


def _keep_monotonic_time(device: int) -> None:
    """Have the kernel stamp the device's events on CLOCK_MONOTONIC, as Android's input
    system has it stamp each device's (frameworks/native at 4f463a6b1de9,
    services/inputflinger/reader/EventHub.cpp): the event loop's clock, since asyncio's
    ``loop.time()`` is ``time.monotonic()`` (Lib/asyncio/base_events.py), which reads
    ``clock_gettime(CLOCK_MONOTONIC)`` on Linux (Python/pytime.c; both CPython 3.13.0).
    Events the device held are dropped, with ``SYN_DROPPED`` (drivers/input/evdev.c,
    Linux v7.0). All read 2026-12-24."""
    try:
        fcntl.ioctl(device, EVIOCSCLOCKID, struct.pack("@i", time.CLOCK_MONOTONIC))
    except OSError as error:
        raise ConnectionError(
            f"the power button's device cannot keep the robot's clock: {error.strerror}"
        ) from error


def _told(event: ButtonEvent | None) -> ButtonEvent:
    if event is None:  # put there once the device could no longer be read
        raise ConnectionError("the power button can no longer be read")
    return event
