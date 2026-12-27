# SPDX-License-Identifier: MIT
"""The power button, read from its input device in logind's place, and the shutdown
through logind (docs/decisions/0033-set-up-from-the-power-button.md). Each test has an
input device of its own, a FIFO named as sysfs names it, and logind on a private D-Bus
(Linux)."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import socket
import struct
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from local_dbus import lose, private_bus
from waiting import until, within

from ai_robot.ports.buttons import Button, ButtonEvent

TIMEOUT = 5.0
VOCABULARY = Path(__file__).resolve().parents[2] / "protocol" / "screen" / "vocabulary.json"
EVENT = struct.Struct("@llHHi")  # struct input_event, as include/uapi/linux/input.h has it
# include/uapi/linux/input-event-codes.h
EV_SYN, EV_KEY, EV_MSC = 0x00, 0x01, 0x04
SYN_REPORT, SYN_DROPPED = 0, 3
KEY_VOLUMEUP, KEY_POWER = 115, 116
EVIOCSCLOCKID = 0x400445A0  # _IOW('E', 0xa0, int), include/uapi/linux/input.h
SECONDS, MICROSECONDS = 5123, 456789  # the events' time, on CLOCK_MONOTONIC
STAMP = SECONDS + MICROSECONDS / 1_000_000
PRESSED = ButtonEvent(Button.POWER, pressed=True, time=STAMP)
RELEASED = ButtonEvent(Button.POWER, pressed=False, time=STAMP)


def event(kind: int, code: int, value: int) -> bytes:
    return EVENT.pack(SECONDS, MICROSECONDS, kind, code, value)


def key(value: int, code: int = KEY_POWER) -> bytes:
    """A key's event, and the report that ends it, as gpio-keys sends them."""
    return event(EV_KEY, code, value) + event(EV_SYN, SYN_REPORT, 0)


def open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


class Clocks:
    """The clocks the robot asks its input devices to stamp their events with, by the
    devices' inodes: the kernel's ``EVIOCSCLOCKID``, which a FIFO does not take. While
    ``refusing``, the devices refuse it, as one that is no input device."""

    def __init__(self) -> None:
        self.asked: list[tuple[int, int]] = []
        self.refusing = False


@pytest.fixture(autouse=True)
def clocks(monkeypatch: pytest.MonkeyPatch) -> Clocks:
    fcntl = pytest.importorskip("fcntl")
    ioctl = fcntl.ioctl
    clocks = Clocks()

    def device_ioctl(descriptor: int, request: int, *arguments: Any) -> Any:
        if request != EVIOCSCLOCKID:
            return ioctl(descriptor, request, *arguments)
        if clocks.refusing:
            raise OSError(errno.ENOTTY, os.strerror(errno.ENOTTY))
        (clock,) = struct.unpack("@i", arguments[0])
        clocks.asked.append((os.fstat(descriptor).st_ino, clock))
        return arguments[0]

    monkeypatch.setattr(fcntl, "ioctl", device_ioctl)
    return clocks


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[str]:
    with private_bus(tmp_path) as address:
        yield address


def devices(folder: Path, names: dict[int, str | bytes]) -> dict[int, Path]:
    """Input devices with ``names``, by their numbers, in a sysfs and a /dev of the test's
    own: their nodes, FIFOs."""
    nodes = {}
    (folder / "dev").mkdir(exist_ok=True)
    for number, name in names.items():
        (folder / "sysfs" / f"event{number}" / "device").mkdir(parents=True)
        data = name if isinstance(name, bytes) else name.encode()
        (folder / "sysfs" / f"event{number}" / "device" / "name").write_bytes(data + b"\n")
        nodes[number] = folder / "dev" / f"event{number}"
        os.mkfifo(nodes[number])
    (folder / "sysfs" / "event9").mkdir()  # no device: skipped
    return nodes


def evdev(folder: Path, bus: str, *, timeout: float = TIMEOUT) -> Any:
    from ai_robot.adapters.evdev.buttons import EvdevButtons

    return EvdevButtons(
        power="pwr_button",
        sysfs=str(folder / "sysfs"),
        devices=str(folder / "dev"),
        bus=bus,
        timeout=timeout,
    )


@asynccontextmanager
async def logind_on(bus: str) -> AsyncIterator[Any]:
    from fake_logind import FakeLogind

    logind = FakeLogind(bus)
    await logind.start()
    try:
        yield logind
    finally:
        await logind.stop()


