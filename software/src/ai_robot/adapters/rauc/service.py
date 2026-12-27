# SPDX-License-Identifier: MIT
"""RAUC's service on D-Bus, ``de.pengutronix.rauc``, as RAUC 1.15.1 has it: its interface
(src/de.pengutronix.rauc.Installer.xml and the documentation's Reference, "D-Bus API") and
what it does with each call (src/service.c, src/install.c); read 2026-12-26, and tried on
Ubuntu 26.04's package of it.

What its documentation does not say, and this module holds to:

- **While an install runs, it refuses every method,** whoever asked for that install:
  "already processing a different method". ``Completed`` comes as the install ends, in the
  same step as RAUC takes calls again.
- **Its errors all have one name,** whether it is busy or the bundle is not one that it
  trusts: GLib's name for an error without a name of its own.
- **``Operation`` may lie:** an ``InstallBundle`` that it refuses while it is busy sets it to
  ``idle``, and the install goes on. ``installing`` is true: it says so as an install begins,
  before it answers the call that asked for it.

It needs RAUC 1.15.1 or later (RAUC's CHANGES, read 2026-12-30): ``GetArtifactStatus`` came in
1.13, ``require-manifest-hash`` in 1.14, and 1.15.1 reads the dm-verity status of Linux 6.19
and later. RAUC does not say its version on D-Bus, so a call tells what an older one lacks: GDBus
answers a method that it does not have with ``UnknownMethod`` (gio/gdbusconnection.c, GLib
2.86.0), and RAUC refuses an option that it does not know with "Unsupported key" (src/service.c,
1.13). Nothing tells a 1.14 or a 1.15.0 on such a kernel, whose install of a verity bundle fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from dbus_fast import Message, Variant, unpack_variants
from dbus_fast.aio import MessageBus

from ai_robot.adapters.dbus import CallError, Owner, call, owner_of, reach, watch

log = logging.getLogger(__name__)

RAUC = "de.pengutronix.rauc"
RAUC_PATH = "/"
INSTALLER = "de.pengutronix.rauc.Installer"
PROPERTIES = "org.freedesktop.DBus.Properties"
PEER = "org.freedesktop.DBus.Peer"
BUS_ERRORS = "org.freedesktop.DBus.Error."  # the names of the bus's and GDBus's own errors
UNKNOWN_METHOD = BUS_ERRORS + "UnknownMethod"  # GDBus's, for a method that the service lacks
UNSUPPORTED = "Unsupported key: "  # RAUC's refusal of an option that it does not know
NEEDS = "1.15.1"  # the oldest RAUC that this module works with
BEGUN = "installing"  # Operation's value as an install begins
DONE = 0  # Completed's result for an install that went well
WHOLE = 100  # percent

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Manifest:
    """What a bundle's manifest says of it, once RAUC has checked its signature; ``hash``
    is the manifest's own, by which an install takes that bundle and no other."""

    compatible: str
    version: str | None  # None if the manifest gives none, which RAUC allows
    hash: str


