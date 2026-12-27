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

from ai_robot.ports.network import JoinError, JoinFailure, NetworkState, NetworkStatus, Security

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


def robot(bus: str, scan_timeout: float = 1.0) -> Any:
    from ai_robot.adapters.networkmanager.network import NetworkManagerNetwork

    return NetworkManagerNetwork(
        interface="wlan0",
        bus=bus,
        scan_timeout=scan_timeout,
        scan_poll=SCAN_POLL,
        undo_timeout=UNDO,
    )


@contextlib.asynccontextmanager
async def started(bus: str, scan_timeout: float = 1.0) -> AsyncIterator[tuple[Any, Any]]:
    from fake_networkmanager import FakeNetworkManager

    manager = FakeNetworkManager(bus, points())
    await manager.start()
    network = robot(bus, scan_timeout)
    await network.open()
    try:
        yield manager, network
    finally:
        await network.close()
        await manager.stop()


@contextlib.asynccontextmanager
async def resetting(bus: str) -> AsyncIterator[Any]:
    """The factory reset's own connection to the bus."""
    from ai_robot.adapters.dbus import connect

    client = await connect(bus)
    try:
        yield client
    finally:
        client.disconnect()


def joining_home(network: Any, timeout: float = 60.0) -> asyncio.Task[NetworkStatus]:
    """The robot joins the network Home, with a good password."""
    return asyncio.create_task(
        network.join(b"Home", "correct horse", hidden=False, security=None, timeout=timeout)
    )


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
            (path,) = manager.saved
            profile = manager.profiles[path]
            assert profile["802-11-wireless"]["ssid"] == b"Home"
            assert profile["802-11-wireless-security"] == {"psk": "correct horse"}
            assert profile["connection"]["autoconnect"] is True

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
            assert "Save" not in manager.calls  # nor was its password ever on the disk

    asyncio.run(main())


def test_a_network_is_on_the_disk_only_once_the_robot_is_on_it(bus: str) -> None:
    """Until then, NetworkManager has its profile in memory only, and its password."""
    from fake_networkmanager import ACTIVATED

    from ai_robot.adapters.networkmanager.profiles import OWN

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.held["Save"] = saving = asyncio.Event()
            joining = joining_home(network)
            await waiting.until(lambda: "Save" in manager.calls, timeout=TIMEOUT)
            assert manager.state == ACTIVATED
            assert len(manager.profiles) == 1 and manager.saved == []
            saving.set()
            assert (await within(joining, TIMEOUT)).state is NetworkState.CONNECTED
            (path,) = manager.saved
            assert manager.profiles[path]["connection"]["uuid"] == OWN[0]

    asyncio.run(main())


