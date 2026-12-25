# SPDX-License-Identifier: MIT
"""The robot's Wi-Fi through NetworkManager, on a private D-Bus with a fake NetworkManager
(local_dbus.py): scans, joins that succeed and fail, and the status."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import waiting
from local_dbus import impersonate, private_bus
from waiting import within

from ai_robot.ports.network import JoinError, JoinFailure, NetworkState, Security

PSK, SAE, OWE, EAP = 0x100, 0x400, 0x800, 0x200
TIMEOUT = 5.0
SCAN_POLL = 0.05  # not the shipped 0.5: tests wait less
UNDO = 0.4  # not the shipped 10


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[str]:
    with private_bus(tmp_path) as address:
        yield address


def points() -> list[Any]:
    from fake_networkmanager import AccessPoint

    return [
        AccessPoint(b"Home", 80, flags=1, rsn=PSK, password="correct horse"),
        AccessPoint(b"Home", 50, flags=1, rsn=PSK, password="correct horse"),  # another one
        AccessPoint(b"Modern", 60, flags=1, rsn=SAE, password="sae password"),
        AccessPoint(b"Mixed", 55, flags=1, rsn=PSK | SAE, password="mixed password"),
        AccessPoint(b"Caf\xc3\xa9", 40),
        AccessPoint(b"Enhanced", 35, rsn=OWE),
        AccessPoint(b"Office", 30, flags=1, rsn=EAP),
        AccessPoint(b"Old", 20, flags=1),  # WEP
        AccessPoint(b"Secret", 70, flags=1, rsn=PSK, password="hidden one", hidden=True),
        AccessPoint(b"\xff\x00Odd", 10),
        AccessPoint(b"NoDhcp", 15, password=None, dhcp=False),
        AccessPoint(b"\x00", 5),  # no character a person reads
    ]


@contextlib.asynccontextmanager
async def started(bus: str, scan_timeout: float = 1.0) -> AsyncIterator[tuple[Any, Any]]:
    from fake_networkmanager import FakeNetworkManager

    from ai_robot.adapters.networkmanager.network import NetworkManagerNetwork

    manager = FakeNetworkManager(bus, points())
    await manager.start()
    network = NetworkManagerNetwork(
        interface="wlan0",
        bus=bus,
        scan_timeout=scan_timeout,
        scan_poll=SCAN_POLL,
        undo_timeout=UNDO,
    )
    await network.open()
    try:
        yield manager, network
    finally:
        await network.close()
        await manager.stop()


def test_a_scan_lists_each_network_once_with_its_security(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.save(b"Modern", "sae password")
            found = await network.scan()
            assert "RequestScan" in manager.calls
            assert [(n.ssid, n.security, n.signal, n.saved) for n in found] == [
                (b"Home", Security.WPA2, 80, False),
                (b"Modern", Security.WPA3, 60, True),
                (b"Mixed", Security.WPA2, 55, False),
                ("Café".encode(), Security.OPEN, 40, False),
                (b"Enhanced", Security.OPEN, 35, False),
                (b"Office", Security.OTHER, 30, False),
                (b"Old", Security.OTHER, 20, False),
                (b"NoDhcp", Security.OPEN, 15, False),
                (b"\xff\x00Odd", Security.OPEN, 10, False),
                (b"\x00", Security.OPEN, 5, False),
            ]

    asyncio.run(main())


def test_a_scan_that_does_not_end_shows_what_was_seen_after_its_timeout(bus: str) -> None:
    async def main() -> None:
        async with started(bus, scan_timeout=1.0) as (manager, network):
            manager.scan_stuck = True
            found = await network.scan()
            assert [n.ssid for n in found][:2] == [b"Home", b"Modern"]
            # It looked every scan_poll: about 20 times in the second, 3 at the shipped 0.5
            assert manager.scan_looks >= 5

    asyncio.run(main())


def test_joining_with_the_right_password(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            assert (await network.status()).state is NetworkState.DISCONNECTED
            status = await network.join(
                b"Home", "correct horse", hidden=False, security=None, timeout=5.0
            )
            assert (status.state, status.ssid, status.address, status.internet) == (
                NetworkState.CONNECTED,
                b"Home",
                "192.168.1.23",
                True,
            )
            (profile,) = manager.profiles.values()
            assert profile["802-11-wireless"]["ssid"] == b"Home"
            assert profile["802-11-wireless-security"] == {"psk": "correct horse"}
            assert profile["connection"]["autoconnect"] is True
            assert profile["user"] == {"data": {"ai-robot.setup": "joined"}}  # forgotten on reset

    asyncio.run(main())


@pytest.mark.parametrize(
    ("ssid", "password", "failure"),
    [
        (b"Home", "wrong horse", JoinFailure.WRONG_PASSWORD),
        (b"Nowhere", "anything", JoinFailure.NOT_FOUND),
        (b"NoDhcp", None, JoinFailure.NO_ADDRESS),
    ],
)
def test_a_failed_join_leaves_no_profile(
    bus: str, ssid: bytes, password: str | None, failure: JoinFailure
) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            with pytest.raises(JoinError) as error:
                await network.join(ssid, password, hidden=False, security=None, timeout=5.0)
            assert error.value.failure is failure
            assert manager.profiles == {}

    asyncio.run(main())


@pytest.mark.parametrize(
    ("ssid", "name"),
    [(b"\xff\x00Odd", "\N{REPLACEMENT CHARACTER}Odd"), (b"\x00", "00")],
)
def test_joining_a_network_whose_name_is_not_text(bus: str, ssid: bytes, name: str) -> None:
    """A D-Bus string cannot hold a NUL byte, and NetworkManager would cut the name at one,
    or refuse it as empty: the profile is named as a person reads the network's name."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            status = await network.join(ssid, None, hidden=False, security=None, timeout=5.0)
            assert (status.state, status.ssid) == (NetworkState.CONNECTED, ssid)
            (profile,) = manager.profiles.values()
            assert profile["802-11-wireless"]["ssid"] == ssid
            assert profile["connection"]["id"] == name

    asyncio.run(main())