class Rauc:
    """A conversation with RAUC's service (``rauc``): with the one process that had its name
    as it began, so that no answer, signal or end is another's. Each call raises
    ``ConnectionError`` if it fails."""

    def __init__(self, bus: MessageBus, lost: asyncio.Future[None], timeout: float) -> None:
        self._bus = bus
        self._lost = lost  # done once the connection to the bus is
        self._timeout = timeout
        self._owner = Owner(RAUC)
        self._process = ""  # its unique name on the bus, once the conversation has begun
        self._news = asyncio.Event()  # something that ``ends`` waits for may have come
        lost.add_done_callback(lambda _: self._news.set())
        # Of the last install that began, as it is heard: how far it is, in percent, its
        # result once it has ended, and its error, in RAUC's words.
        self._percent: int | None = None
        self._result: int | None = None
        self._error = ""

    async def begin(self) -> None:
        """Have the bus start the service, if it does not run, and listen to it."""
        self._bus.add_message_handler(self._hear)
        await self._answered(self._start())

    async def _start(self) -> None:
        await self._owner.follow(self._bus)
        # The bus starts a service that is called by its name, and delivers the call once the
        # service has that name (the D-Bus specification 0.43, Message Bus Starting Services),
        # which it says first (bus/services.c, dbus 1.16.2).
        await call(self._bus, RAUC, RAUC_PATH, PEER, "Ping")
        self._process = await owner_of(self._bus, RAUC)
        for interface, member in ((INSTALLER, "Completed"), (PROPERTIES, "PropertiesChanged")):
            await watch(
                self._bus,
                f"type='signal',sender='{RAUC}',path='{RAUC_PATH}',"
                f"interface='{interface}',member='{member}'",
            )

    async def busy(self) -> bool:
        """Whether an install runs, whoever asked for it. ``GetArtifactStatus`` tells: RAUC
        refuses it for nothing else, where ``GetSlotStatus`` may fail on a mount too."""
        try:
            await self._call("GetArtifactStatus")
        except CallError as error:
            if not refused(error):
                raise
            return True
        return False

    async def inspect(self, bundle: Path) -> Manifest:
        """What the manifest of ``bundle`` says, once RAUC has checked the bundle."""
        (answer,) = await self._call("InspectBundle", "sa{sv}", [str(bundle), {}])
        said = unpack_variants(answer)
        update = said.get("update", {})
        compatible, hash_ = update.get("compatible"), said.get("manifest-hash")
        if not isinstance(compatible, str) or not isinstance(hash_, str):
            raise ConnectionError("RAUC does not say what the bundle is")
        # A string, if the manifest gives a version: RAUC's interface types it so.
        return Manifest(compatible, update.get("version"), hash_)

    async def compatible(self) -> str:
        """What the system is, for the bundles that it takes."""
        (value,) = await self._call("Get", "ss", [INSTALLER, "Compatible"], PROPERTIES)
        return str(value.value)

    async def slots(self) -> list[dict[str, Any]]:
        """What RAUC says of each slot of the system, by name (``GetSlotStatus``)."""
        (slots,) = await self._call("GetSlotStatus")
        return [unpack_variants(status) for _, status in slots]

    async def install(self, bundle: Path, manifest: Manifest) -> None:
        """Begin to install ``bundle``, if its manifest is still ``manifest``."""
        only = {"require-manifest-hash": Variant("s", manifest.hash)}
        await self._call("InstallBundle", "sa{sv}", [str(bundle), only])

    async def ends(self, progress: Callable[[int], None]) -> bool | None:
        """Wait for the end of the install that runs, however long it takes, telling
        ``progress`` how far it is, in whole percent: whether it went well, or ``None`` if
        the service or the bus left before it ended."""
        told = None
        while self._result is None and not self._left():
            if self._percent is not None and self._percent != told:
                told = self._percent
                progress(told)
            self._news.clear()
            await self._news.wait()
        if self._result is None:
            return None
        if self._result != DONE:
            log.error("RAUC's install failed: %r", self._error)
            return False
        progress(WHOLE)
        return True

    async def try_other(self) -> None:
        """Have the next start try the slot that does not run, once."""
        await self._call("Mark", "ss", ["active", "other"])

    def _left(self) -> bool:
        return self._lost.done() or self._owner.unique != self._process

    def _hear(self, message: Message) -> None:
        """Take what RAUC says of an install as it says it."""
        if self._owner.changed(message):
            self._news.set()
        if message.sender != self._process:
            return
        what = message.interface, message.member, message.signature
        if what == (INSTALLER, "Completed", "i"):
            self._result = message.body[0]
            self._news.set()
        elif what == (PROPERTIES, "PropertiesChanged", "sa{sv}as") and message.body[0] == INSTALLER:
            changed = message.body[1]
            if (operation := changed.get("Operation")) is not None and operation.value == BEGUN:
                self._percent = self._result = None  # what was heard is another install's
            if (error := changed.get("LastError")) is not None:
                self._error = str(error.value)
            if (step := changed.get("Progress")) is not None:
                percent, _, _ = step.value
                # Its 100 says that the install ended, not how: a failure's has one too.
                if percent != WHOLE:
                    self._percent = percent
                    self._news.set()

    async def _call(
        self,
        member: str,
        signature: str = "",
        body: Sequence[Any] = (),
        interface: str = INSTALLER,
    ) -> list[Any]:
        try:
            return await self._answered(
                call(self._bus, self._process, RAUC_PATH, interface, member, signature, body)
            )
        except CallError as error:
            if interface == INSTALLER and too_old(error):
                why = f"RAUC is too old: the robot needs {NEEDS} or later ({error})"
                raise ConnectionError(why) from None
            raise

    async def _answered(self, answer: Awaitable[T]) -> T:
        """What ``answer`` waits for, with each of its failures a ``ConnectionError``: a bus
        that is lost as a call waits is an ``EOFError`` of dbus-fast 5.2.0."""
        try:
            async with asyncio.timeout(self._timeout):
                return await answer
        except TimeoutError as error:
            raise ConnectionError(f"RAUC did not answer within {self._timeout:g} s") from error
        except EOFError as error:
            raise ConnectionError("lost the D-Bus") from error


@contextlib.asynccontextmanager
async def rauc(address: str, timeout: float) -> AsyncIterator[Rauc]:
    """A conversation with RAUC's service on the D-Bus ``address``, over a connection of its
    own. An answer may take ``timeout`` seconds."""
    try:
        async with asyncio.timeout(timeout):
            bus = await reach(address)
    except TimeoutError as error:
        raise ConnectionError("the D-Bus did not answer") from error
    lost = asyncio.ensure_future(bus.wait_for_disconnect())
    try:
        service = Rauc(bus, lost, timeout)
        await service.begin()
        yield service
    finally:
        bus.disconnect()
        with contextlib.suppress(Exception):  # why it was lost, which ``ends`` told
            await lost


def too_old(error: CallError) -> bool:
    """Whether ``error`` says that RAUC lacks a method or an option of the ones that this
    module calls: it is older than it needs."""
    return error.name == UNKNOWN_METHOD or (refused(error) and UNSUPPORTED in str(error))


def refused(error: CallError) -> bool:
    """Whether RAUC itself refused a call, where the bus or GDBus may have failed it."""
    return error.name is not None and not error.name.startswith(BUS_ERRORS)