def test_a_network_that_cannot_be_kept_is_not_joined(bus: str) -> None:
    """As when the disk is full: the robot would lose it at its next start."""
    from fake_networkmanager import DISCONNECTED, EXITING

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.refused["Save"] = EXITING
            with pytest.raises(ConnectionError, match="Save"):
                await within(joining_home(network), TIMEOUT)
            assert manager.profiles == {}
            await waiting.until(lambda: manager.state == DISCONNECTED, timeout=TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("step", ["AddAndActivateConnection2", "joining", "Save"])
def test_a_join_cut_short_leaves_nothing(bus: str, step: str) -> None:
    """Cancelled as NetworkManager adds the profile, joins or saves the profile, as the
    factory reset ends an app's session: NetworkManager goes on, so the join waits until it
    has added the profile, and deletes it."""
    from fake_networkmanager import CONFIG, DISCONNECTED

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.held[step] = going = asyncio.Event()
            manager.stall = step == "joining"
            joining = joining_home(network)
            await waiting.until(
                lambda: manager.state == CONFIG if manager.stall else step in manager.calls,
                timeout=TIMEOUT,
            )
            joining.cancel()
            if step == "AddAndActivateConnection2":
                await asyncio.sleep(UNDO / 4)
                assert not joining.done()  # it waits for what it asked
            else:
                await waiting.until(lambda: manager.profiles == {}, timeout=TIMEOUT)
            going.set()
            with pytest.raises(asyncio.CancelledError):
                await within(joining, TIMEOUT)
            assert "Delete" in manager.calls and manager.profiles == {}
            await waiting.until(lambda: manager.state == DISCONNECTED, timeout=TIMEOUT)

    asyncio.run(main())


def test_a_join_cut_short_at_any_moment_leaves_nothing_the_reset_would_miss(bus: str) -> None:
    """Cancelled a little later each time, until past the time that a whole join takes."""
    from ai_robot.adapters.networkmanager.profiles import forget_made

    steps = 30

    async def main() -> None:
        async with started(bus) as (manager, network), resetting(bus) as client:
            began = asyncio.get_running_loop().time()
            await within(joining_home(network), TIMEOUT)
            whole = asyncio.get_running_loop().time() - began
            assert await forget_made(client) == 1
            for step in range(steps):
                manager.calls.clear()
                joining = joining_home(network)
                await asyncio.sleep(1.2 * whole * step / steps)
                joining.cancel()
                await within(asyncio.wait([joining]), TIMEOUT)
                assert manager.volatile == set()  # nor does any profile come later
                assert "Save" in manager.calls or manager.profiles == {}
                await forget_made(client)
                assert manager.profiles == {}

    asyncio.run(main())


def test_undoing_a_cancelled_join_takes_no_longer_than_undo_timeout(bus: str) -> None:
    """Whatever was left of the join's time: the reset, or the robot's stop, waits for it."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.silent = {"AddAndActivateConnection2"}  # NetworkManager hangs
            joining = joining_home(network, timeout=60.0)
            await waiting.until(
                lambda: "AddAndActivateConnection2" in manager.calls, timeout=TIMEOUT
            )
            began = asyncio.get_running_loop().time()
            joining.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(joining, TIMEOUT)
            assert asyncio.get_running_loop().time() - began >= UNDO * 0.9

    asyncio.run(main())


def test_a_profile_added_after_the_factory_reset_looked_is_never_on_the_disk(bus: str) -> None:
    """NetworkManager adds a profile whether or not the robot still waits, and may do so
    once the reset has looked for the robot's: it has it in memory only, and the robot
    forgets it as it starts again."""
    from fake_networkmanager import ACTIVATED

    from ai_robot.adapters.networkmanager.profiles import forget_made

    async def main() -> None:
        async with started(bus) as (manager, network), resetting(bus) as client:
            manager.held["AddAndActivateConnection2"] = adding = asyncio.Event()
            joining = joining_home(network)
            await waiting.until(
                lambda: "AddAndActivateConnection2" in manager.calls, timeout=TIMEOUT
            )
            assert await forget_made(client) == 0
            await network.close()  # the robot is killed: nothing undoes its join
            adding.set()
            await waiting.until(lambda: manager.state == ACTIVATED, timeout=TIMEOUT)
            assert len(manager.profiles) == 1 and manager.saved == []
            again = robot(bus)
            await again.open()
            try:
                assert manager.profiles == {}
                assert (await again.status()).state is NetworkState.DISCONNECTED
            finally:
                await again.close()
                joining.cancel()
                await asyncio.wait([joining])

    asyncio.run(main())


@pytest.mark.parametrize(
    ("ours", "in_memory"),
    [(True, False), (False, True)],
    ids=["saved", "another program's"],
)
def test_the_robot_keeps_any_other_network_as_it_starts(
    bus: str, ours: bool, in_memory: bool
) -> None:
    from fake_networkmanager import ACTIVATED

    from ai_robot.adapters.networkmanager.profiles import OWN

    async def main() -> None:
        async with started(bus) as (manager, _):
            path = manager.save(b"Home", "correct horse", own=OWN[7] if ours else None)
            if in_memory:
                manager.volatile.add(path)
            manager.active, manager.state = path, ACTIVATED
            again = robot(bus)
            await again.open()
            await again.close()
            assert list(manager.profiles) == [path]

    asyncio.run(main())


def test_a_robot_on_no_network_starts_without_a_warning(
    bus: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with started(bus) as (_, network):
            assert (await network.status()).state is NetworkState.DISCONNECTED

    asyncio.run(main())
    assert [record for record in caplog.records if record.name.startswith("ai_robot")] == []


def test_the_robot_starts_when_it_cannot_tell_whether_a_join_was_cut_short(
    bus: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with started(bus) as (manager, _):
            manager.exit_after = "GetDeviceByIpIface"
            again = robot(bus)
            await again.open()
            await again.close()

    asyncio.run(main())
    assert "cannot tell whether a join was cut short" in caplog.text


def test_a_new_network_takes_a_uuid_that_no_profile_has(bus: str) -> None:
    """Not one of a profile that NetworkManager does not show the robot either."""
    from ai_robot.adapters.networkmanager.profiles import OWN

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.save(b"Office", "office password", own=OWN[0])
            manager.private.add(manager.save(b"Cafe", "cafe password", own=OWN[1]))
            await within(joining_home(network), TIMEOUT)
            assert [manager.profiles[path]["connection"]["uuid"] for path in manager.saved] == [
                *OWN[:3]
            ]

    asyncio.run(main())


def test_a_join_fails_when_networkmanager_stops_as_it_is_asked_for_a_free_uuid(bus: str) -> None:
    """The robot does not take its failures for UUIDs that are all taken."""
    from ai_robot.adapters.networkmanager.profiles import OWN

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.save(b"Office", "office password", own=OWN[0])
            manager.exit_after = "GetConnectionByUuid"
            with pytest.raises(ConnectionError, match="NetworkManager is exiting"):
                await within(joining_home(network), TIMEOUT)

    asyncio.run(main())


def test_a_robot_that_can_keep_no_more_networks_says_so(
    bus: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ai_robot.adapters.networkmanager import profiles

    monkeypatch.setattr(profiles, "OWN", profiles.OWN[:1])

    async def main() -> None:
        async with started(bus) as (manager, network):
            office = manager.save(b"Office", "office password", own=profiles.OWN[0])
            with pytest.raises(JoinError, match="keeps no more networks") as error:
                await within(joining_home(network), TIMEOUT)
            assert error.value.failure is JoinFailure.OTHER
            assert "AddAndActivateConnection2" not in manager.calls
            assert manager.saved == [office]

    asyncio.run(main())
    assert "the robot keeps 1 networks, the most it can" in caplog.text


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
            assert old not in manager.profiles and len(manager.saved) == 1

    asyncio.run(main())


@pytest.mark.parametrize("known", [False, True])
def test_a_join_that_takes_too_long_is_abandoned(bus: str, known: bool) -> None:
    """Given more than undoing takes, as set-up's join_timeout is: the attempt stops, and
    what it did is undone within the join's time. A network the robot knows stays known."""
    from fake_networkmanager import DISCONNECTED

    limit = UNDO + 0.3

    async def main() -> None:
        async with started(bus) as (manager, network):
            password = "correct horse"
            before = [manager.save(b"Home", password)] if known else []
            manager.stall = True
            began = asyncio.get_running_loop().time()
            with pytest.raises(JoinError) as error:
                await within(
                    network.join(
                        b"Home",
                        None if known else password,
                        hidden=False,
                        security=None,
                        timeout=limit,
                    ),
                    TIMEOUT,
                )
            assert asyncio.get_running_loop().time() - began < limit  # undone in its time
            assert error.value.failure is JoinFailure.OTHER
            assert list(manager.profiles) == before
            await waiting.until(lambda: manager.state == DISCONNECTED, timeout=TIMEOUT)

    asyncio.run(main())


def test_undoing_a_join_stops_at_its_time(bus: str) -> None:
    """Set-up 2.4: the join answers within its time, however long NetworkManager takes to
    undo it; what is left is in its memory only."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            manager.stall = True
            manager.silent = {"Delete"}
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
            assert "Delete" in manager.calls and manager.saved == []

    asyncio.run(main())


@pytest.mark.parametrize(
    ("known", "hung"),
    [(False, "GetAllAccessPoints"), (True, "ActivateConnection")],
)
def test_a_step_that_hangs_ends_the_join_with_time_to_undo(
    bus: str, known: bool, hung: str
) -> None:
    """Before the activation, and the call that starts it with a profile saved before:
    there is nothing to undo."""

    async def main() -> None:
        async with started(bus) as (manager, network):
            if known:
                manager.save(b"Home", "correct horse")
            manager.silent = {hung}
            began = asyncio.get_running_loop().time()
            with pytest.raises(JoinError) as error:
                await within(
                    network.join(
                        b"Home",
                        None if known else "correct horse",
                        hidden=False,
                        security=None,
                        timeout=1.0,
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


def test_the_robot_s_own_uuids_never_change() -> None:
    """A network that an earlier release joined is found by the UUID it gave."""
    pytest.importorskip("dbus_fast")
    from ai_robot.adapters.networkmanager.profiles import OWN

    assert len(set(OWN)) == 256
    assert (OWN[0], OWN[-1]) == (
        "c8e25abc-f58a-51b3-ba26-fdb31a05affb",
        "ef8702e6-e013-56b7-a335-312a800bf366",
    )


@pytest.mark.parametrize(
    ("knob", "member"),
    [
        ("leave_after", "GetConnectionByUuid"),  # the profile is deleted of one that left
        ("exit_after", "GetConnectionByUuid"),  # it keeps its name, and fails each call
        ("leave_after", "ListConnections"),  # each profile is asked of one no longer there
        ("leave_after", "GetSettings"),
        ("exit_after", "ListConnections"),
    ],
)
def test_the_factory_reset_fails_when_networkmanager_stops(
    bus: str, knob: str, member: str
) -> None:
    """A reset that cannot look for every profile fails, to be done again, and deletes no
    profile of the NetworkManager that follows: had it taken the profiles it found for all
    of them, the next NetworkManager would join a network set-up joined. The profiles that
    it lists are those set-up made before they had UUIDs of their own."""
    from fake_networkmanager import FakeNetworkManager

    from ai_robot.adapters.networkmanager.profiles import MADE, MARK, OWN, forget_made

    def old(own: str) -> dict[str, Any]:
        return {"own": own} if member == "GetConnectionByUuid" else {"user": {MARK: MADE}}

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        home = manager.save(b"Home", "correct horse", **old(OWN[0]))
        cafe = manager.save(b"Cafe", "cafe password", **old(OWN[1]))
        setattr(manager, knob, member)
        following = FakeNetworkManager(bus, [])
        office = following.save(b"Office", "office password")  # the same path as Home's
        await manager.start()
        await following.start()
        try:
            async with resetting(bus) as client:
                with pytest.raises(ConnectionError):
                    await forget_made(client)
            assert list(following.profiles) == [office]
            assert list(manager.profiles) == [home, cafe]
        finally:
            await following.stop()
            await manager.stop()

    asyncio.run(main())


def test_the_factory_reset_forgets_every_network_set_up_joined_and_no_other(bus: str) -> None:
    """Those with a UUID of the robot's, in memory too, and those that set-up marked before;
    not one gone as NetworkManager listed it, nor another user's own."""
    from fake_networkmanager import SETTINGS_PATH, FakeNetworkManager

    from ai_robot.adapters.networkmanager.profiles import MADE, MARK, OWN, forget_made

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        manager.ghosts.add(f"{SETTINGS_PATH}/90")
        private = manager.save(b"Hers", "her password")
        manager.private.add(private)
        office = manager.save(b"Office", "office password")
        manager.save(b"Home", "correct horse", own=OWN[0])
        manager.save(b"Cafe", "cafe password", own=OWN[-1])
        manager.volatile.add(manager.save(b"Hotel", "hotel password", own=OWN[2]))
        manager.save(b"Old", "old password", user={MARK: MADE})
        await manager.start()
        try:
            async with resetting(bus) as client:
                assert await forget_made(client) == 4
            assert list(manager.profiles) == [private, office]
        finally:
            await manager.stop()

    asyncio.run(main())


@pytest.mark.parametrize("refused", ["GetConnectionByUuid", "Delete"])
def test_the_factory_reset_never_passes_over_a_network_of_the_robot_s(
    bus: str, refused: str
) -> None:
    """NetworkManager refuses the robot its own profile when the bus does not say in time who
    asks: the reset fails, to be done again."""
    from fake_networkmanager import PRIVATE, FakeNetworkManager

    from ai_robot.adapters.dbus import CallError
    from ai_robot.adapters.networkmanager.profiles import OWN, forget_made

    async def main() -> None:
        manager = FakeNetworkManager(bus, [])
        home = manager.save(b"Home", "correct horse", own=OWN[3])
        if refused == "Delete":
            manager.refused["Delete"] = PRIVATE
        else:
            manager.private.add(home)
        await manager.start()
        try:
            async with resetting(bus) as client:
                with pytest.raises(CallError, match=f"{refused} failed") as error:
                    await forget_made(client)
                assert error.value.name == PRIVATE
                assert list(manager.profiles) == [home]
                manager.refused.clear()
                manager.private.clear()
                assert await forget_made(client) == 1
            assert manager.profiles == {}
        finally:
            await manager.stop()

    asyncio.run(main())


def test_the_factory_reset_goes_on_when_a_join_cut_short_deletes_its_profile_first(
    bus: str,
) -> None:
    from fake_networkmanager import CONFIG

    from ai_robot.adapters.networkmanager.profiles import forget_made

    async def main() -> None:
        async with started(bus) as (manager, network), resetting(bus) as client:
            manager.stall = True
            joining = joining_home(network)
            await waiting.until(lambda: manager.state == CONFIG, timeout=TIMEOUT)
            manager.held["Delete"] = deleting = asyncio.Event()
            forgetting = asyncio.create_task(forget_made(client))
            await waiting.until(lambda: "Delete" in manager.calls, timeout=TIMEOUT)
            del manager.held["Delete"]  # the join's is answered first
            joining.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(joining, TIMEOUT)
            assert manager.profiles == {}
            deleting.set()
            assert await within(forgetting, TIMEOUT) == 1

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
