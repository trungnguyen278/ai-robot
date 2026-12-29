# SPDX-License-Identifier: MIT
"""logind's manager, as the tests of the power button, the shutdown and the updater need
it (org.freedesktop.login1(5), read 2026-12-24), on a private D-Bus: ``Inhibit`` answers
the write end of a pipe whose read end it keeps, as logind does with a FIFO, so that the
lock lasts until every copy of that end is closed; ``CanPowerOff``, ``PowerOff``,
``CanReboot``, ``Reboot`` and ``ListInhibitors``."""

from __future__ import annotations

import os
from typing import Any

from dbus_fast import Message, MessageType
from dbus_fast.aio import MessageBus

LOGIN1 = "org.freedesktop.login1"
MANAGER = f"{LOGIN1}.Manager"
DENIED = "org.freedesktop.DBus.Error.AccessDenied"  # polkit's no, as logind answers it
# A lock's refusal (src/libsystemd/sd-bus/bus-common-errors.h, systemd v259).
BLOCKED = "org.freedesktop.login1.BlockedByInhibitorLock"


class Lock:
    """The read end of a lock's pipe, kept by the fake."""

    def __init__(self, end: int) -> None:
        self.end = end
        os.set_blocking(end, False)

    def held(self) -> bool:
        """Whether a copy of the write end is still open somewhere."""
        try:
            return os.read(self.end, 1) != b""
        except BlockingIOError:  # open, with nothing written
            return True

    def close(self) -> None:
        os.close(self.end)


class FakeLogind:
    """Owns ``org.freedesktop.login1`` on the bus at ``address``. ``refuse`` names the
    methods it answers with the error ``refusal``, ``DENIED`` unless set, and ``silent``
    those it never answers. ``decoy`` adds, before the lock, a descriptor that no one asked
    for. ``inhibitors`` are what ``ListInhibitors`` lists: what, who, why, mode, user and
    process. ``calls`` lists the methods called, with their arguments; ``locks``, the locks
    it gave."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.can_power_off = "yes"
        self.can_reboot = "yes"
        self.refuse: set[str] = set()
        self.refusal = DENIED
        self.inhibitors: list[tuple[str, str, str, str, int, int]] = []
        self.silent: set[str] = set()
        self.decoy = False
        self.calls: list[tuple[str, list[Any]]] = []
        self.locks: list[Lock] = []
        self.decoys: list[Lock] = []
        self.bus: MessageBus | None = None

    async def start(self) -> None:
        self.bus = await MessageBus(bus_address=self.address, negotiate_unix_fd=True).connect()
        await self.bus.request_name(LOGIN1)
        self.bus.add_message_handler(self._handle)

    async def stop(self) -> None:
        if self.bus is not None:
            self.bus.disconnect()
        for lock in self.locks + self.decoys:
            lock.close()

    def _handle(self, message: Message) -> bool | None:
        if message.message_type is not MessageType.METHOD_CALL or message.interface != MANAGER:
            return None
        self.calls.append((message.member, list(message.body)))
        if message.member in self.silent:
            return True
        if message.member in self.refuse:
            self._send(Message.new_error(message, self.refusal, "Refused"))
            return True
        if message.member == "Inhibit":
            self._inhibit(message)
        elif message.member == "CanPowerOff":
            self._send(Message.new_method_return(message, "s", [self.can_power_off]))
        elif message.member == "CanReboot":
            self._send(Message.new_method_return(message, "s", [self.can_reboot]))
        elif message.member in ("PowerOff", "Reboot"):
            self._send(Message.new_method_return(message))
        elif message.member == "ListInhibitors":
            listed = [list(inhibitor) for inhibitor in self.inhibitors]
            self._send(Message.new_method_return(message, "a(ssssuu)", [listed]))
        else:
            return None
        return True

    def _inhibit(self, message: Message) -> None:
        ends: list[int] = []
        if self.decoy:
            read, write = os.pipe()
            self.decoys.append(Lock(read))
            ends.append(write)
        read, write = os.pipe()
        self.locks.append(Lock(read))
        ends.append(write)
        assert self.bus is not None
        # dbus-fast sends the descriptors as it writes the reply, and keeps no copy.
        sent = self.bus.send(
            Message.new_method_return(message, "h", [len(ends) - 1], unix_fds=ends)
        )
        sent.add_done_callback(lambda _: _close(ends))

    def _send(self, message: Message) -> None:
        assert self.bus is not None
        self.bus.send(message)


def _close(ends: list[int]) -> None:
    for end in ends:
        os.close(end)