@asynccontextmanager
async def written(node: Path) -> AsyncIterator[int]:
    """The device's side of ``node``: what it writes, the robot reads."""
    end = os.open(node, os.O_RDWR | os.O_NONBLOCK)  # a FIFO's both ends, on Linux (fifo(7))
    try:
        yield end
    finally:
        os.close(end)


def test_the_power_button_is_read_while_logind_lets_it_go(
    bus: str, tmp_path: Path, clocks: Clocks
) -> None:
    from ai_robot.adapters.evdev.buttons import POWER_KEY_LOCK
    from ai_robot.adapters.systemd.logind import REASONS

    # A name need not be text: a program names its own uinput device.
    nodes = devices(tmp_path, {0: "vc4-hdmi-0", 1: b"\xffpwr_button", 3: "pwr_button"})

    async def main() -> None:
        async with logind_on(bus) as logind, written(nodes[3]) as device:
            before = open_descriptors()
            buttons = evdev(tmp_path, bus)
            await buttons.open()
            assert logind.calls == [
                ("Inhibit", [POWER_KEY_LOCK, "ai-robot", REASONS["power_key"], "block"])
            ]
            (lock,) = logind.locks
            assert lock.held()
            # Each event has its own time, on the event loop's clock.
            assert clocks.asked == [(nodes[3].stat().st_ino, time.CLOCK_MONOTONIC)]
            os.write(device, key(1))
            assert buttons.event_nowait() == PRESSED  # taken before the loop has read it
            assert buttons.event_nowait() is None
            os.write(device, key(1) + key(0))
            assert await within(buttons.event(), TIMEOUT) == PRESSED
            assert await within(buttons.event(), TIMEOUT) == RELEASED
            # Its autorepeat, another key and another type say nothing.
            os.write(device, key(2) + key(1, KEY_VOLUMEUP) + event(EV_MSC, 4, 7) + key(1))
            assert await within(buttons.event(), TIMEOUT) == PRESSED
            # Dropped events: those up to the next report are ignored.
            dropped = event(EV_SYN, SYN_DROPPED, 0) + event(EV_KEY, KEY_POWER, 0)
            os.write(device, dropped + event(EV_SYN, SYN_REPORT, 0) + key(0) + key(1))
            assert await within(buttons.event(), TIMEOUT) == RELEASED
            assert await within(buttons.event(), TIMEOUT) == PRESSED
            await buttons.close()
            await until(lambda: not lock.held(), TIMEOUT)  # logind has the key again
            await until(lambda: open_descriptors() == before + 1, TIMEOUT)  # the fake's end

    asyncio.run(main())


@pytest.mark.parametrize("ending", ["closed", "part of an event"])
def test_a_device_that_can_no_longer_be_read_gives_the_key_back(
    bus: str, tmp_path: Path, ending: str
) -> None:
    nodes = devices(tmp_path, {3: "pwr_button"})

    async def main() -> None:
        async with logind_on(bus) as logind:
            before = open_descriptors()
            buttons = evdev(tmp_path, bus)
            async with written(nodes[3]) as device:
                await buttons.open()
                waiting = asyncio.ensure_future(buttons.event())
                if ending == "part of an event":
                    os.write(device, key(1)[:10])
            with pytest.raises(ConnectionError):
                await within(waiting, TIMEOUT)
            (lock,) = logind.locks
            await until(lambda: not lock.held(), TIMEOUT)
            with pytest.raises(ConnectionError):
                await buttons.event()  # and at each call
            with pytest.raises(ConnectionError):
                buttons.event_nowait()
            await buttons.close()
            await until(lambda: open_descriptors() == before + 1, TIMEOUT)

    asyncio.run(main())


def test_without_its_device_the_robot_leaves_the_key_to_logind(bus: str, tmp_path: Path) -> None:
    devices(tmp_path, {0: "vc4-hdmi-0"})

    async def main() -> None:
        async with logind_on(bus) as logind:
            before = open_descriptors()
            with pytest.raises(ConnectionError, match="power setting"):
                await evdev(tmp_path, bus).open()
            assert logind.calls == []
            assert open_descriptors() == before

    asyncio.run(main())


def test_a_device_that_cannot_keep_the_robots_clock_is_left_to_logind(
    bus: str, tmp_path: Path, clocks: Clocks
) -> None:
    nodes = devices(tmp_path, {3: "pwr_button"})
    clocks.refusing = True

    async def main() -> None:
        async with logind_on(bus) as logind, written(nodes[3]):
            before = open_descriptors()
            with pytest.raises(ConnectionError, match="clock"):
                await evdev(tmp_path, bus).open()
            assert logind.calls == []
            assert open_descriptors() == before

    asyncio.run(main())


