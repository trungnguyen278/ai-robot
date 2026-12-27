# SPDX-License-Identifier: MIT
"""What the adapters of system services share of D-Bus (``adapters/dbus.py``): following a
service's owner, from the bus's own messages, whose sender the bus sets (the D-Bus
specification), and calls, on private buses (local_dbus.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from local_dbus import lose, private_bus
from waiting import within

pytest.importorskip("dbus_fast")

from dbus_fast import Message, MessageType

from ai_robot.adapters.dbus import BUS_NAME, BUS_PATH, Owner, call, connect

NAME = "org.bluez"
TIMEOUT = 10.0  # seconds that a call here may take, far above what it needs


def owner_changed(name: str, old: str, new: str, sender: str = BUS_NAME) -> Message:
    return Message(
        message_type=MessageType.SIGNAL,
        sender=sender,
        path=BUS_PATH,
        interface=BUS_NAME,
        member="NameOwnerChanged",
        signature="sss",
        body=[name, old, new],
    )


def test_the_owner_follows_what_the_bus_says() -> None:
    owner = Owner(NAME)
    assert not owner.sent(Message(path="/", member="x"))  # no owner: nothing is its
    assert owner.changed(owner_changed(NAME, "", ":1.7"))
    assert owner.unique == ":1.7"
    assert owner.sent(Message(sender=":1.7", path="/", member="x"))
    assert not owner.sent(Message(sender=":1.8", path="/", member="x"))
    assert owner.changed(owner_changed(NAME, ":1.7", ""))
    assert owner.unique is None
    assert not owner.sent(Message(sender=":1.7", path="/", member="x"))


@pytest.mark.parametrize(
    "message",
    [
        owner_changed(NAME, ":1.7", "", sender=":1.9"),  # another program says so
        owner_changed("org.example", ":1.7", ""),  # another name
        Message(
            message_type=MessageType.SIGNAL,
            sender=BUS_NAME,
            path=BUS_PATH,
            interface=BUS_NAME,
            member="NameAcquired",
            signature="s",
            body=[NAME],
        ),
    ],
)
def test_only_the_bus_moves_the_owner_of_the_name(message: Message) -> None:
    owner = Owner(NAME)
    owner.unique = ":1.7"
    assert not owner.changed(message)
    assert owner.unique == ":1.7"


class Bus:
    """A bus that answers ``GetNameOwner`` with ``owner``, after the name has changed
    owner to ``new``, as a reply can come after a change it does not know of."""

    connected = True

    def __init__(self, owner: Owner, answer: str, new: str | None) -> None:
        self.owner, self.answer, self.new = owner, answer, new

    async def call(self, message: Message) -> Message:
        reply = {"message_type": MessageType.METHOD_RETURN, "reply_serial": 1}
        if message.member == "AddMatch":
            return Message(**reply)
        if self.new is not None:
            self.owner.changed(owner_changed(NAME, self.answer, self.new))
        if not self.answer:
            no_owner = "org.freedesktop.DBus.Error.NameHasNoOwner"
            return Message(**reply | {"message_type": MessageType.ERROR, "error_name": no_owner})
        return Message(**reply, signature="s", body=[self.answer])


@pytest.mark.parametrize(
    ("answer", "new", "unique"),
    [(":1.7", None, ":1.7"), ("", None, None), (":1.7", ":1.8", ":1.8"), (":1.7", "", None)],
)
def test_following_starts_from_the_bus_answer_unless_a_change_came(
    answer: str, new: str | None, unique: str | None
) -> None:
    owner = Owner(NAME)
    bus: Any = Bus(owner, answer, new)
    asyncio.run(owner.follow(bus))
    assert owner.unique == unique


async def ping(bus: Any) -> None:
    await within(call(bus, BUS_NAME, BUS_PATH, "org.freedesktop.DBus.Peer", "Ping"), TIMEOUT)


def test_a_call_on_a_lost_connection_fails_at_once_and_leaves_the_others_alone(
    tmp_path: Path,
) -> None:
    """Another connection may have the lost one's descriptor by then: the system gives the
    lowest number that is free (open(2))."""

    async def main(first: str, second: str) -> None:
        lost = await connect(first)
        ended = asyncio.ensure_future(lost.wait_for_disconnect())
        await lose(first)
        with pytest.raises(EOFError):
            await within(ended, TIMEOUT)
        others = [await connect(second)]
        while others[-1]._fd != lost._fd:
            others.append(await connect(second))
            assert len(others) < 20, "no connection took the lost one's descriptor"
        with pytest.raises(ConnectionError, match="lost the D-Bus"):
            await ping(lost)
        for other in others:
            await ping(other)
            other.disconnect()

    folders = tmp_path / "1", tmp_path / "2"  # short: a socket's path holds 99 bytes (libdbus)
    for folder in folders:
        folder.mkdir()
    with private_bus(folders[0]) as first, private_bus(folders[1]) as second:
        asyncio.run(main(first, second))
