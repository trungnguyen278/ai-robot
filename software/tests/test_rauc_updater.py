# SPDX-License-Identifier: MIT
"""The robot's updater (adapters/rauc/updater.py) with a fake RAUC and a fake logind, on a
private D-Bus: a bundle on the disk inspected, installed and restarted into
(docs/decisions/0014-updates.md, decision 8; docs/decisions/0025-power-loss.md, decision 2;
docs/decisions/0029-download-then-install.md, decision 5). Its downloads are
test_rauc_download.py's."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from local_dbus import impersonate, lose, private_bus
from logs import of_the_test
from waiting import until, within

from ai_robot.adapters import create_adapter
from ai_robot.adapters.files import json_file
from ai_robot.core.config import ConfigError
from ai_robot.core.releases import Release
from ai_robot.ports.updates import InstallError, InstallFailed

pytest.importorskip("dbus_fast")

TIMEOUT = 10.0  # seconds that anything here may take, far above what it needs
ANSWER = 5.0  # seconds that a service may take to answer; a test of one that does not, less
DATA = b"a bundle, as RAUC reads it"
SHA256 = hashlib.sha256(DATA).hexdigest()
NEWER = "99.0.0"  # newer than the robot's software, and what the fake RAUC's bundle is
RELEASE = Release("robot", "concept-v0", NEWER, "https://x.example/", len(DATA), SHA256)
INSTALL_FAILED, INVALID = InstallError.INSTALL_FAILED, InstallError.INVALID_UPDATE


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[str]:
    with private_bus(tmp_path) as address:
        yield address


@pytest.fixture(autouse=True)
def one_line_each(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """What RAUC, logind or the bus says forges no line of the robot's log."""
    yield
    assert not [line for line in of_the_test(caplog, "ai_robot") if "\n" in line]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The updater's, which holds the bundle of ``RELEASE``, whole."""
    folder = tmp_path / "update"
    record = {"version": NEWER, "size": len(DATA), "sha256": SHA256, "tag": None}
    json_file.write(folder / "bundle.json", record)
    (folder / "bundle.raucb").write_bytes(DATA)
    return folder


@contextlib.asynccontextmanager
async def updating(bus: str, folder: Path, **settings: Any) -> AsyncIterator[Any]:
    """The robot's updater, open."""
    from ai_robot.adapters.rauc.updater import RaucUpdater

    updater = RaucUpdater(**{**table(folder, bus), "timeout": ANSWER, **settings})
    await updater.open()
    try:
        yield updater
    finally:
        await within(updater.close(), TIMEOUT)


def table(folder: Path, bus: str) -> dict[str, Any]:
    return {
        "folder": str(folder),
        "room": 1 << 20,
        "stall": 1.0,
        "attempts": 3,
        "retry_delay": 0.01,
        "redirects": 2,
        "bus": bus,
        "timeout": ANSWER,
    }


@contextlib.asynccontextmanager
async def robot(bus: str, folder: Path, **settings: Any) -> AsyncIterator[tuple[Any, Any, Any]]:
    """RAUC and logind on the bus, and the robot's updater."""
    from fake_logind import FakeLogind
    from fake_rauc import FakeRauc

    rauc, logind = FakeRauc(bus), FakeLogind(bus)
    await rauc.start()
    await logind.start()
    try:
        async with updating(bus, folder, **settings) as updater:
            yield rauc, logind, updater
    finally:
        await rauc.stop()
        await logind.stop()


async def write(updater: Any, of: Release = RELEASE) -> list[int]:
    """What a write that goes well tells of how far it is."""
    told: list[int] = []
    await within(updater.write(of, told.append), TIMEOUT)
    return told


async def fails(call: Any) -> InstallError:
    """The error that ``call``, of the updater, ends with."""
    with pytest.raises(InstallFailed) as raised:
        await within(call, TIMEOUT)
    assert raised.value.__cause__ is None
    return raised.value.error


def nothing(_: int) -> None:
    """A progress that no one follows."""