def test_joining_a_hidden_network(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            status = await network.join(
                b"Secret", "hidden one", hidden=True, security=Security.WPA2, timeout=5.0
            )
            assert status.state is NetworkState.CONNECTED
            (profile,) = manager.profiles.values()
            assert profile["802-11-wireless"]["hidden"] is True
            assert profile["802-11-wireless-security"]["key-mgmt"] == "wpa-psk"

    asyncio.run(main())


def test_joining_a_saved_network_needs_no_password(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            saved = manager.save(b"Home", "correct horse")
            status = await network.join(b"Home", None, hidden=False, security=None, timeout=5.0)
            assert status.state is NetworkState.CONNECTED
            assert "ActivateConnection" in manager.calls
            assert list(manager.profiles) == [saved]

    asyncio.run(main())


def test_a_new_password_replaces_the_saved_one_once_it_works(bus: str) -> None:
    async def main() -> None:
        async with started(bus) as (manager, network):
            old = manager.save(b"Home", "an old password")
            with pytest.raises(JoinError):
                await network.join(b"Home", "wrong horse", hidden=False, security=None, timeout=5.0)
            assert list(manager.profiles) == [old]  # a wrong one loses nothing
            await network.join(b"Home", "correct horse", hidden=False, security=None, timeout=5.0)
            assert old not in manager.profiles and len(manager.profiles) == 1

    asyncio.run(main())


def test_a_join_that_takes_too_long_is_abandoned(bus: str) -> None:
    """Given more than undoing takes, as set-up's join_timeout is: the attempt stops, and
    what it did is undone within the join's time."""
    limit = UNDO + 0.3

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.stall = True
            began = asyncio.get_running_loop().time()
            with pytest.raises(JoinError) as error:
                await network.join(
                    b"Home", "correct horse", hidden=False, security=None, timeout=limit
                )
            assert asyncio.get_running_loop().time() - began < limit  # undone in its time
            assert error.value.failure is JoinFailure.OTHER
            assert "DeactivateConnection" in manager.calls and manager.profiles == {}

    asyncio.run(main())


def test_undoing_a_join_stops_at_its_time(bus: str) -> None:
    """Set-up 2.4: the join answers within its time, however long NetworkManager takes to
    undo it; what is left stays, marked as the robot's."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.stall = True
            manager.silent = {"DeactivateConnection"}
            began = asyncio.get_running_loop().time()
            with pytest.raises(JoinError) as error:
                await within(
                    network.join(
                        b"Home", "correct horse", hidden=False, security=None, timeout=1.0
                    ),
                    TIMEOUT,
                )
            assert asyncio.get_running_loop().time() - began >= 1.0 - UNDO / 2
            assert error.value.failure is JoinFailure.OTHER
            assert "Delete" not in manager.calls and len(manager.profiles) == 1

    asyncio.run(main())


@pytest.mark.parametrize("hung", ["GetAllAccessPoints", "AddAndActivateConnection2"])
def test_a_step_that_hangs_ends_the_join_with_time_to_undo(bus: str, hung: str) -> None:
    """Before the activation, and the call that starts it, whose profile the robot never
    hears of: there is nothing to undo."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.silent = {hung}
            began = asyncio.get_running_loop().time()
            with pytest.raises(JoinError) as error:
                await within(
                    network.join(
                        b"Home", "correct horse", hidden=False, security=None, timeout=1.0
                    ),
                    TIMEOUT,
                )
            took = asyncio.get_running_loop().time() - began
            assert (1.0 - UNDO) * 0.9 <= took < 1.0 - UNDO / 2  # it gave up undo_timeout early
            assert error.value.failure is JoinFailure.OTHER
            assert "DeactivateConnection" not in manager.calls

    asyncio.run(main())


def test_a_join_that_worked_answers_within_its_time(bus: str) -> None:
    """Forgetting the old password, and reading the network the robot is on, count too."""
    from fake_networkmanager import ACTIVATED

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.save(b"Home", "an old password")
            manager.silent = {"Delete"}
            with pytest.raises(JoinError) as error:
                await within(
                    network.join(
                        b"Home", "correct horse", hidden=False, security=None, timeout=1.0
                    ),
                    TIMEOUT,
                )
            assert error.value.failure is JoinFailure.OTHER
            assert manager.state == ACTIVATED

    asyncio.run(main())


def test_a_join_given_less_than_undoing_takes_is_not_tried(
    bus: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Set-up's join_timeout no longer than undo_timeout: the log says which to change."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            with pytest.raises(JoinError) as error:
                await network.join(
                    b"Home", "correct horse", hidden=False, security=None, timeout=UNDO / 2
                )
            assert error.value.failure is JoinFailure.OTHER
            assert "AddAndActivateConnection2" not in manager.calls

    asyncio.run(main())
    assert "join_timeout must be longer" in caplog.text


def test_only_networkmanager_tells_the_state_of_the_device(bus: str) -> None:
    """Another program's signal, sent to the robot alone, does not end a join."""
    from dbus_fast import Message
    from fake_networkmanager import CONFIG, DEVICE_PATH, FAILED, NEED_AUTH, NM, NO_SECRETS

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.stall = True
            joining = asyncio.create_task(
                network.join(b"Home", "correct horse", hidden=False, security=None, timeout=1.0)
            )
            await waiting.until(
                lambda: manager.state == CONFIG, timeout=5.0
            )  # the join waits for news
            for state in (NEED_AUTH, FAILED):
                signal = Message.new_signal(
                    DEVICE_PATH, f"{NM}.Device", "StateChanged", "uuu", [state, 0, NO_SECRETS]
                )
                signal.destination = network._bus.unique_name
                await impersonate(bus, signal)
            with pytest.raises(JoinError) as error:
                await joining
            assert error.value.failure is JoinFailure.OTHER  # it took too long

    asyncio.run(main())


def test_networkmanager_is_heard_after_it_restarts(bus: str) -> None:
    """A NetworkManager that starts numbers its objects anew: the device may have another
    path, which the robot asks the new one for."""
    from fake_networkmanager import NM_PATH

    async def main() -> None:
        async with started(bus) as (manager, network):
            await manager.stop()
            await waiting.until(lambda: network._owner.unique is None, timeout=TIMEOUT)
            with pytest.raises(ConnectionError, match="does not run"):
                await network.status()
            manager.device = f"{NM_PATH}/Devices/4"
            manager.destinations.clear()
            await manager.start()  # on a new connection, with a new unique name
            assert manager.bus is not None
            unique = manager.bus.unique_name
            await waiting.until(lambda: network._owner.unique == unique, timeout=TIMEOUT)
            status = await network.join(
                b"Home", "correct horse", hidden=False, security=None, timeout=5.0
            )
            assert status.state is NetworkState.CONNECTED
            assert set(manager.destinations) == {unique}  # never the name another may take

    asyncio.run(main())


async def quiet(network: Any) -> None:
    """``changed`` does not return for a while."""
    with pytest.raises(TimeoutError):
        await within(network.changed(), 0.2)


def test_the_robot_hears_when_its_network_changes(bus: str) -> None:
    """From the device's state, which NetworkManager alone tells, and from NetworkManager
    itself coming or going; not from the other devices."""
    from dbus_fast import Message
    from fake_networkmanager import ACTIVATED, NM, NM_PATH

    async def main() -> None:
        async with started(bus) as (manager, network):
            await quiet(network)
            await network.join(b"Home", "correct horse", hidden=False, security=None, timeout=5.0)
            await within(network.changed(), TIMEOUT)
            assert (await network.status()).state is NetworkState.CONNECTED
            await quiet(network)
            await manager.lose()
            await within(network.changed(), TIMEOUT)
            assert (await network.status()).state is NetworkState.DISCONNECTED
            other = Message.new_signal(
                f"{NM_PATH}/Devices/9", f"{NM}.Device", "StateChanged", "uuu", [ACTIVATED, 30, 0]
            )
            await manager._send(other)  # another device's
            await quiet(network)
            await manager.stop()
            await within(network.changed(), TIMEOUT)

    asyncio.run(main())


def test_a_networkmanager_that_starts_again_is_heard_under_its_device_s_new_path(
    bus: str,
) -> None:
    from fake_networkmanager import NM_PATH

    async def main() -> None:
        async with started(bus) as (manager, network):
            await manager.stop()
            await within(network.changed(), TIMEOUT)
            manager.device = f"{NM_PATH}/Devices/4"
            await manager.start()
            await within(network.changed(), TIMEOUT)  # the new one owns the name
            await network.join(b"Home", "correct horse", hidden=False, security=None, timeout=5.0)
            await within(network.changed(), TIMEOUT)
            await quiet(network)
            await manager.lose()  # under its new path, which the robot asked for
            await within(network.changed(), TIMEOUT)

    asyncio.run(main())


def test_a_join_ends_at_once_when_networkmanager_stops(bus: str) -> None:
    from fake_networkmanager import CONFIG

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.stall = True
            joining = asyncio.create_task(
                network.join(b"Home", "correct horse", hidden=False, security=None, timeout=60)
            )
            await waiting.until(lambda: manager.state == CONFIG, timeout=TIMEOUT)
            await manager.stop()
            with pytest.raises(ConnectionError, match="NetworkManager stopped"):
                await within(joining, TIMEOUT)

    asyncio.run(main())


def test_a_join_takes_no_change_left_from_an_earlier_one(bus: str) -> None:
    """A join whose NetworkManager stopped as a call failed may leave that end unread, or
    a state: the next join starts afresh."""
    from fake_networkmanager import FAILED, NO_SECRETS

    async def main() -> None:
        async with started(bus) as (_, network):
            network._changes.put_nowait(None)
            network._changes.put_nowait((FAILED, NO_SECRETS))
            status = await network.join(
                b"Home", "correct horse", hidden=False, security=None, timeout=5.0
            )
            assert status.state is NetworkState.CONNECTED

    asyncio.run(main())


def test_a_path_from_one_networkmanager_never_reaches_the_next(bus: str) -> None:
    """NetworkManager stops as the robot joins, and another takes its place, whose profile
    of the same path is another network's: the join fails, and that profile stays."""
    from fake_networkmanager import FakeNetworkManager

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.save(b"Home", "an old password")
            manager.leave_after = "GetSettings"  # once the robot has read the profile
            following = FakeNetworkManager(bus, points())
            office = following.save(b"Office", "office password")  # the same path
            following.save(b"Home", "an old password")
            await following.start()  # waits for the name
            try:
                with pytest.raises(ConnectionError):
                    await network.join(
                        b"Home", "correct horse", hidden=False, security=None, timeout=5.0
                    )
                assert following.profiles[office]["802-11-wireless"]["ssid"] == b"Office"
                assert len(following.profiles) == 2
                assert following.calls == []
            finally:
                await following.stop()

    asyncio.run(main())


@pytest.mark.parametrize(
    ("knob", "member"),
    [
        ("leave_after", "ListConnections"),  # each profile is asked of one no longer there
        ("leave_after", "GetSettings"),
        ("exit_after", "ListConnections"),  # it keeps its name, and fails each call
    ],
)
def test_the_factory_reset_fails_when_networkmanager_stops(
    bus: str, knob: str, member: str
) -> None:
    """A reset that cannot read every profile fails, to be done again, and deletes no
    profile of the NetworkManager that follows: had it taken the profiles it read for all
    of them, the next NetworkManager would join a network set-up joined."""
    from fake_networkmanager import FakeNetworkManager

    from ai_robot.adapters.dbus import connect
    from ai_robot.adapters.networkmanager.profiles import MADE, MARK, forget_made

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        home = manager.save(b"Home", "correct horse", user={MARK: MADE})
        cafe = manager.save(b"Cafe", "cafe password", user={MARK: MADE})
        setattr(manager, knob, member)
        following = FakeNetworkManager(bus, [])
        office = following.save(b"Office", "office password")  # the same path as Home's
        await manager.start()
        await following.start()
        client = await connect(bus)
        try:
            with pytest.raises(ConnectionError):
                await forget_made(client)
            assert list(following.profiles) == [office]
            assert list(manager.profiles) == [home, cafe]
        finally:
            client.disconnect()
            await following.stop()
            await manager.stop()

    asyncio.run(main())


def test_the_factory_reset_passes_over_a_profile_gone_or_private(bus: str) -> None:
    from fake_networkmanager import SETTINGS_PATH, FakeNetworkManager

    from ai_robot.adapters.dbus import connect
    from ai_robot.adapters.networkmanager.profiles import MADE, MARK, forget_made

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        manager.ghosts.add(f"{SETTINGS_PATH}/90")  # deleted as NetworkManager listed it
        private = manager.save(b"Hers", "her password")  # another user's own
        manager.private.add(private)
        manager.save(b"Home", "correct horse", user={MARK: MADE})
        await manager.start()
        client = await connect(bus)
        try:
            assert await forget_made(client) == 1
            assert list(manager.profiles) == [private]
        finally:
            client.disconnect()
            await manager.stop()

    asyncio.run(main())


@pytest.mark.parametrize("knob", ["leave_after", "exit_after"])
@pytest.mark.parametrize("asked", ["scan", "join"])
def test_a_networkmanager_that_stops_as_it_lists_access_points_fails_the_call(
    bus: str, knob: str, asked: str
) -> None:
    """Neither an empty scan nor a network out of reach: NetworkManager failed."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            setattr(manager, knob, "GetAllAccessPoints")
            with pytest.raises(ConnectionError):  # a JoinError is none
                if asked == "scan":
                    await network.scan()
                else:
                    await network.join(
                        b"Home", "correct horse", hidden=False, security=None, timeout=5.0
                    )

    asyncio.run(main())


def test_an_access_point_gone_as_networkmanager_lists_it_is_passed_over(bus: str) -> None:
    from fake_networkmanager import NM_PATH

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.ghosts.add(f"{NM_PATH}/AccessPoint/90")
            assert [n.ssid for n in await network.scan()][:2] == [b"Home", b"Modern"]
            status = await network.join(
                b"Home", "correct horse", hidden=False, security=None, timeout=5.0
            )
            assert status.state is NetworkState.CONNECTED

    asyncio.run(main())


def test_an_unknown_interface_is_an_error(bus: str) -> None:
    from fake_networkmanager import FakeNetworkManager

    from ai_robot.adapters.networkmanager.network import NetworkManagerNetwork

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        await manager.start()
        try:
            network = NetworkManagerNetwork(
                interface="wlan9", bus=bus, scan_timeout=1.0, scan_poll=SCAN_POLL, undo_timeout=UNDO
            )
            with pytest.raises(ConnectionError, match="GetDeviceByIpIface"):
                await network.open()
        finally:
            await manager.stop()

    asyncio.run(main())


def test_settings_are_checked() -> None:
    pytest.importorskip("dbus_fast")
    from ai_robot.adapters.networkmanager.network import NetworkManagerNetwork

    good = {"interface": "wlan0", "bus": "system", "scan_timeout": 1.0, "scan_poll": SCAN_POLL}
    for name, value in (("interface", ""), ("scan_timeout", 0), ("scan_poll", 0)):
        with pytest.raises(ValueError, match=name):
            NetworkManagerNetwork(**{**good, name: value, "undo_timeout": UNDO})
    with pytest.raises(ValueError, match="undo_timeout"):
        NetworkManagerNetwork(**good, undo_timeout=0)
