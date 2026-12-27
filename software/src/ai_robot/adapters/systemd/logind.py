# SPDX-License-Identifier: MIT
"""logind, systemd's login manager: the lock that takes the power key from it, the
shutdown that it starts (docs/decisions/0033-set-up-from-the-power-button.md), or refuses,
with the locks that block it (docs/decisions/0034-the-words-of-a-refused-shutdown.md), and
the restart into an update (``adapters/rauc``).

logind handles the power key itself, and shuts the system down on a press
(logind.conf(5): ``HandlePowerKey=`` defaults to ``poweroff``), unless a program holds
its ``handle-power-key`` inhibitor lock, in ``block`` mode: such low-level locks are
always honoured. The lock lasts as long as the file descriptor that ``Inhibit`` returns
is open, and any duplicate of it (org.freedesktop.login1(5)); the process that holds it
releases it by ending, whatever way it ends. Both pages read 2026-12-24, at systemd v259.

The user who runs the robot must be allowed, through polkit, the actions
``org.freedesktop.login1.inhibit-handle-power-key``, which logind's own policy grants
only to the user of an active or inactive session, never to a service's, and
``org.freedesktop.login1.power-off``, with ``power-off-multiple-sessions`` for when
someone else is logged in (src/login/org.freedesktop.login1.policy, systemd v259; read
2026-12-24); a robot that updates itself, ``reboot`` and ``reboot-multiple-sessions`` too.
software/README.md gives the rule.

logind refuses a shutdown that a lock on ``shutdown`` blocks: one in ``block`` mode, or in
``block-weak`` mode taken by another user than the one who asks, unless polkit lets the
asker ignore it (``verify_shutdown_creds`` in src/login/logind-dbus.c and
``manager_is_inhibited`` in src/login/logind-inhibit.c, systemd v259; read 2026-12-24).
``ListInhibitors`` lists every lock, with its what, who, why, mode, user and process
(org.freedesktop.login1(5)): those that match logind's rule are what blocks the shutdown,
as KDE Plasma names them (plasma-workspace merge request 7184; read 2026-12-24).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Iterable, Sequence
from typing import Any

from dbus_fast import Message, MessageType
from dbus_fast.aio import MessageBus

from ai_robot.adapters.dbus import CallError, call, reach
from ai_robot.core.checks import positive
from ai_robot.ports.shutdown import Blocker, Shutdown, ShutdownRefused

log = logging.getLogger(__name__)

# logind's D-Bus API (org.freedesktop.login1(5), systemd v259, read 2026-12-24).
LOGIN1 = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
MANAGER = f"{LOGIN1}.Manager"
BLOCK = "block"  # the mode of a lock that stops what it names, rather than delay it
BLOCK_WEAK = "block-weak"  # a block that the user who took it is not held to
SHUTDOWN = "shutdown"  # the lock's name for shutting down, among those of its what
WHAT_SEPARATOR = ":"  # between the names of a lock's what, as ListInhibitors gives it
WHO = "ai-robot"  # who holds a lock, as `systemd-inhibit --list` shows it
# The robot's own locks, by the reason the screen names each by (protocol/screen/
# vocabulary.json, notices.shutdown_refused): the why each gives, in English, as people who
# list the locks read it. The screen does not show it: it writes the reason's own words.
REASONS = {
    "power_key": "Two presses of the power button open set-up, one shuts the robot down",
}
# What CanPowerOff answers, other than "yes": allowed without asking anyone.
CANNOT_POWER_OFF = {
    "no": "the system does not allow the robot's user to shut it down",
    "challenge": "the system would ask for a password to shut down",
    "na": "the system cannot be shut down",
}


async def inhibit(address: str, what: str, reason: str, timeout: float) -> int:
    """Take logind's inhibitor lock ``what``, in block mode, for the robot's ``reason``, one
    of ``REASONS``, whose why people who list the locks read, on the D-Bus ``address``
    (``system``, or another bus's address, as the tests use): the file descriptor that holds
    it, the caller's to close.
    ``ConnectionError`` if the bus cannot be reached, or logind refuses, or neither
    answers within ``timeout`` seconds.
    """
    why = REASONS[reason]
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        async with asyncio.timeout_at(deadline):
            bus = await reach(address, unix_fds=True)
    except TimeoutError as error:
        raise ConnectionError("the D-Bus did not answer the request for logind's lock") from error
    request = Message(
        destination=LOGIN1,
        path=LOGIN1_PATH,
        interface=MANAGER,
        member="Inhibit",
        signature="ssss",
        body=[what, WHO, why, BLOCK],
    )
    # The call is shielded from the timeout: a reply that arrives as the timeout falls
    # would otherwise be dropped with the lock it holds, which nothing would ever close.
    pending = asyncio.ensure_future(bus.call(request))
    try:
        async with asyncio.timeout_at(deadline):
            reply = await asyncio.shield(pending)
    except TimeoutError as error:
        await _end(bus, pending)
        raise ConnectionError("logind did not answer the request for its lock") from error
    except BaseException:
        await _end(bus, pending)
        raise
    bus.disconnect()  # the lock is the descriptor's, not the connection's
    descriptors = list(reply.unix_fds or ())
    try:
        if reply.message_type is MessageType.ERROR:
            raise CallError("logind refused its lock", reply.error_name)
        (index,) = reply.body
        lock = descriptors.pop(index)
    except BaseException:
        _close(descriptors)
        raise
    _close(descriptors)  # none other is asked for
    os.set_inheritable(lock, False)  # a program the robot starts must not keep the lock
    return lock


async def ask(
    address: str, timeout: float, member: str, signature: str = "", body: Sequence[Any] = ()
) -> list[Any]:
    """Call ``member`` of logind's manager, on the D-Bus ``address``; its reply's values.
    ``CallError`` if logind refuses, and ``ConnectionError`` if the bus cannot be reached, or
    logind does not answer within ``timeout`` seconds."""
    try:
        async with asyncio.timeout(timeout):
            bus = await reach(address)
            try:
                return await call(bus, LOGIN1, LOGIN1_PATH, MANAGER, member, signature, body)
            finally:
                bus.disconnect()
    except (TimeoutError, EOFError) as error:  # EOFError: the bus was lost meanwhile
        raise ConnectionError(f"logind did not answer {member}") from error


async def _end(bus: MessageBus, pending: asyncio.Future[Message]) -> None:
    """Disconnect ``bus``, which fails the call under way, and close the descriptors of a
    reply that came all the same."""
    bus.disconnect()
    with contextlib.suppress(Exception):
        reply = await pending
        _close(reply.unix_fds or ())


def _blocker(who: str, why: str, mine: bool) -> Blocker:
    """A lock as what blocks a shutdown: one of the robot's own, if it is its user's and gives
    one of its reasons' why, else another program's, as it gave them."""
    if mine and who == WHO:
        for reason, said in REASONS.items():
            if why == said:
                return Blocker(reason=reason)
    return Blocker(who=who, why=why)


def _close(descriptors: Iterable[int]) -> None:
    for descriptor in descriptors:
        os.close(descriptor)


class LogindShutdown(Shutdown):
    """Asks logind, on the D-Bus ``bus`` (``system``, or another bus's address, as the
    tests use), to shut the system down; a call that has no answer within ``timeout``
    seconds is one that failed."""

    def __init__(self, *, bus: str, timeout: float) -> None:
        if not isinstance(bus, str) or not bus:
            raise ValueError("bus must not be empty")
        self.bus_address = bus
        self.timeout = positive("timeout", timeout)

    async def open(self) -> None:
        """Say, at start, if the system will refuse: the robot runs all the same, and a
        press of its power button then does not shut it down."""
        try:
            (answer,) = await self._call("CanPowerOff")
        except ConnectionError as error:
            log.warning("cannot ask logind whether the robot may shut down: %s", error)
            return
        if answer != "yes":
            log.warning(
                "%s: a press of the power button will not shut the robot down",
                CANNOT_POWER_OFF.get(answer, "logind gives no known answer to a shutdown"),
            )

    async def power_off(self) -> None:
        try:
            await self._call("PowerOff", "b", [False])  # False: polkit asks no one for a password
        except CallError as error:
            if error.name is None:  # no answer: nothing was refused
                raise
            raise ShutdownRefused(
                f"logind refused to shut down: {error.name}", await self._blockers()
            ) from error
        log.info("the system shuts down")

    async def _blockers(self) -> list[Blocker]:
        """The locks that block a shutdown, by logind's rule, in the order it lists them;
        none if it does not list them."""
        try:
            (locks,) = await self._call("ListInhibitors")
        except ConnectionError as error:
            log.warning("cannot ask logind what blocks the shutdown: %s", error)
            return []
        me = os.geteuid()
        blockers = []
        for what, who, why, mode, uid, _pid in locks:
            if SHUTDOWN not in what.split(WHAT_SEPARATOR):
                continue
            if mode != BLOCK and (mode != BLOCK_WEAK or uid == me):
                continue
            blockers.append(_blocker(who, why, uid == me))
        return blockers

    async def _call(self, member: str, signature: str = "", body: Sequence[Any] = ()) -> list[Any]:
        return await ask(self.bus_address, self.timeout, member, signature, body)
