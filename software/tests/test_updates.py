# SPDX-License-Identifier: MIT
"""The robot's updates: the updater's port, the record of its last failed install, and
the updates module (platform/protocols/cloud/README.md, Updates and Update required)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import waiting

from ai_robot import software_version
from ai_robot.adapters import create_adapter
from ai_robot.adapters.files.update_record import FileUpdateRecord
from ai_robot.adapters.sim.updates import SimUpdater, SimUpdateRecord
from ai_robot.core.bus import Bus, Subscription
from ai_robot.core.config import ConfigError, platform_dir
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.core.versions import newer
from ai_robot.messages import CloudStatus, SettingOffered, UpdatesChanged
from ai_robot.modules.updates import STATUS_SETTING, UpdatesModule
from ai_robot.ports import Install, InstallError, InstallState, UpdateState
from ai_robot.ports.updates import MAX_VERSION

TIMEOUT = 5.0
NEWER = "99.0.0"  # newer than the robot's software
FAILED = Install(NEWER, InstallState.FAILED, 40, InstallError.ROLLED_BACK)

# ---- the port's types ----


@pytest.mark.parametrize(
    "fields",
    [
        {"version": "v1.0.0"},  # not SemVer's
        {"state": "lost"},  # not a state
        {"state": InstallState.FAILED},  # a failure without its error
        {"error": InstallError.INSTALL_FAILED},  # an error without a failure
        {"error": "lost", "state": InstallState.FAILED},  # not an error
        {"progress": 101},
        {"progress": -1},
        {"progress": 42.0},
        {"progress": True},
        {"version": "1.0.0-" + "a" * (MAX_VERSION - 5)},  # SemVer's, but past the link's
    ],
)
def test_an_install_holds_only_what_the_link_can_say(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Install(**{"version": "1.0.0", "state": InstallState.INSTALLING, **fields})


def test_an_install_takes_the_protocols_codes() -> None:
    install = Install("1.0.0", "failed", 0, "rolled_back")  # type: ignore[arg-type]
    assert install.state is InstallState.FAILED and install.error is InstallError.ROLLED_BACK
    assert Install("1.0.0", InstallState.DOWNLOADING, 100).progress == 100


@pytest.mark.parametrize(
    "fields",
    [
        {"channel": "Stable"},
        {"channel": ""},
        {"channel": "a" * 65},
        {"automatic": 1},
        {"available": "1.0"},
        {"available": "1.0.0-" + "a" * (MAX_VERSION - 5)},  # SemVer's, but past the link's
    ],
)
def test_an_update_holds_only_what_the_link_can_say(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        UpdateState(**{"channel": "stable", "automatic": True, **fields})


def test_a_channel_is_a_code_of_up_to_64_characters() -> None:
    assert UpdateState("b" + "_" * 63, False).channel == "b" + "_" * 63


def test_a_version_is_as_long_as_the_link_carries_at_most() -> None:
    root = json.loads((platform_dir() / "cloud" / "schema.json").read_text(encoding="utf-8"))
    assert root["$defs"]["semver"]["maxLength"] == MAX_VERSION
    longest = "1.0.0-" + "a" * (MAX_VERSION - 6)
    state = UpdateState("stable", True, longest, Install(longest, InstallState.WAITING))
    assert state.available == longest and state.install is not None
    # The simulated updater's offer is a setting: the robot's build refuses a longer one.
    table = {"adapter": "sim", "sim": {"channel": "stable", "automatic": True}}
    with pytest.raises(ConfigError, match=r"ports\.updater.*available version"):
        create_adapter("updater", {**table, "sim": {**table["sim"], "offers": longest + "a"}})


# ---- the record of the last failed install ----


def test_the_last_failed_install_survives_a_restart(tmp_path: Path) -> None:
    async def main() -> None:
        path = tmp_path / "state" / "update.json"
        await FileUpdateRecord(path=str(path)).save(FAILED)
        assert await FileUpdateRecord(path=str(path)).load() == FAILED
        unknown = Install("1.0.0", InstallState.FAILED, None, InstallError.INSTALL_FAILED)
        await FileUpdateRecord(path=str(path)).save(unknown)
        assert await FileUpdateRecord(path=str(path)).load() == unknown
        await FileUpdateRecord(path=str(path)).save(None)
        assert await FileUpdateRecord(path=str(path)).load() is None
        assert json.loads(path.read_text(encoding="utf-8")) is None

    asyncio.run(main())


def test_no_record_is_no_failed_install(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="ai_robot"):
        assert asyncio.run(FileUpdateRecord(path=str(tmp_path / "none.json")).load()) is None
    assert not [r for r in caplog.records if r.name.startswith("ai_robot")]  # nothing to say


DEEP = 100_000  # levels of nesting, far past what json.loads takes before RecursionError


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"error": "rolled_back"}',
        '{"version": 1, "error": "rolled_back"}',
        '{"version": "1.0.0", "error": "lost"}',
        '{"version": "1.0.0"}',
        '{"version": "1.0.0", "error": "rolled_back", "progress": 101}',
        '{"version": "1.0.0", "error": "rolled_back", "error": "install_failed"}',
        pytest.param("[" * DEEP + "]" * DEEP, id="deep"),
        pytest.param('{"version": "1.0.0", "error": "rolled_back", "x": ' * DEEP, id="deep-open"),
    ],
)
def test_a_record_that_cannot_be_read_is_no_failed_install(
    tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "update.json"
    path.write_bytes(text.encode())
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileUpdateRecord(path=str(path)).load()) is None
    assert "last failed install" in caplog.text


def test_a_folder_in_the_records_place_is_no_failed_install(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "update.json"
    path.mkdir()
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileUpdateRecord(path=str(path)).load()) is None
    assert "last failed install" in caplog.text


def test_a_record_needs_a_path() -> None:
    with pytest.raises(ValueError, match="path"):
        FileUpdateRecord(path="")


# ---- the module ----


class FailingRecord(SimUpdateRecord):
    async def save(self, failed: Install | None) -> None:
        raise OSError("the disk is full")


def updater(offers: str = "") -> SimUpdater:
    return SimUpdater(channel="stable", automatic=True, offers=offers)


@contextlib.asynccontextmanager
async def running(
    bus: Bus, sim: SimUpdater, record: SimUpdateRecord | None = None
) -> AsyncIterator[UpdatesModule]:
    ports = {"updater": sim, "update_record": record or SimUpdateRecord()}
    ctx = ModuleContext(
        name="updates",
        bus=bus,
        ports=ports,  # type: ignore[arg-type]
        robot=RobotInfo(display_name="Robot", kind="robot", model="concept-v0"),
        log=logging.getLogger("test"),
    )
    module = UpdatesModule(ctx)
    await module.start()
    task = asyncio.create_task(module.run())
    try:
        yield module
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await module.stop()


async def next_update(updates: Subscription[UpdatesChanged]) -> UpdateState:
    return (await asyncio.wait_for(updates.get(), TIMEOUT)).update


async def next_text(lines: Subscription[SettingOffered]) -> str:
    while True:
        offered = await asyncio.wait_for(lines.get(), TIMEOUT)
        if offered.setting.name == STATUS_SETTING:
            return str(offered.setting.value)


def test_the_cloud_hears_the_updates_once_the_module_has_started() -> None:
    async def main() -> None:
        bus = Bus()
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        async with running(bus, updater(NEWER)):
            assert updates.pending  # before any module runs: in the first hello
            assert await next_update(updates) == UpdateState("stable", True, NEWER)
            assert await next_text(lines) == f"Version {NEWER} available"

    asyncio.run(main())


@pytest.mark.parametrize("offers", ["", "0.0.1", software_version()])
def test_only_a_newer_version_is_available(offers: str) -> None:
    async def main() -> None:
        bus = Bus()
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        assert not offers or not newer(offers, than=software_version())
        async with running(bus, updater(offers)):
            assert await next_update(updates) == UpdateState("stable", True)
            assert await next_text(lines) == "No update available"

    asyncio.run(main())


def test_an_install_shows_how_it_goes() -> None:
    async def main() -> None:
        bus, sim = Bus(), updater(NEWER)
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        async with running(bus, sim):
            await next_update(updates)
            await next_text(lines)
            steps = [
                (Install(NEWER, InstallState.WAITING), f"Version {NEWER} waits for a safe moment"),
                (Install(NEWER, InstallState.DOWNLOADING), f"Downloading version {NEWER}"),
                (Install(NEWER, InstallState.INSTALLING, 0), f"Installing version {NEWER}: 0%"),
                (Install(NEWER, InstallState.INSTALLING, 42), f"Installing version {NEWER}: 42%"),
                (Install(NEWER, InstallState.RESTARTING), f"Restarting into version {NEWER}"),
            ]
            for install, text in steps:
                sim.become(UpdateState("stable", True, NEWER, install))
                assert (await next_update(updates)).install == install
                assert (await next_text(lines)).startswith(text)

    asyncio.run(main())


def test_the_same_state_again_tells_nothing() -> None:
    async def main() -> None:
        bus, sim = Bus(), updater(NEWER)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, sim):
            first = await next_update(updates)
            sim.become(first)
            sim.become(UpdateState("beta", True, NEWER))
            assert (await next_update(updates)).channel == "beta"

    asyncio.run(main())


def test_a_failed_install_stays_across_restarts_until_another_starts() -> None:
    async def main() -> None:
        bus, record = Bus(), SimUpdateRecord()
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        sim = updater(NEWER)
        async with running(bus, sim, record):
            await next_update(updates)
            assert await next_text(lines) == f"Version {NEWER} available"
            sim.become(UpdateState("stable", True, NEWER, FAILED))
            assert (await next_update(updates)).install == FAILED
            reason = "it did not start, so the robot went back"
            assert await next_text(lines) == f"Version {NEWER} did not install: {reason}"
            assert record.failed == FAILED
            sim.become(UpdateState("stable", False, NEWER))  # it forgot: the module did not
            assert await next_update(updates) == UpdateState("stable", False, NEWER, FAILED)
        assert record.failed == FAILED
        # The robot restarts: its updater knows of no install.
        sim = updater(NEWER)
        async with running(bus, sim, record):
            assert (await next_update(updates)).install == FAILED
            downloading = Install(NEWER, InstallState.DOWNLOADING)
            sim.become(UpdateState("stable", True, NEWER, downloading))
            assert (await next_update(updates)).install == downloading
            assert record.failed is None
            sim.become(UpdateState("stable", True))  # a success leaves no state
            assert (await next_update(updates)).install is None

    asyncio.run(main())


def test_an_install_is_kept_once_it_fails_or_starts_not_at_each_step() -> None:
    async def main() -> None:
        bus, record = Bus(), SimUpdateRecord()
        updates = bus.subscribe(UpdatesChanged)
        sim = updater(NEWER)
        downloading, installing = InstallState.DOWNLOADING, InstallState.INSTALLING
        steps = [Install(NEWER, downloading, 10), Install(NEWER, downloading, 90)]
        steps.append(Install(NEWER, installing, 50))
        async with running(bus, sim, record):
            await next_update(updates)
            for step in steps:
                sim.become(UpdateState("stable", True, NEWER, step))
                assert (await next_update(updates)).install == step
            assert record.saves == 0  # no failure was kept, so none to clear
            sim.become(UpdateState("stable", True, NEWER, FAILED))
            await next_update(updates)
            assert (record.saves, record.failed) == (1, FAILED)
            for step in steps:  # another install starts
                sim.become(UpdateState("stable", True, NEWER, step))
                assert (await next_update(updates)).install == step
            assert (record.saves, record.failed) == (2, None)

    asyncio.run(main())


@pytest.mark.parametrize("version", [software_version(), "0.0.1"])
def test_a_failure_of_a_version_the_robot_runs_is_gone(version: str) -> None:
    """It installed since: by hand, or by an install whose start the record could not
    keep."""

    async def main() -> None:
        bus, record = Bus(), SimUpdateRecord()
        record.failed = Install(version, InstallState.FAILED, None, InstallError.INSTALL_FAILED)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, updater(), record):
            assert (await next_update(updates)).install is None
        assert (record.saves, record.failed) == (1, None)

    asyncio.run(main())


def test_a_failure_that_cannot_be_kept_is_still_told(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        bus, sim = Bus(), updater(NEWER)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, sim, FailingRecord()):
            await next_update(updates)
            sim.become(UpdateState("stable", True, NEWER, FAILED))
            assert (await next_update(updates)).install == FAILED

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "cannot keep the robot's last failed install" in caplog.text


def test_an_update_required_shows_and_looks_for_one_at_once() -> None:
    async def main() -> None:
        bus, sim = Bus(), updater()
        lines = bus.subscribe(SettingOffered)
        async with running(bus, sim):
            assert await next_text(lines) == "No update available"
            bus.publish(CloudStatus(False, update_required=True))
            assert await next_text(lines) == "Update required. No update available"
            await waiting.until(lambda: sim.looks == 1, TIMEOUT)
            bus.publish(CloudStatus(True, update_required=True))  # still required
            sim.become(UpdateState("stable", True, NEWER))
            assert await next_text(lines) == f"Update required. Version {NEWER} available"
            assert sim.looks == 1
            bus.publish(CloudStatus(True))  # the cloud takes the robot's software again
            assert await next_text(lines) == f"Version {NEWER} available"
            assert sim.looks == 1

    asyncio.run(main())