@pytest.mark.parametrize("answer", ["refuse", "silent"])
def test_a_lock_logind_refuses_or_does_not_answer_leaves_the_device(
    bus: str, tmp_path: Path, answer: str
) -> None:
    nodes = devices(tmp_path, {3: "pwr_button"})

    async def main() -> None:
        async with logind_on(bus) as logind, written(nodes[3]):
            getattr(logind, answer).add("Inhibit")
            before = open_descriptors()
            with pytest.raises(ConnectionError):
                await evdev(tmp_path, bus, timeout=0.2).open()
            assert [member for member, _ in logind.calls] == ["Inhibit"]
            await until(lambda: open_descriptors() == before, TIMEOUT)

    asyncio.run(main())


def test_descriptors_no_one_asked_for_are_closed(bus: str, tmp_path: Path) -> None:
    nodes = devices(tmp_path, {3: "pwr_button"})

    async def main() -> None:
        async with logind_on(bus) as logind, written(nodes[3]):
            logind.decoy = True
            buttons = evdev(tmp_path, bus)
            await buttons.open()
            (decoy,), (lock,) = logind.decoys, logind.locks
            await until(lambda: not decoy.held(), TIMEOUT)
            assert lock.held()
            await buttons.close()
            await until(lambda: not lock.held(), TIMEOUT)

    asyncio.run(main())


@contextmanager
def unreachable(folder: Path, how: str) -> Iterator[str]:
    """The address of a bus that cannot be reached: no socket at its path, or one that
    takes the connection and never answers."""
    path = folder / "bus"
    if how == "missing":
        yield f"unix:path={path}"
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen()  # the kernel takes the connection; no one answers it
        yield f"unix:path={path}"