def files(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


HELD = ["bundle.json", "bundle.raucb"]


STUCK = """
import asyncio, contextlib, os
from dbus_fast.aio import MessageBus

async def main():
    bus = await MessageBus(bus_address=os.environ["DBUS_STARTER_ADDRESS"]).connect()
    with contextlib.suppress(EOFError):  # until the bus goes
        await bus.wait_for_disconnect()

asyncio.run(main())
"""


# ---- the write ----


def test_the_bundle_downloaded_is_inspected_then_installed_and_deleted(
    bus: str, folder: Path
) -> None:
    from dbus_fast import Variant
    from fake_rauc import HASH

    async def main() -> None:
        async with robot(bus, folder) as (rauc, logind, updater):
            assert await updater.held(RELEASE) == 100
            assert (await write(updater))[-1] == 100
            path = str(folder / "bundle.raucb")
            assert [member for member, _ in rauc.calls] == ["InspectBundle", "Get", "InstallBundle"]
            assert rauc.named("InspectBundle") == [[path, {}]]
            # What was inspected is installed, and nothing put in its place since.
            only = {"require-manifest-hash": Variant("s", HASH)}
            assert rauc.named("InstallBundle") == [[path, only]]
            assert logind.calls == [("CanReboot", [])]
            assert files(folder) == []
            assert await updater.held(RELEASE) == 0

    asyncio.run(main())


@pytest.mark.parametrize(
    ("bundle", "software", "why"),
    [
        ({}, "99.0.0", "not above the robot's software"),
        ({}, "99.0.0+other", "not above the robot's software"),
        ({}, "99.0.1-rc.1", "not above the robot's software"),
        ({"version": "99.0.1"}, "1.0.0", "another version"),
        ({"version": "99.0.0-rc.1"}, "1.0.0", "another version"),
        ({"version": "v99"}, "1.0.0", "another version"),  # which SemVer cannot read
        ({"version": ""}, "1.0.0", "another version"),
        ({"version": None}, "1.0.0", "another version"),  # which a manifest may leave out
        ({"compatible": "another-robot"}, "1.0.0", "not for this robot"),
        ({"compatible": "AI-robot-concept-v0"}, "1.0.0", "not for this robot"),
    ],
)
def test_a_bundle_that_is_not_the_releases_update_is_invalid(
    bus: str,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bundle: dict[str, str | None],
    software: str,
    why: str,
) -> None:
    monkeypatch.setattr("ai_robot.adapters.rauc.updater.software_version", lambda: software)

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.bundle |= bundle
            assert await fails(updater.write(RELEASE, nothing)) is INVALID
            assert rauc.named("InstallBundle") == []
            assert files(folder) == HELD  # the module lets go of it

    asyncio.run(main())
    assert any(why in text for text in caplog.messages)


@pytest.mark.parametrize("version", ["99.0.0+20261227", "99.0.0"])
def test_a_build_of_the_releases_version_is_that_version(
    bus: str, folder: Path, version: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.bundle["version"] = version
            await write(updater)

    asyncio.run(main())


def test_a_bundle_whose_signature_rauc_refuses_is_invalid(
    bus: str, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    refusal = "signature verification failed: Verify error: self-signed certificate\nin chain"

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.refusal = refusal
            assert await fails(updater.write(RELEASE, nothing)) is INVALID
            # Twice, with no install running each time.
            assert [member for member, _ in rauc.calls] == [
                "InspectBundle",
                "GetArtifactStatus",
            ] * 2

    asyncio.run(main())
    assert any("self-signed certificate\\nin chain" in text for text in caplog.messages)


def test_a_rauc_that_is_busy_judges_no_bundle(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.begin()  # an install that someone else asked for
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert rauc.named("InstallBundle") == []

    asyncio.run(main())


def test_an_install_of_someone_elses_that_ends_as_rauc_refuses_judges_no_bundle(
    bus: str, folder: Path
) -> None:
    """It may end before RAUC is asked whether one runs: RAUC inspects the bundle again."""

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.begin()
            rauc.ends_after = "InspectBundle"
            await write(updater)
            members = [member for member, _ in rauc.calls]
            assert members[:3] == ["InspectBundle", "GetArtifactStatus", "InspectBundle"]
            assert len(rauc.named("InstallBundle")) == 1

    asyncio.run(main())


@pytest.mark.parametrize("missing", ["compatible", "manifest-hash"])
def test_a_rauc_that_does_not_say_what_the_bundle_is_installs_nothing(
    bus: str, folder: Path, missing: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            if missing == "manifest-hash":
                rauc.manifest_hash = None
            else:
                del rauc.bundle[missing]
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert rauc.named("InstallBundle") == []

    asyncio.run(main())


@pytest.mark.parametrize("version", [(1, 12, 0), (1, 13, 0)])
def test_a_rauc_older_than_the_robot_needs_fails_the_install_and_says_so(
    bus: str, folder: Path, caplog: pytest.LogCaptureFixture, version: tuple[int, ...]
) -> None:
    """1.13 has no ``require-manifest-hash``, and 1.12 no ``GetArtifactStatus`` either."""

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.version = version
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            if version < (1, 13):
                assert await fails(updater.written(RELEASE.version, nothing)) is INSTALL_FAILED

    asyncio.run(main())
    said = [text for text in caplog.messages if "RAUC is too old: the robot needs 1.15.1" in text]
    assert len(said) == (2 if version < (1, 13) else 1)


def test_a_write_that_fails_keeps_the_bundle_and_checks_it_again(
    bus: str, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            assert await updater.held(RELEASE) == 100
            rauc.error = "Installation error: write failed\nread error"
            told: list[int] = []
            assert await fails(updater.write(RELEASE, told.append)) is INSTALL_FAILED
            assert 100 not in told  # which RAUC says as an install ends, whichever way
            assert files(folder) == HELD
            # The disk may be why.
            (folder / "bundle.raucb").write_bytes(bytes(len(DATA)))
            assert await updater.held(RELEASE) == 99
            # Which RAUC is not asked to install.
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert len(rauc.named("InstallBundle")) == 1

    asyncio.run(main())
    # RAUC's words, quoted: a line of them forges no line of the log.
    assert any("write failed\\nread error" in text for text in caplog.messages)


def test_a_write_asks_for_nothing_without_the_whole_bundle(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, logind, updater):
            (folder / "bundle.raucb").write_bytes(DATA[:-1])
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert rauc.calls == [] and logind.calls == []

    asyncio.run(main())


@pytest.mark.parametrize("can", ["no", "challenge", "na", "refuse", "silent"])
def test_a_write_that_no_restart_can_follow_does_not_begin(
    bus: str, folder: Path, can: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, logind, updater):
            if can in ("refuse", "silent"):
                getattr(logind, can).add("CanReboot")
            else:
                logind.can_reboot = can
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert rauc.calls == [] and files(folder) == HELD

    asyncio.run(main())


@pytest.mark.parametrize("member", ["InspectBundle", "Get", "InstallBundle"])
@pytest.mark.parametrize("how", ["refuse", "silent"])
def test_a_call_that_fails_fails_the_install_and_judges_no_bundle(
    bus: str, folder: Path, member: str, how: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, _, updater):
            getattr(rauc, how).add(member)
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED

    asyncio.run(main())


def test_the_progress_is_raucs_until_the_install_went_well(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.hold, rauc.steps = True, ()
            told: list[int] = []
            writing = asyncio.create_task(updater.write(RELEASE, told.append))
            await until(lambda: rauc.named("InstallBundle"), TIMEOUT)
            expected: list[int] = []
            for percent in (0, 20, 60, 99):
                rauc.say_progress(percent, "Copying image")
                expected.append(percent)
                await until(lambda: told == expected, TIMEOUT)
                rauc.say_progress(percent, "Copying image done.")  # told once
                await asyncio.sleep(0.02)
            rauc.say_progress(100, "Installing failed.")  # its end, whichever way it goes
            await asyncio.sleep(0.02)
            assert told == expected
            rauc.finish()
            await within(writing, TIMEOUT)
            assert told == [0, 20, 60, 99, 100]

    asyncio.run(main())


def test_an_install_takes_the_time_that_it_takes(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, _, updater):
            rauc.hold = True
            told: list[int] = []
            writing = asyncio.create_task(updater.write(RELEASE, told.append))
            await until(lambda: 99 in told, TIMEOUT)
            await asyncio.sleep(0.6)  # past what an answer may take
            assert not writing.done()
            rauc.finish()
            await within(writing, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("leaves", ["rauc", "bus"])
def test_a_write_fails_if_rauc_or_the_bus_leaves(bus: str, folder: Path, leaves: str) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.hold = True
            told: list[int] = []
            writing = asyncio.create_task(updater.write(RELEASE, told.append))
            await until(lambda: 99 in told, TIMEOUT)
            await (rauc.leave() if leaves == "rauc" else lose(bus))
            assert await fails(writing) is INSTALL_FAILED
            assert files(folder) == HELD

    asyncio.run(main())


@pytest.mark.parametrize("member", ["InspectBundle", "InstallBundle"])
def test_a_bus_lost_during_a_call_fails_the_install(bus: str, folder: Path, member: str) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=2 * TIMEOUT) as (rauc, _, updater):
            rauc.silent.add(member)
            writing = asyncio.create_task(updater.write(RELEASE, nothing))
            await until(lambda: rauc.named(member), TIMEOUT)
            await lose(bus)
            assert await fails(writing) is INSTALL_FAILED

    asyncio.run(main())


def test_an_install_goes_with_its_process(bus: str, folder: Path) -> None:
    """RAUC started again installs nothing: what it says is of another install."""
    from fake_rauc import FakeRauc

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.hold = True
            writing = asyncio.create_task(updater.write(RELEASE, nothing))
            await until(lambda: rauc.named("InstallBundle"), TIMEOUT)
            again = FakeRauc(bus)
            await again.start()
            again.finish()
            assert await fails(writing) is INSTALL_FAILED
            await again.stop()

    asyncio.run(main())


def test_a_conversation_is_with_one_process(bus: str) -> None:
    from fake_rauc import FakeRauc

    from ai_robot.adapters.rauc.service import rauc as conversation

    async def main() -> None:
        first, again = FakeRauc(bus), FakeRauc(bus)
        await first.start()
        async with conversation(bus, ANSWER) as service:
            await first.leave()
            await again.start()
            with pytest.raises(ConnectionError):  # and not what the new one answers
                await service.busy()
            assert again.calls == []
            await lose(bus)
            await until(lambda: service._lost.done(), TIMEOUT)
            with pytest.raises(ConnectionError, match="lost the D-Bus"):
                await service.busy()
        await again.stop()

    asyncio.run(main())


def test_a_pause_of_the_robot_leaves_rauc_to_its_install(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.hold = True
            writing = asyncio.create_task(updater.write(RELEASE, nothing))
            await until(lambda: rauc.named("InstallBundle"), TIMEOUT)
            writing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(writing, TIMEOUT)
            rauc.finish()
            assert await within(updater.written(NEWER, nothing), TIMEOUT)

    asyncio.run(main())


def test_only_raucs_process_says_how_an_install_goes(bus: str, folder: Path) -> None:
    from dbus_fast import Message, MessageType, Variant
    from fake_rauc import INSTALLER, PROPERTIES

    def said(to: str, interface: str, member: str, signature: str, body: list[Any]) -> Message:
        return Message(
            message_type=MessageType.SIGNAL,
            destination=to,
            path="/",
            interface=interface,
            member=member,
            signature=signature,
            body=body,
        )

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.hold = True
            told: list[int] = []
            writing = asyncio.create_task(updater.write(RELEASE, told.append))
            await until(lambda: 99 in told, TIMEOUT)
            robots = rauc.caller
            rauc.say_progress(7, interface="org.example.Other")
            progress = {"Progress": Variant("(isi)", [7, "Installing", 1])}
            changed = [INSTALLER, progress, []]
            await impersonate(bus, said(robots, INSTALLER, "Completed", "i", [0]))
            await impersonate(
                bus, said(robots, PROPERTIES, "PropertiesChanged", "sa{sv}as", changed)
            )
            assert not writing.done() and told[-1] == 99
            rauc.finish()
            await within(writing, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("earlier", [0, 1])
def test_what_is_heard_of_an_earlier_install_is_not_of_the_robots(
    bus: str, folder: Path, earlier: int
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.earlier, rauc.hold, rauc.steps = earlier, True, ()
            told: list[int] = []
            writing = asyncio.create_task(updater.write(RELEASE, told.append))
            await until(lambda: rauc.named("InstallBundle"), TIMEOUT)
            await asyncio.sleep(0.05)
            assert not writing.done()
            rauc.finish()
            await within(writing, TIMEOUT)
            assert told == [100]

    asyncio.run(main())


# ---- a write that began before the robot started ----


@pytest.mark.parametrize(
    ("version", "status", "written"),
    [
        (NEWER, "ok", True),
        ("99.0.0+20261227", "ok", True),
        (NEWER, "pending", False),
        ("98.0.0", "ok", False),
        ("98.0.0", "pending", False),  # RAUC names the new version once it has written it
        ("98.0.0", "failed", False),
        ("the factory's", "ok", False),
        (None, "pending", False),
    ],
)
def test_the_slots_say_whether_a_write_ended(
    bus: str, folder: Path, version: str | None, status: str, written: bool
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.write(status, version)
            assert await within(updater.written(NEWER, nothing), TIMEOUT) is written
            assert files(folder) == ([] if written else HELD)

    asyncio.run(main())


@pytest.mark.parametrize("part", ["system.1", "boot.1"])
@pytest.mark.parametrize("status", ["pending", "failed"])
def test_a_write_ended_only_once_each_part_of_the_slot_did(
    bus: str, folder: Path, part: str, status: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.write("ok", NEWER)
            rauc.slots[part]["status"] = status
            if status == "failed":
                assert await fails(updater.written(NEWER, nothing)) is INSTALL_FAILED
            else:
                assert not await within(updater.written(NEWER, nothing), TIMEOUT)
            assert files(folder) == HELD

    asyncio.run(main())


def test_the_slot_that_runs_is_no_write(bus: str, folder: Path) -> None:
    """As once the robot runs the version: nothing else holds it."""

    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            for name in ("system.0", "boot.0"):
                rauc.slots[name] |= {"status": "ok", "bundle.version": NEWER}
            assert not await within(updater.written(NEWER, nothing), TIMEOUT)
            for name in ("system.1", "boot.1"):
                del rauc.slots[name]
            assert not await within(updater.written(NEWER, nothing), TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("error", ["", "Installation error: write failed"])
def test_a_write_that_goes_on_is_waited_for(bus: str, folder: Path, error: str) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, _, updater):
            rauc.error = error
            rauc.begin()
            rauc.go_on()
            told: list[int] = []
            settling = asyncio.create_task(updater.written(NEWER, told.append))
            await until(lambda: rauc.named("GetArtifactStatus"), TIMEOUT)
            await asyncio.sleep(0.6)  # past what an answer may take
            rauc.say_progress(99)
            await until(lambda: told == [99], TIMEOUT)
            assert not settling.done()
            rauc.finish()
            if error:
                assert await fails(settling) is INSTALL_FAILED
                assert files(folder) == HELD
            else:
                assert await within(settling, TIMEOUT)
                assert told == [99, 100] and files(folder) == []

    asyncio.run(main())


def test_a_write_that_rauc_left_is_judged_by_its_slots(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, _, updater):
            rauc.begin()
            rauc.go_on()
            settling = asyncio.create_task(updater.written(NEWER, nothing))
            await until(lambda: rauc.named("GetArtifactStatus"), TIMEOUT)
            await rauc.leave()
            await rauc.start()  # as the bus starts it when the robot asks again
            assert not await within(settling, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("member", ["GetArtifactStatus", "GetSlotStatus"])
@pytest.mark.parametrize("how", ["refuse", "silent"])
def test_a_rauc_that_cannot_tell_fails_the_install(
    bus: str, folder: Path, member: str, how: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, _, updater):
            rauc.write("ok", NEWER)
            getattr(rauc, how).add(member)
            assert await fails(updater.written(NEWER, nothing)) is INSTALL_FAILED

    asyncio.run(main())


def test_the_bus_starts_rauc_for_the_robot(tmp_path: Path, folder: Path) -> None:
    program = Path(__file__).with_name("fake_rauc.py")

    async def main() -> None:
        with private_bus(tmp_path, {"de.pengutronix.rauc": program}) as bus:
            async with updating(bus, folder) as updater:
                assert await within(updater.written(NEWER, nothing), TIMEOUT)

    asyncio.run(main())


def test_a_rauc_that_the_bus_starts_in_vain_fails_the_install(tmp_path: Path, folder: Path) -> None:
    program = tmp_path / "stuck.py"  # it starts, and never takes its name
    program.write_text(STUCK, encoding="utf-8")

    async def main() -> None:
        with private_bus(tmp_path, {"de.pengutronix.rauc": program}) as bus:
            async with updating(bus, folder, timeout=0.5) as updater:
                assert await fails(updater.written(NEWER, nothing)) is INSTALL_FAILED

    asyncio.run(main())


@pytest.mark.parametrize("without", ["rauc", "bus"])
def test_without_rauc_or_the_bus_an_install_fails(bus: str, folder: Path, without: str) -> None:
    address = bus if without == "rauc" else "unix:path=/nonexistent/bus"

    async def main() -> None:
        async with updating(address, folder) as updater:
            assert await fails(updater.written(NEWER, nothing)) is INSTALL_FAILED
            assert await fails(updater.write(RELEASE, nothing)) is INSTALL_FAILED
            assert await fails(updater.restart()) is INSTALL_FAILED

    asyncio.run(main())


def test_a_bundle_that_cannot_be_deleted_is_installed_all_the_same(
    bus: str, folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ai_robot.adapters.rauc.bundle import BundleFile

    def broken(_: BundleFile) -> None:
        raise OSError("Read-only file system")

    monkeypatch.setattr(BundleFile, "delete", broken)

    async def main() -> None:
        async with robot(bus, folder) as (_, _, updater):
            await write(updater)
            assert await within(updater.written(NEWER, nothing), TIMEOUT)

    asyncio.run(main())
    assert len([text for text in caplog.messages if "cannot delete the bundle" in text]) == 2


# ---- the restart ----


def test_the_robot_restarts_into_the_slot_written(bus: str, folder: Path) -> None:
    async def main() -> None:
        async with robot(bus, folder) as (rauc, logind, updater):
            await within(updater.restart(), TIMEOUT)
            # A power cut since the write disarmed the trial: it is armed again, first.
            assert rauc.calls == [("Mark", ["active", "other"])]
            assert logind.calls == [("Reboot", [False])]

    asyncio.run(main())


@pytest.mark.parametrize("service", ["rauc", "logind"])
@pytest.mark.parametrize("how", ["refuse", "silent"])
def test_a_restart_that_is_refused_fails_the_install(
    bus: str, folder: Path, service: str, how: str
) -> None:
    async def main() -> None:
        async with robot(bus, folder, timeout=0.3) as (rauc, logind, updater):
            fake, member = (rauc, "Mark") if service == "rauc" else (logind, "Reboot")
            getattr(fake, how).add(member)
            assert await fails(updater.restart()) is INSTALL_FAILED
            if service == "rauc":
                assert logind.calls == []  # no restart into the version that runs

    asyncio.run(main())


# ---- its settings ----


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("folder", ""),
        ("folder", 5),
        ("folder", "update"),
        ("folder", "./update"),
        ("room", 0),
        ("room", 1.5),
        ("stall", 0),
        ("attempts", 0),
        ("retry_delay", -1.0),
        ("redirects", 0),
        ("bus", ""),
        ("bus", None),
        ("timeout", 0),
    ],
)
def test_the_updater_takes_only_settings_it_can_use(folder: Path, setting: str, value: Any) -> None:
    settings = {**table(folder, "system"), setting: value}
    with pytest.raises(ConfigError, match=rf"ports\.updater.*{setting}"):
        create_adapter("updater", {"adapter": "rauc", "rauc": settings})


def test_the_folder_may_be_in_the_robots_home(monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_robot.adapters.rauc.updater import RaucUpdater

    monkeypatch.setenv("HOME", "/home/robot")
    updater = RaucUpdater(**{**table(Path("/"), "system"), "folder": "~/state/update"})
    assert updater._downloads.path == Path("/home/robot/state/update/bundle.raucb")
