# SPDX-License-Identifier: MIT
"""RAUC's service, as the updater's tests need it, on a private D-Bus: what RAUC 1.15.1
answers and says, in its order (src/service.c, read 2026-12-26; its answers and signals, as
Ubuntu 26.04's package of it gave them on 2026-12-26 and 27). Run as a program, it serves on
the bus that started it."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Sequence
from typing import Any

from dbus_fast import Message, MessageType, NameFlag, Variant
from dbus_fast.aio import MessageBus

RAUC = "de.pengutronix.rauc"
INSTALLER = f"{RAUC}.Installer"
PROPERTIES = "org.freedesktop.DBus.Properties"
# Every error of its own: a GError of GLib's I/O errors, code 30 (G_IO_ERROR_FAILED_HANDLED),
# as GDBus names an error without a name of its own.
ERROR = "org.gtk.GDBus.UnmappedGError.Quark._g_2dio_2derror_2dquark.Code30"
BUSY = "already processing a different method"
# GDBus's error for a method that the object does not have (gio/gdbusconnection.c, GLib
# 2.86.0), whose text quotes the method's name.
UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"

COMPATIBLE = "ai-robot-concept-v0"
HASH = "ab" * 32  # of the manifest that it reads


class FakeRauc:
    """Owns ``de.pengutronix.rauc`` on the bus at ``address``: slot A runs, and an install
    writes slot B, ``system.1`` and ``boot.1``.

    - **It is** RAUC of ``version``, which lacks the methods and options of later ones.
    - **A bundle** is what ``bundle`` says of it, by its compatible and version, if each is
      given, and ``refusal`` is why it is refused, if it is. ``manifest_hash`` is its
      manifest's hash, if RAUC gives it.
    - **An install** says each of ``steps``, in percent, then ends well, or with ``error``. A
      ``hold`` keeps it going until ``finish``.
    - ``slots`` are what ``GetSlotStatus`` answers, by name. ``refuse`` names the methods
      refused with an error of the bus's own, and ``silent`` those never answered.
    - ``earlier`` is the result of an install of someone else's, which goes on and ends just
      before the next one begins. ``ends_after`` names a method after whose refusal, while it
      is busy, the install of someone else's ends.
    - Another that starts takes its name, as a new process would once the old one is gone.
    - ``calls`` lists the methods called, with their arguments; ``caller`` is the connection
      that called last."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.version = (1, 15, 1)
        self.bundle: dict[str, str | None] = {"compatible": COMPATIBLE, "version": "99.0.0"}
        self.manifest_hash: str | None = HASH
        self.refusal = ""
        self.steps: Sequence[int] = (0, 20, 60, 99)
        self.error = ""
        self.hold = False
        self.busy = False
        self.slots = {
            "system.0": {"state": "booted", "bootname": "A"},
            "boot.0": {"state": "active", "parent": "system.0"},
            "system.1": {"state": "inactive", "bootname": "B"},
            "boot.1": {"state": "inactive", "parent": "system.1"},
        }
        self.refuse: set[str] = set()
        self.silent: set[str] = set()
        self.earlier: int | None = None
        self.ends_after: str | None = None
        self.calls: list[tuple[str, list[Any]]] = []
        self.caller: str | None = None
        self.bus: MessageBus | None = None

    async def start(self) -> None:
        self.bus = await MessageBus(bus_address=self.address).connect()
        self.bus.add_message_handler(self._handle)
        await self.bus.request_name(RAUC, NameFlag.ALLOW_REPLACEMENT | NameFlag.REPLACE_EXISTING)

    async def leave(self) -> None:
        """Its process ends, whatever it does: started again, it does nothing."""
        assert self.bus is not None
        self.bus.disconnect()
        with contextlib.suppress(EOFError):  # the bus went first
            await self.bus.wait_for_disconnect()
        self.bus = None
        self.busy = False

    async def stop(self) -> None:
        if self.bus is not None:
            await self.leave()

    def named(self, *members: str) -> list[list[Any]]:
        """The arguments of each call of ``members``, in order."""
        return [arguments for member, arguments in self.calls if member in members]

    def write(self, status: str, version: str | None = None) -> None:
        """What it keeps of the last write of slot B's parts."""
        for name in ("system.1", "boot.1"):
            self.slots[name] |= {"status": status}
            if version is not None:
                self.slots[name] |= {"bundle.version": version}

    def begin(self) -> None:
        """An install begins, whoever asked for it."""
        self.busy = True
        self._say(Operation=Variant("s", "installing"))

    def go_on(self) -> None:
        """It says how far it is; the slots are being written."""
        self._say(LastError=Variant("s", ""))
        self.write("pending")
        for percent in self.steps:
            self.say_progress(percent)

    def finish(self) -> None:
        """The install ends."""
        done = not self.error
        if done:
            self.write("ok", self.bundle["version"])
        else:
            self.write("failed", self.bundle["version"])
            self._say(LastError=Variant("s", self.error))
        self.say_progress(100, "Installing done." if done else "Installing failed.")
        self._signal(INSTALLER, "Completed", "i", [0 if done else 1])
        self._say(Operation=Variant("s", "idle"))
        self.busy = False

    def say_progress(
        self, percent: int, step: str = "Installing", interface: str = INSTALLER
    ) -> None:
        self._say(interface, Progress=Variant("(isi)", [percent, step, 1]))

    def _say(self, interface: str = INSTALLER, **changed: Variant) -> None:
        self._signal(PROPERTIES, "PropertiesChanged", "sa{sv}as", [interface, changed, []])

    def _signal(self, interface: str, member: str, signature: str, body: list[Any]) -> None:
        self._send(
            Message(
                message_type=MessageType.SIGNAL,
                path="/",
                interface=interface,
                member=member,
                signature=signature,
                body=body,
            )
        )

    def _handle(self, message: Message) -> bool | None:
        if message.message_type is not MessageType.METHOD_CALL or message.interface not in (
            INSTALLER,
            PROPERTIES,
        ):
            return None
        member = str(message.member)
        self.calls.append((member, list(message.body)))
        self.caller = message.sender
        if member in self.silent:
            return True
        if member in self.refuse:
            refusal = "Refused\nby the bus"
            self._send(Message.new_error(message, "org.freedesktop.DBus.Error.Failed", refusal))
        elif member == "GetArtifactStatus" and self.version < (1, 13):
            self._send(Message.new_error(message, UNKNOWN_METHOD, f"No such method {member}"))
        elif message.interface == PROPERTIES:
            assert message.body == [INSTALLER, "Compatible"]
            self._answer(message, "v", [Variant("s", COMPATIBLE)])
        elif self.busy:
            if member == "InstallBundle":
                self._say(Operation=Variant("s", "idle"))  # and the install goes on
            self._refuse(message, BUSY)
            if member == self.ends_after:
                self.ends_after = None
                self._say(Operation=Variant("s", "idle"))
                self.busy = False
        elif member == "InstallBundle":
            self._install(message)
        elif member == "InspectBundle":
            self.say_progress(100, "Checking bundle done.")
            if self.refusal:
                self._refuse(message, self.refusal)
            else:
                update = {
                    name: Variant("s", value)
                    for name, value in self.bundle.items()
                    if value is not None
                }
                said = {"update": Variant("a{sv}", update)}
                if self.manifest_hash is not None:
                    said["manifest-hash"] = Variant("s", self.manifest_hash)
                self._answer(message, "a{sv}", [said])
        elif member == "GetSlotStatus":
            slots = [
                [name, {key: Variant("s", value) for key, value in status.items()}]
                for name, status in self.slots.items()
            ]
            self._answer(message, "a(sa{sv})", [slots])
        elif member == "GetArtifactStatus":
            self._answer(message, "aa{sv}", [[]])
        elif member == "Mark":
            self._answer(message, "ss", ["system.1", "marked slot(s) system.1 as active"])
        else:
            return None
        return True

    def _install(self, message: Message) -> None:
        if self.version < (1, 14) and "require-manifest-hash" in message.body[1]:
            self._refuse(message, "Unsupported key: require-manifest-hash")
            return
        if self.earlier is not None:
            self.say_progress(60)
            self._signal(INSTALLER, "Completed", "i", [self.earlier])
            self.earlier = None
        self.begin()
        self._answer(message)
        self.go_on()
        if not self.hold:
            self.finish()

    def _answer(self, message: Message, signature: str = "", body: Sequence[Any] = ()) -> None:
        self._send(Message.new_method_return(message, signature, list(body)))

    def _refuse(self, message: Message, why: str) -> None:
        self._send(Message.new_error(message, ERROR, why))

    def _send(self, message: Message) -> None:
        assert self.bus is not None
        self.bus.send(message)


async def serve() -> None:
    """Serve on the bus that started this program (the D-Bus specification, Message Bus
    Starting Services), as a RAUC that wrote version 99.0.0, until it goes."""
    rauc = FakeRauc(os.environ["DBUS_STARTER_ADDRESS"])
    rauc.write("ok", "99.0.0")
    await rauc.start()
    assert rauc.bus is not None
    await rauc.bus.wait_for_disconnect()


if __name__ == "__main__":
    asyncio.run(serve())