@pytest.mark.parametrize("how", ["missing", "silent"])
def test_a_bus_that_cannot_be_reached_fails_each_call(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    nodes = devices(tmp_path, {3: "pwr_button"})

    async def main() -> None:
        with unreachable(tmp_path, how) as address:
            async with written(nodes[3]):
                before = open_descriptors()
                with pytest.raises(ConnectionError):
                    await evdev(tmp_path, address, timeout=0.2).open()
                await until(lambda: open_descriptors() == before, TIMEOUT)  # the device too
            shutdown = logind_shutdown(address, timeout=0.2)
            await shutdown.open()  # it starts all the same
            with pytest.raises(ConnectionError):
                await shutdown.power_off()

    asyncio.run(main())
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "cannot ask logind" in warnings[0]


def test_a_bus_that_goes_while_logind_is_asked_fails_the_call(bus: str) -> None:
    async def main() -> None:
        async with logind_on(bus) as logind:
            logind.silent.add("PowerOff")
            asked = asyncio.create_task(logind_shutdown(bus, timeout=2 * TIMEOUT).power_off())
            await until(lambda: logind.calls, TIMEOUT)
            await lose(bus)
            with pytest.raises(ConnectionError, match="did not answer PowerOff"):
                await within(asked, TIMEOUT)

    asyncio.run(main())


def test_the_robot_s_own_locks_are_the_reasons_the_screen_names() -> None:
    pytest.importorskip("dbus_fast")
    from ai_robot.adapters.evdev.buttons import POWER_KEY_REASON
    from ai_robot.adapters.systemd.logind import REASONS

    vocabulary = json.loads(VOCABULARY.read_text(encoding="utf-8"))
    blocker = vocabulary["notices"]["shutdown_refused"]["data"]["blockers"]["items"]
    assert sorted(REASONS) == sorted(blocker["reason"]["values"])
    assert POWER_KEY_REASON in REASONS


def logind_shutdown(bus: str, *, timeout: float = TIMEOUT) -> Any:
    from ai_robot.adapters.systemd.logind import LogindShutdown

    return LogindShutdown(bus=bus, timeout=timeout)


def test_the_robot_shuts_down_through_logind(bus: str, caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        async with logind_on(bus) as logind:
            shutdown = logind_shutdown(bus)
            await shutdown.open()
            await shutdown.power_off()
            assert logind.calls == [("CanPowerOff", []), ("PowerOff", [False])]
            await shutdown.close()

    asyncio.run(main())
    assert not [r for r in caplog.records if r.levelname == "WARNING"]  # it may shut down


def test_a_shutdown_logind_does_not_answer_fails_without_a_refusal(bus: str) -> None:
    from ai_robot.ports.shutdown import ShutdownRefused

    async def main() -> None:
        async with logind_on(bus) as logind:
            logind.silent.add("PowerOff")
            shutdown = logind_shutdown(bus, timeout=0.2)
            with pytest.raises(ConnectionError) as raised:
                await shutdown.power_off()
            assert not isinstance(raised.value, ShutdownRefused)
            assert [member for member, _ in logind.calls] == ["PowerOff"]  # nothing to list

    asyncio.run(main())


def test_a_refused_shutdown_names_the_locks_that_block_it_by_logind_s_rule(bus: str) -> None:
    from fake_logind import BLOCKED

    from ai_robot.adapters.systemd.logind import REASONS
    from ai_robot.ports.shutdown import Blocker, ShutdownRefused

    me = os.geteuid()
    other = me + 1
    own = REASONS["power_key"]

    async def main() -> None:
        async with logind_on(bus) as logind:
            logind.refuse.add("PowerOff")
            logind.refusal = BLOCKED
            logind.inhibitors = [
                ("shutdown", "Backup", "Copying the photos", "block", other, 10),
                ("sleep:shutdown:idle", "Updater", "", "block", 0, 11),  # one among several
                ("sleep", "Player", "Playing", "block", other, 12),  # not a shutdown's
                ("shutdownish", "Odd", "Not a name", "block", other, 13),  # a whole name only
                ("shutdown", "Mail", "Sending", "delay", other, 14),  # delays, never blocks
                ("shutdown", "Weak", "Mine", "block-weak", me, 15),  # the asker's own weak lock
                ("shutdown", "Theirs", "Weak", "block-weak", other, 16),
                ("shutdown", "ai-robot", own, "block", me, 17),  # the robot's own
                ("shutdown", "ai-robot", own, "block", other, 18),  # another user's
                ("shutdown", "ai-robot", "Not a reason", "block", me, 19),
                ("shutdown", "Other", own, "block", me, 20),  # who is not the robot
                ("handle-power-key", "ai-robot", own, "block", me, 21),  # never a shutdown's
            ]
            shutdown = logind_shutdown(bus)
            with pytest.raises(ShutdownRefused) as raised:
                await shutdown.power_off()
            assert logind.calls == [("PowerOff", [False]), ("ListInhibitors", [])]
            assert raised.value.blockers == (
                Blocker("Backup", "Copying the photos"),
                Blocker("Updater", ""),
                Blocker("Theirs", "Weak"),
                Blocker(reason="power_key"),
                Blocker("ai-robot", own),
                Blocker("ai-robot", "Not a reason"),
                Blocker("Other", own),
            )
            assert BLOCKED in str(raised.value)

    asyncio.run(main())


@pytest.mark.parametrize("listed", [True, False])
def test_a_refusal_that_names_no_lock_has_no_blockers(
    bus: str, caplog: pytest.LogCaptureFixture, listed: bool
) -> None:
    from ai_robot.ports.shutdown import ShutdownRefused

    async def main() -> None:
        async with logind_on(bus) as logind:
            logind.refuse.add("PowerOff")  # polkit's no: no lock blocks it
            if not listed:
                logind.silent.add("ListInhibitors")
            shutdown = logind_shutdown(bus, timeout=0.2)
            with pytest.raises(ShutdownRefused) as raised:
                await shutdown.power_off()
            assert raised.value.blockers == ()

    asyncio.run(main())
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    said = [] if listed else ["cannot ask logind what blocks the shutdown"]
    assert [warning.split(":")[0] for warning in warnings] == said


@pytest.mark.parametrize(
    ("can", "said"),
    [
        ("challenge", "would ask for a password"),
        ("no", "does not allow"),
        ("na", "cannot be shut down"),
        ("maybe", "no known answer"),
        (None, "cannot ask logind"),
    ],
)
def test_a_robot_that_may_not_shut_down_says_so_at_start(
    bus: str, caplog: pytest.LogCaptureFixture, can: str | None, said: str
) -> None:
    async def main() -> None:
        async with logind_on(bus) as logind:
            if can is None:
                logind.silent.add("CanPowerOff")
            else:
                logind.can_power_off = can
            await logind_shutdown(bus, timeout=0.2).open()  # it starts all the same

    asyncio.run(main())
    (warning,) = [r for r in caplog.records if r.levelname == "WARNING"]
    assert said in warning.getMessage()
