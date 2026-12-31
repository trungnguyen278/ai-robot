# SPDX-License-Identifier: MIT
"""The robot's updates: the ports' types, the simulated channels and updater, the record
of what the robot keeps, and the updates module (docs/decisions/0014-updates.md;
platform/protocols/cloud/README.md, Updates, Update notices, Update requests and Update
required; platform/protocols/updates/README.md)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import json
import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest
import virtual_time
import waiting
from buses import QUEUE
from examples import filled, unaccounted, update_state
from waiting import within

from ai_robot import software_version
from ai_robot.adapters import create_adapter
from ai_robot.adapters.files.update_record import FileUpdateRecord
from ai_robot.adapters.sim.clock import SimClock
from ai_robot.adapters.sim.updates import SimUpdateChannels, SimUpdater, SimUpdateRecord
from ai_robot.core.bus import Bus, Message, Subscription
from ai_robot.core.config import ConfigError, platform_dir
from ai_robot.core.data import read_json
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.core.releases import ChannelFile, Reader, Release, bucket, checked, choose
from ai_robot.messages import (
    BatteryReport,
    BindingChanged,
    CloudStatus,
    InteractionChanged,
    InteractionState,
    ResetStage,
    Resetting,
    SettingOffered,
    UpdateNoticed,
    UpdateRequested,
    UpdatesChanged,
)
from ai_robot.modules.updates import STATUS_SETTING, UpdatesModule
from ai_robot.ports import (
    BatteryStatus,
    FileUnread,
    Install,
    InstallError,
    InstallState,
    Kept,
    Origin,
    Refusal,
    UpdateAction,
    UpdateNotice,
    UpdateRequest,
    UpdateState,
    WaitingFor,
)
from ai_robot.ports.updates import (
    CHOICES,
    MAX_CHANNELS,
    MAX_VERSION,
    InstallFailed,
    WrongBundle,
)

TIMEOUT = 5.0
NEWER = "99.0.0"  # newer than the robot's software
BOTH = ("channel", "automatic")  # the choices a robot holds only as its defaults
AUTOMATIC = ("automatic",)
NEWEST = "99.1.0"
CHANNELS = ("stable", "beta")
ROBOT = RobotInfo(display_name="Robot", kind="robot", model="concept-v0")
WAITING, INSTALLING = InstallState.WAITING, InstallState.INSTALLING
DOWNLOADING = InstallState.DOWNLOADING
RESTARTING, FAILED = InstallState.RESTARTING, InstallState.FAILED
ROLLED_BACK = Install(NEWER, FAILED, error=InstallError.ROLLED_BACK)
CHARGING = BatteryReport(BatteryStatus(12.0, charging=True))
UNPLUGGED = BatteryReport(BatteryStatus(12.0, charging=False))
BUSY = InteractionChanged(InteractionState.LISTENING)
IDLE = InteractionChanged(InteractionState.IDLE)

M = TypeVar("M", bound=Message)


def release(version: str, **fields: Any) -> dict[str, Any]:
    """A release for the test robot, as a channel file lists it."""
    return {
        "kind": ROBOT.kind,
        "model": ROBOT.model,
        "version": version,
        "url": "https://updates.example/robot.raucb",
        "size": 1,
        "sha256": "0" * 64,
        **fields,
    }


def channels(*stable: dict[str, Any], beta: tuple[dict[str, Any], ...] = ()) -> SimUpdateChannels:
    return SimUpdateChannels(channels=CHANNELS, releases={"stable": stable, "beta": beta})


def updater(fails: str = "", steps: int = 10) -> SimUpdater:
    return SimUpdater(download_seconds=0, write_seconds=0, steps=steps, fails=fails)


# ---- the ports' types ----


@pytest.mark.parametrize(
    "fields",
    [
        {"version": "v1.0.0"},  # not SemVer's
        {"state": "lost"},  # not a state
        {"state": FAILED},  # a failure without its error
        {"error": InstallError.INSTALL_FAILED},  # an error without a failure
        {"error": "lost", "state": FAILED},  # not an error
        {"progress": 101},
        {"progress": -1},
        {"progress": 42.0},
        {"progress": True},
        # Of a state that it does not measure (Updates, progress, said so since 3.14).
        {"progress": 0, "state": WAITING},
        {"progress": 100, "state": RESTARTING},
        {"progress": 40, "state": FAILED, "error": InstallError.ROLLED_BACK},
        {"version": "1.0.0-" + "a" * (MAX_VERSION - 5)},  # SemVer's, but past the link's
        {"waiting_for": WaitingFor.IDLE},  # but it does not wait
        {"waiting_for": "lost", "state": WAITING},
    ],
)
def test_an_install_holds_only_what_the_link_can_say(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Install(**{"version": "1.0.0", "state": INSTALLING, **fields})


@pytest.mark.parametrize("stale_in", [-1.0, math.inf, math.nan])
def test_a_copy_goes_stale_in_seconds_from_now(stale_in: float) -> None:
    with pytest.raises(ValueError):
        ChannelFile("stable", (), stale_in)


def test_an_install_takes_the_protocols_codes() -> None:
    install = Install("1.0.0", "failed", error="rolled_back")  # type: ignore[arg-type]
    assert install.state is FAILED and install.error is InstallError.ROLLED_BACK
    assert Install("1.0.0", InstallState.DOWNLOADING, 100).progress == 100
    install = Install("1.0.0", "waiting", waiting_for="charger")  # type: ignore[arg-type]
    assert install.waiting_for is WaitingFor.CHARGER


MANY = ("stable", *(f"c{n}" for n in range(MAX_CHANNELS - 1)))  # as many as the link carries


@pytest.mark.parametrize(
    "fields",
    [
        {"channel": "Stable"},
        {"channel": ""},
        {"channel": "a" * 65},
        {"automatic": 1},
        {"available": "1.0"},
        {"available": "1.0.0-" + "a" * (MAX_VERSION - 5)},  # SemVer's, but past the link's
        {"channels": ("stable", "stable")},
        {"channels": ("stable", "Beta")},
        {"channels": ("beta",)},  # not the one it follows
        {"channels": (*MANY, "more")},
        {"defaults": ("automatic", "channel")},  # not in the order the robot names them
        {"defaults": ("channel", "channel")},
        {"defaults": ("time_zone",)},  # not a choice that it can hold as a default
    ],
)
def test_an_update_holds_only_what_the_link_can_say(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        UpdateState(**{"channel": "stable", "automatic": True, **fields})


def test_an_update_names_its_defaults_as_the_link_carries_them() -> None:
    root = json.loads((platform_dir() / "cloud" / "schema.json").read_text(encoding="utf-8"))
    names = root["$defs"]["update"]["properties"]["defaults"]
    assert names["uniqueItems"] and len(CHOICES) <= names["maxItems"]
    assert UpdateState("stable", True, defaults=["automatic"]).defaults == ("automatic",)  # type: ignore[arg-type]


def test_a_channel_is_a_code_of_up_to_64_characters() -> None:
    assert UpdateState("b" + "_" * 63, False).channel == "b" + "_" * 63


def test_the_channels_are_as_many_as_the_link_carries_at_most() -> None:
    root = json.loads((platform_dir() / "cloud" / "schema.json").read_text(encoding="utf-8"))
    assert root["$defs"]["update"]["properties"]["channels"]["maxItems"] == MAX_CHANNELS
    assert UpdateState("stable", True, channels=list(MANY)).channels == MANY  # type: ignore[arg-type]


def test_a_version_is_as_long_as_the_link_carries_at_most() -> None:
    for protocol in ("cloud", "updates"):
        path = platform_dir() / protocol / "schema.json"
        assert json.loads(path.read_text(encoding="utf-8"))["$defs"]["semver"]["maxLength"] == (
            MAX_VERSION
        )
    longest = "1.0.0-" + "a" * (MAX_VERSION - 6)
    state = UpdateState("stable", True, longest, Install(longest, WAITING))
    assert state.available == longest and state.install is not None
    # The simulated channels' releases are settings: the robot's build refuses a longer one.
    table: dict[str, Any] = {"adapter": "sim", "sim": {"channels": ["stable"], "releases": {}}}
    table["sim"]["releases"]["stable"] = [release(longest)]
    assert create_adapter("update_channels", table).channels == ("stable",)
    table["sim"]["releases"]["stable"] = [release(longest + "a")]
    with pytest.raises(ConfigError, match=r"ports\.update_channels.*releases of stable"):
        create_adapter("update_channels", table)


@pytest.mark.parametrize(
    "fields",
    [
        {"channel": "Stable"},
        {"automatic": 1},
        {"skipped": "1.0"},
        {"origin": Origin.OWN},  # of no install
        {"install": Install(NEWER, WAITING)},  # but chosen by no one
        {"install": ROLLED_BACK, "origin": Origin.OWN},  # a failure is no one's choice
        {"install": Install(NEWER, WAITING), "origin": "lost"},
        {"cut": "1.0"},
        {"cut": ["1.0.0"]},
    ],
)
def test_what_is_kept_is_only_what_the_robot_can_use(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Kept(**fields)


# ---- the update channels' examples ----

# What each example's file offers a concept-v0 robot, by its software, as its notes say
# (platform/protocols/updates/examples/).
EXAMPLES = {
    "stable.json": [("0.4.1", "0.6.3"), ("0.6.3", "0.8.0"), ("0.8.0", None)],
    "beta.json": [("0.8.0", "0.9.0-beta.2"), ("0.9.0-beta.2", None)],
}


def test_every_update_channel_example_is_replayed() -> None:
    test = "test_updates.py::test_the_robot_reads_the_examples_files_as_their_notes_say"
    assert unaccounted("updates", dict.fromkeys(EXAMPLES, test), {}) == []


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_robot_reads_the_examples_files_as_their_notes_say(name: str) -> None:
    path = platform_dir() / "updates" / "examples" / name
    steps = json.loads(path.read_text(encoding="utf-8"))["messages"]
    messages = [step["message"] for step in steps if step.get("from") == "publisher"]
    assert messages
    for message in messages:  # as the robot gets it over HTTPS
        data = read_json(json.dumps(message).encode())
        file = checked(data, message["channel"])
        for software, offered in EXAMPLES[name]:
            reader = Reader("", file.channel, "robot", "concept-v0", software)
            release = choose(file, reader, phased=False)
            assert (None if release is None else release.version) == offered, software


@pytest.mark.parametrize("size", ["1000", "1000.0", "1e3"])
def test_a_size_is_a_whole_number_however_json_writes_it(size: str) -> None:
    text = json.dumps({"channel": "stable", "releases": [release(NEWER, size=0)]})
    data = read_json(text.replace('"size": 0', f'"size": {size}').encode())
    (listed,) = checked(data, "stable").releases
    assert (listed.size, type(listed.size)) == (1000, int)


# ---- the simulated channels and updater ----


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ({"channels": [], "releases": {}}, "channels"),
        ({"channels": "stable", "releases": {}}, "channels"),
        ({"channels": ["Stable"], "releases": {}}, "channels"),
        ({"channels": ["stable", "stable"], "releases": {}}, "channels"),
        ({"channels": ["stable"], "releases": {"beta": []}}, "cannot follow"),
        ({"channels": ["stable"], "releases": {"stable": [release("1.0")]}}, "releases of stable"),
        ({"channels": ["stable"], "releases": {"stable": [{"version": NEWER}]}}, "stable"),
    ],
)
def test_the_simulated_channels_hold_only_what_a_channel_file_can(
    settings: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        SimUpdateChannels(**settings)


def test_the_simulated_channels_read_what_they_publish() -> None:
    async def main() -> None:
        files = channels(release(NEWER), beta=(release(NEWEST, rollout_percent=5),))
        stable = await files.read("stable")
        assert stable is not None and [r.version for r in stable.releases] == [NEWER]
        beta = await files.read("beta")
        assert beta is not None and beta.releases[0].rollout_percent == 5
        files.publish("stable", [])
        assert await files.read("stable") == ChannelFile("stable", ())
        files.unreadable.add("stable")
        with pytest.raises(FileUnread):
            await files.read("stable")
        files.unreadable.clear()
        files.refused.add("stable")
        assert await files.read("stable") is None
        assert files.reads == ["stable", "beta", "stable", "stable", "stable"]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ({"download_seconds": -1.0}, "download_seconds"),
        ({"download_seconds": float("inf")}, "download_seconds"),
        ({"write_seconds": float("nan")}, "write_seconds"),
        ({"steps": 0}, "steps"),
        ({"steps": 101}, "steps"),
        ({"steps": 2.0}, "steps"),
        ({"steps": True}, "steps"),
        ({"fails": "rolled_back"}, "rolled_back"),
        ({"fails": "lost"}, "lost"),
    ],
)
def test_the_simulated_updater_fails_only_as_an_install_can(
    settings: dict[str, Any], match: str
) -> None:
    fields = {"download_seconds": 0.0, "write_seconds": 0.0, "steps": 10, "fails": ""}
    with pytest.raises(ValueError, match=match):
        SimUpdater(**{**fields, **settings})


# ---- the record of what the robot keeps ----

KEPT = [
    Kept(),
    Kept("beta", False, "1.2.3"),
    Kept(install=Install(NEWER, WAITING), origin=Origin.OWNER),
    Kept(install=ROLLED_BACK),
    Kept(install=Install(NEWER, FAILED, None, InstallError.DOWNLOAD_FAILED)),
    Kept(holding=False, software="1.2.3"),
    Kept(holding_since=1766361600.25),
    Kept(install=Install(NEWER, WAITING), origin=Origin.OWN, cut=NEWER),
    Kept("stable", True, None, Install(NEWER, INSTALLING), Origin.REQUIRED),
]


def test_what_the_robot_keeps_survives_a_restart(tmp_path: Path) -> None:
    async def main() -> None:
        path = tmp_path / "state" / "update.json"
        for kept in KEPT:
            await FileUpdateRecord(path=str(path)).save(kept)
            assert await FileUpdateRecord(path=str(path)).load() == kept
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "channel": "stable",
            "automatic": True,
            "skipped": None,
            "install": {"version": NEWER, "state": "installing"},
            "origin": "required",
            "holding": True,
            "holding_since": None,
            "software": None,
            "cut": None,
        }

    asyncio.run(main())


def test_the_record_keeps_no_progress(tmp_path: Path) -> None:
    """Only the cloud needs how far an install is: the record keeps an install under way
    without it."""

    async def main() -> None:
        path = tmp_path / "update.json"
        downloads = Install(NEWER, DOWNLOADING, 40)
        await FileUpdateRecord(path=str(path)).save(Kept(install=downloads, origin=Origin.OWN))
        said = json.loads(path.read_text(encoding="utf-8"))["install"]
        assert said == {"version": NEWER, "state": "downloading"}
        kept = await FileUpdateRecord(path=str(path)).load()
        assert kept == Kept(install=Install(NEWER, DOWNLOADING), origin=Origin.OWN)

    asyncio.run(main())


def test_no_record_is_nothing_kept(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="ai_robot"):
        assert asyncio.run(FileUpdateRecord(path=str(tmp_path / "none.json")).load()) == Kept()
    assert not [r for r in caplog.records if r.name.startswith("ai_robot")]  # nothing to say


DEEP = 100_000  # levels of nesting, far past what json.loads takes before RecursionError
NOTHING = {"channel": None, "automatic": None, "skipped": None, "install": None, "origin": None}
WAITS = {"version": NEWER, "state": "waiting"}


def nothing_but(**fields: Any) -> str:
    return json.dumps({**NOTHING, **fields})


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        "null",
        json.dumps({"channel": None}),
        json.dumps({name: None for name in NOTHING if name != "origin"}),  # not the robot's
        nothing_but(channel="Stable"),
        nothing_but(automatic=1),
        nothing_but(skipped="1.0"),
        nothing_but(skipped=["1.0.0"]),  # as a later software might keep several
        nothing_but(skipped={}),
        nothing_but(install={**WAITS, "version": ["1.0.0"]}, origin="own"),
        nothing_but(origin="own"),  # of no install
        nothing_but(install=WAITS),  # chosen by no one
        nothing_but(install=[NEWER, "waiting"], origin="own"),
        nothing_but(install={**WAITS, "version": 1}, origin="own"),
        nothing_but(install={**WAITS, "state": "lost"}, origin="own"),
        nothing_but(install=WAITS, origin="lost"),
        nothing_but(holding="yes"),
        nothing_but(holding=True, holding_since=-1),
        nothing_but(holding=True, holding_since=True),
        nothing_but(holding=True, holding_since="2026-12-22"),
        nothing_but(holding=True, holding_since=1e400),  # past a double: infinite
        nothing_but(holding=False, holding_since=1.0),  # a hold that ended has no start
        nothing_but(software="1.0"),
        nothing_but(cut="1.0"),
        pytest.param("[" * DEEP + "]" * DEEP, id="deep"),
        pytest.param('{"channel": null, "x": ' * DEEP, id="deep-open"),
    ],
)
def test_a_record_that_cannot_be_read_is_nothing_kept(
    tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "update.json"
    path.write_bytes(text.encode())
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileUpdateRecord(path=str(path)).load()) == Kept()
    assert "what the robot keeps of its updates" in caplog.text


@pytest.mark.parametrize(
    ("fields", "kept"),
    [
        ({}, Kept(holding=False)),  # by a release that holds nothing: its hold has ended
        ({"more": 1}, Kept(holding=False)),  # by a later release
        (
            {"install": {**WAITS, "eta": 60}, "origin": "own", "holding": True, "more": [1]},
            Kept(install=Install(NEWER, WAITING), origin=Origin.OWN),
        ),
        (  # by a release before the cloud link 3.13, which kept a failure's progress
            {
                "channel": "beta",
                "automatic": False,
                "skipped": "1.2.3",
                "install": {
                    "version": NEWER,
                    "state": "failed",
                    "progress": 40,
                    "error": "rolled_back",
                },
                "holding": True,
            },
            Kept("beta", False, "1.2.3", ROLLED_BACK),
        ),
    ],
)
def test_a_record_of_another_release_is_read_past_what_it_does_not_know(
    tmp_path: Path, fields: dict[str, Any], kept: Kept
) -> None:
    """The release before reads what this one keeps, and this one what a later one keeps,
    since a fallback runs the release before on the same file (ADR-0025, decision 5)."""
    path = tmp_path / "update.json"
    path.write_bytes(nothing_but(**fields).encode())
    assert asyncio.run(FileUpdateRecord(path=str(path)).load()) == kept


def test_a_folder_in_the_records_place_is_nothing_kept(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "update.json"
    path.mkdir()
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileUpdateRecord(path=str(path)).load()) == Kept()
    assert "what the robot keeps of its updates" in caplog.text


def test_a_record_needs_a_path() -> None:
    with pytest.raises(ValueError, match="path"):
        FileUpdateRecord(path="")


# ---- the module ----


def heard(*fields: Any, **named: Any) -> Kept:
    """What a robot keeps once it has read a cloud's hello, which ended its hold on its own
    installs, on the version that it runs."""
    return Kept(*fields, **{"holding": False, "software": software_version(), **named})


def heard_record() -> SimUpdateRecord:
    record = SimUpdateRecord()
    record.kept = heard()
    return record


class FailingRecord(SimUpdateRecord):
    full = True

    async def save(self, kept: Kept) -> None:
        if self.full:
            raise OSError("the disk is full")
        await super().save(kept)


class BrokenChannels(SimUpdateChannels):
    async def read(self, channel: str) -> ChannelFile | None:
        self.reads.append(channel)
        raise RuntimeError("the network is down")


def module_for(
    bus: Bus,
    files: SimUpdateChannels,
    sim: SimUpdater | None = None,
    record: SimUpdateRecord | None = None,
    clock: SimClock | None = None,
    **settings: Any,
) -> UpdatesModule:
    ports = {
        "update_channels": files,
        "updater": sim or updater(),
        "update_record": record or heard_record(),
        "clock": clock or SimClock(synchronized=True),
    }
    ctx = ModuleContext(
        name="updates",
        bus=bus,
        ports=ports,  # type: ignore[arg-type]
        robot=ROBOT,
        log=logging.getLogger("test"),
    )
    settings = {
        "channel": "stable",
        "automatic": True,
        "check_period": 3600.0,
        "reread_first": 3600.0,
        "reread_max": 3600.0,
        "defaults_hold": 3600.0,
        **settings,
    }
    return UpdatesModule(ctx, **settings)


@contextlib.asynccontextmanager
async def running(
    bus: Bus,
    files: SimUpdateChannels,
    sim: SimUpdater | None = None,
    record: SimUpdateRecord | None = None,
    clock: SimClock | None = None,
    **settings: Any,
) -> AsyncIterator[UpdatesModule]:
    module = module_for(bus, files, sim, record, clock, **settings)
    await module.start()
    task = asyncio.create_task(module.run())
    try:
        yield module
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await module.stop()


async def settled(module: UpdatesModule, condition: Callable[[], object]) -> None:
    """Return once ``condition()`` is true, and the robot has done with what it does of a
    change: it says one before it saves it."""
    await waiting.until(lambda: condition() and not module._lock.locked(), TIMEOUT)


async def until(module: UpdatesModule, check: Callable[[UpdateState], bool]) -> UpdateState:
    """The robot's update, once ``check`` holds of it, and is kept."""
    await settled(module, lambda: module.update is not None and check(module.update))
    assert module.update is not None
    return module.update


async def read(module: UpdatesModule) -> UpdateState:
    """The robot's update, once it has read its channel's file."""
    await waiting.until(lambda: module.file is not None, TIMEOUT)
    assert module.update is not None
    return module.update


async def drained(subscription: Subscription[M]) -> list[M]:
    messages = []
    while subscription.pending:
        messages.append(await subscription.get())
    return messages


async def texts(lines: Subscription[SettingOffered]) -> list[str]:
    """The lines that the robot showed about its updates since the last look."""
    offered = await drained(lines)
    return [str(o.setting.value) for o in offered if o.setting.name == STATUS_SETTING]


IDS = itertools.count()


async def ask(
    module: UpdatesModule, answers: Subscription[UpdatesChanged], action: str, **fields: Any
) -> UpdatesChanged:
    """Ask what its owner would, and return the robot's answer, once it has kept what the
    request changed: it answers before it saves."""
    request = UpdateRequest(str(next(IDS)), UpdateAction(action), **fields)
    module.bus.publish(UpdateRequested(request))
    async with asyncio.timeout(TIMEOUT):
        while True:
            message = await answers.get()
            if message.answers == request.id:
                async with module._lock:  # which the robot holds until it has saved it
                    return message


async def busy(bus: Bus, module: UpdatesModule) -> None:
    bus.publish(BUSY)
    await settled(module, lambda: not module.idle)


def test_the_cloud_hears_the_updates_once_the_module_has_started() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        async with running(bus, channels(release(NEWER)), automatic=False) as module:
            assert updates.pending  # before any module runs: in the first hello
            first = (await updates.get()).update
            assert first == UpdateState("stable", False, None, None, CHANNELS, BOTH)
            assert await read(module) == UpdateState("stable", False, NEWER, None, CHANNELS, BOTH)
            assert await texts(lines) == ["No update available", f"Version {NEWER} available"]

    asyncio.run(main())


@pytest.mark.parametrize(
    "offers",
    [
        [],
        [release("0.0.1")],
        [release(software_version())],
        [release(NEWER, kind="other")],
        [release(NEWER, model="other")],
        [release(NEWER, **{"from": NEWER})],  # not over the robot's software
    ],
)
def test_only_a_release_for_the_robot_is_available(offers: list[dict[str, Any]]) -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater()
        lines = bus.subscribe(SettingOffered)
        async with running(bus, channels(*offers), sim) as module:
            assert await read(module) == UpdateState("stable", True, None, None, CHANNELS, BOTH)
            assert await texts(lines) == ["No update available"]
        assert sim.downloads == []

    asyncio.run(main())


def test_the_highest_release_is_available_whatever_its_place_and_phase() -> None:
    async def main() -> None:
        offers = [release(NEWER), release(NEWEST, rollout_percent=0), release("99.0.5")]
        async with running(Bus(QUEUE), channels(*offers), automatic=False) as module:
            assert (await read(module)).available == NEWEST

    asyncio.run(main())


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ({"channel": "nightly"}, "channel"),
        ({"automatic": 1}, "automatic"),
        ({"check_period": 0.0}, "check_period"),
        ({"reread_first": 0.0}, "reread_first"),
        ({"reread_max": float("inf")}, "reread_max"),
        ({"reread_first": 2.0, "reread_max": 1.0}, "reread_max must not be below reread_first"),
    ],
)
def test_the_module_takes_only_settings_it_can_follow(settings: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        module_for(Bus(QUEUE), channels(), **settings)


def test_the_robot_installs_by_itself_once_idle_on_its_charger() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        updates = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)
            assert record.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWN)
            await busy(bus, module)
            assert module.update.install.waiting_for is WaitingFor.IDLE  # the first it lacks
            bus.publish(CHARGING)
            await settled(module, lambda: module.charging)
            assert module.update.install.waiting_for is WaitingFor.IDLE
            assert sim.downloads == []
            bus.publish(IDLE)
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER]
        assert sim.restarts == 1
        installs = [m.update.install for m in await drained(updates)]
        for state in (DOWNLOADING, INSTALLING):  # each from 0, once each step
            progress = [i.progress for i in installs if i is not None and i.state is state]
            assert progress == list(range(0, 101, 10))
        # Kept as each state starts, not at each step: queued, downloading, installing,
        # restarting.
        assert record.saves == 4
        assert record.kept == heard(install=Install(NEWER, RESTARTING), origin=Origin.OWN)
        shown = await texts(lines)
        for line in [
            f"Version {NEWER} will install once the robot is on its charger",
            f"Version {NEWER} will install once the robot is idle",
            f"Downloading version {NEWER}: 0%",
            f"Downloading version {NEWER}: 100%",
            f"Installing version {NEWER}: 0%",
            f"Installing version {NEWER}: 100%",
            f"Restarting into version {NEWER}",
        ]:
            assert line in shown

    asyncio.run(main())


def test_an_install_reads_the_file_again_before_it_starts() -> None:
    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater(), channels(release(NEWER))
        async with running(bus, files, sim) as module:
            await read(module)
            await busy(bus, module)
            bus.publish(CHARGING)
            await settled(module, lambda: module.charging)
            files.publish("stable", [])  # the publisher withdrew it
            bus.publish(IDLE)
            await until(module, lambda u: u.available is None)
            assert module.update.install is None
            assert files.reads == ["stable", "stable"]
        assert sim.downloads == []

    asyncio.run(main())


def test_the_owners_install_keeps_its_version_when_a_newer_one_comes() -> None:
    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater(), channels(release(NEWER))
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, files, sim, automatic=False) as module:
            await read(module)
            await busy(bus, module)
            await ask(module, answers, "install", version=NEWER)
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(IDLE)  # it reads the file again before it starts
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
            assert module.update is not None and module.update.available == NEWEST
        assert [r.version for r in sim.downloads] == [NEWER]

    asyncio.run(main())


def test_automatic_off_installs_nothing_by_itself() -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater()
        async with running(bus, channels(release(NEWER)), sim, automatic=False) as module:
            bus.publish(CHARGING)
            await settled(module, lambda: module.charging)
            assert (await read(module)).install is None
        assert sim.downloads == []

    asyncio.run(main())


def test_a_phase_takes_in_only_the_robots_in_it() -> None:
    inside = next(f"robot-{n}" for n in itertools.count() if bucket(f"robot-{n}", NEWER) < 50)
    outside = next(f"robot-{n}" for n in itertools.count() if bucket(f"robot-{n}", NEWER) >= 50)

    async def main() -> None:
        bus = Bus(QUEUE)
        files = channels(release(NEWER, rollout_percent=50))
        async with running(bus, files) as module:
            update = await read(module)  # it does not know its identifier yet
            assert (update.available, update.install) == (NEWER, None)
            bus.publish(BindingChanged(outside, True))
            await settled(module, lambda: module.robot_id == outside)
            assert module.update.install is None
            bus.publish(BindingChanged(None, True))  # its identity did not open: no phase
            await settled(module, lambda: module.robot_id == "")
            assert module.update.install is None
            bus.publish(BindingChanged(inside, True))
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)

    asyncio.run(main())


def test_the_owner_installs_what_is_available_once_the_robot_is_idle() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER, rollout_percent=0))  # in no robot's phase
        async with running(bus, files, sim, record) as module:
            assert (await read(module)).install is None
            await busy(bus, module)
            answer = await ask(module, answers, "install", version=NEWER)
            assert answer.refused is None
            assert answer.update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWNER)
            bus.publish(IDLE)  # not on its charger: its owner asked
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("offers", "version"),
    [
        ([release(NEWER)], NEWEST),  # not in the file
        ([release(NEWER), release(NEWEST)], NEWER),  # not the one it offers
        ([release(NEWER, model="other")], NEWER),  # not for this robot
        (None, NEWER),  # the robot cannot read its channel's file
    ],
)
def test_the_owner_installs_only_what_is_available(
    offers: list[dict[str, Any]] | None, version: str
) -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        files = channels(*(offers or []))
        if offers is None:
            files.unreadable.add("stable")
        async with running(bus, files, automatic=False) as module:
            await waiting.until(lambda: files.reads, TIMEOUT)
            before = module.update
            answer = await ask(module, answers, "install", version=version)
            assert answer.refused is Refusal.UPDATE_UNAVAILABLE
            assert answer.update == before

    asyncio.run(main())


def test_an_install_under_way_is_neither_replaced_nor_cancelled() -> None:
    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater(), channels(release(NEWER))
        answers = bus.subscribe(UpdatesChanged)
        sim.hold.clear()
        async with running(bus, files, sim, automatic=False) as module:
            await read(module)
            await ask(module, answers, "install", version=NEWER)
            await until(module, lambda u: u.install is not None and u.install.progress == 100)
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, lambda u: u.available == NEWEST)
            for action, version, refused in [
                ("install", NEWEST, Refusal.UPDATE_IN_PROGRESS),
                ("cancel", NEWER, Refusal.UPDATE_IN_PROGRESS),
                ("install", NEWER, None),  # it installs it already
                ("cancel", NEWEST, None),  # it does not install it
            ]:
                answer = await ask(module, answers, action, version=version)
                assert answer.refused is refused
                assert answer.update.install == Install(NEWER, INSTALLING, 100)
            sim.hold.set()
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER]

    asyncio.run(main())


def test_asking_for_what_the_robot_chose_makes_it_the_owners() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await until(module, lambda u: u.install is not None)  # it waits for its charger
            await busy(bus, module)
            answer = await ask(module, answers, "install", version=NEWER)
            assert answer.update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept.origin is Origin.OWNER
            bus.publish(IDLE)
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)

    asyncio.run(main())


def test_a_cancel_skips_that_version_until_a_newer_one() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER))
        async with running(bus, files, sim, record) as module:
            await busy(bus, module)
            await until(module, lambda u: u.install is not None)
            answer = await ask(module, answers, "cancel", version=NEWER)
            assert (answer.refused, answer.update.install) == (None, None)
            assert answer.update.available == NEWER
            assert record.kept == heard(skipped=NEWER)
            # Its owner asks for it after all, then cancels it again.
            answer = await ask(module, answers, "install", version=NEWER)
            assert answer.update.install is not None and record.kept.skipped is None
            answer = await ask(module, answers, "cancel", version=NEWER)
            assert answer.update.install is None and record.kept.skipped == NEWER
            bus.publish(CHARGING)
            bus.publish(IDLE)
            await settled(module, lambda: module.idle and module.charging)
            assert module.update.install is None
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWEST]
        assert record.kept.skipped == NEWER

    asyncio.run(main())


def test_a_cancel_of_a_failed_install_or_none_changes_nothing() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        record.kept = heard(install=ROLLED_BACK)
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), record=record) as module:
            before = await read(module)
            for version in [NEWER, NEWEST]:
                answer = await ask(module, answers, "cancel", version=version)
                assert (answer.refused, answer.update) == (None, before)
            assert record.kept == heard(install=ROLLED_BACK)

    asyncio.run(main())


def test_configure_moves_the_robot_to_another_channel() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), beta=(release(NEWEST),))
        async with running(bus, files, record=record, automatic=False) as module:
            await read(module)
            answer = await ask(module, answers, "configure", channel="beta")
            # What the old channel offers is not available on the new one.
            assert answer.update == UpdateState("beta", False, None, None, CHANNELS, AUTOMATIC)
            assert (await until(module, lambda u: u.available is not None)).available == NEWEST
            assert files.reads[-1] == "beta"
            assert record.kept == heard(channel="beta")
            reads = len(files.reads)
            answer = await ask(module, answers, "configure", channel="beta", automatic=True)
            waits = Install(NEWEST, WAITING, waiting_for=WaitingFor.CHARGER)
            assert answer.update == UpdateState("beta", True, NEWEST, waits, CHANNELS)
            assert len(files.reads) == reads  # the same channel: nothing to read

    asyncio.run(main())


class BrokenBeta(SimUpdateChannels):
    async def read(self, channel: str) -> ChannelFile | None:
        if channel == "beta":
            self.reads.append(channel)
            raise RuntimeError("the network is down")
        return await super().read(channel)


@pytest.mark.parametrize(
    ("files", "beta", "installed"),
    [
        (BrokenBeta, (release(NEWER),), []),  # until it reads the new channel's file
        (SimUpdateChannels, (), []),  # which no longer passes it
        (SimUpdateChannels, (release(NEWER),), [NEWER]),  # which still does
    ],
)
def test_an_install_that_waits_starts_only_once_the_new_channel_passes_it(
    files: type[SimUpdateChannels], beta: tuple[dict[str, Any], ...], installed: list[str]
) -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        offers = files(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": beta})
        async with running(bus, offers, sim, record, automatic=False) as module:
            await read(module)
            await busy(bus, module)
            await ask(module, answers, "install", version=NEWER)
            answer = await ask(module, answers, "configure", channel="beta")
            waits = Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert answer.update == UpdateState("beta", False, None, waits, CHANNELS, AUTOMATIC)
            await waiting.until(lambda: offers.reads[-1] == "beta", TIMEOUT)
            if files is SimUpdateChannels:
                await read(module)
            bus.publish(IDLE)
            if installed:
                await until(
                    module, lambda u: u.install is not None and u.install.state is RESTARTING
                )
            else:
                await settled(module, lambda: module.idle)
                await asyncio.sleep(0.05)  # the time an install would take to start
                assert offers.reads.count("beta") == 1  # nor does it read it again to try
        assert [r.version for r in sim.downloads] == installed

    asyncio.run(main())


class Gated(SimUpdateChannels):
    """A host whose answers wait until the test opens its gate."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gate = asyncio.Event()
        self.gate.set()

    async def read(self, channel: str) -> ChannelFile | None:
        file = await super().read(channel)
        await self.gate.wait()
        return file


def test_an_install_starts_only_if_the_robot_is_still_free_once_it_read_the_file() -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater()
        files = Gated(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        async with running(bus, files, sim) as module:
            await until(module, lambda u: u.install is not None)  # it waits for the charger
            files.gate.clear()
            reads = len(files.reads)
            bus.publish(CHARGING)
            await waiting.until(lambda: len(files.reads) == reads + 1, TIMEOUT)
            await busy(bus, module)  # while it reads the file again, before it installs
            files.gate.set()
            await asyncio.sleep(0.05)  # the time an install would take to start
            assert module.update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
        assert sim.downloads == []

    asyncio.run(main())


@pytest.mark.parametrize("reading", ["install", "notice"])
def test_a_file_read_for_the_channel_that_the_robot_left_is_not_taken(reading: str) -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater()
        answers = bus.subscribe(UpdatesChanged)
        files = Gated(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        files.unreadable.add("beta")
        async with running(bus, files, sim, automatic=False) as module:
            await read(module)
            await busy(bus, module)
            if reading == "install":  # it reads the file again before it installs
                await ask(module, answers, "install", version=NEWER)
                files.gate.clear()
                reads = len(files.reads)
                bus.publish(IDLE)
            else:
                files.gate.clear()
                reads = len(files.reads)
                files.publish("stable", [release(NEWER), release(NEWEST)])
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.reads) == reads + 1, TIMEOUT)
            await ask(module, answers, "configure", channel="beta")
            await waiting.until(lambda: len(files.reads) == reads + 2, TIMEOUT)
            files.gate.set()
            await asyncio.sleep(0.05)  # the time the reads take to end, and an install to start
            assert module.file is None and module.update.available is None
        assert sim.downloads == []

    asyncio.run(main())


def next_answers_at_once(files: Gated) -> asyncio.Event:
    """Let the answers to the reads that begin from now on come at once, past the one that
    waits: its gate, which the test opens."""
    held, files.gate = files.gate, asyncio.Event()
    files.gate.set()
    return held


@pytest.mark.parametrize("reading", ["check", "install"])
def test_an_older_answer_that_comes_last_is_not_taken(reading: str) -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater()
        files = Gated(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        if reading == "check":
            files.gate.clear()
        async with running(bus, files, sim) as module:
            if reading == "install":  # it reads the file again before it installs
                await until(module, lambda u: u.install is not None)
                files.gate.clear()
                reads = len(files.reads)
                bus.publish(CHARGING)
                await waiting.until(lambda: len(files.reads) == reads + 1, TIMEOUT)
            await waiting.until(lambda: files.reads, TIMEOUT)
            older = next_answers_at_once(files)
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, lambda u: u.available == NEWEST)
            older.set()
            if reading == "check":
                await asyncio.sleep(0.05)  # the time the older answer would take to be taken
                assert module.update.available == NEWEST
            else:
                await waiting.until(lambda: sim.downloads, TIMEOUT)
                assert [r.version for r in sim.downloads] == [NEWEST]

    virtual_time.run(main())


def test_a_file_whose_last_read_failed_is_read_again_though_an_older_answer_comes() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = Gated(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        files.gate.clear()
        async with running(bus, files, automatic=False, reread_first=0.1) as module:
            await waiting.until(lambda: files.reads, TIMEOUT)
            older = next_answers_at_once(files)
            files.unreadable.add("stable")
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.reads) == 2, TIMEOUT)
            older.set()
            assert (await read(module)).available == NEWER
            files.unreadable.clear()
            files.publish("stable", [release(NEWER), release(NEWEST)])
            await until(module, lambda u: u.available == NEWEST)

    virtual_time.run(main())


def test_an_unknown_channel_changes_nothing() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), record=record) as module:
            before = await read(module)
            answer = await ask(module, answers, "configure", channel="nightly", automatic=False)
            assert (answer.refused, answer.update) == (Refusal.UNKNOWN_CHANNEL, before)
            assert record.kept.automatic is None

    asyncio.run(main())


def test_turning_automatic_off_drops_only_what_the_robot_chose() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER))
        async with running(bus, files, record=record) as module:
            await busy(bus, module)
            await until(module, lambda u: u.install is not None)
            answer = await ask(module, answers, "configure", automatic=False)
            assert (answer.update.automatic, answer.update.install) == (False, None)
            assert record.kept == heard(automatic=False)
            await ask(module, answers, "install", version=NEWER)
            answer = await ask(module, answers, "configure", automatic=True)
            answer = await ask(module, answers, "configure", automatic=False)
            assert answer.update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept.origin is Origin.OWNER

    asyncio.run(main())


def test_a_notice_of_a_version_it_does_not_know_makes_the_robot_read() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = channels(release(NEWER))
        async with running(bus, files, automatic=False) as module:
            await read(module)
            files.publish("stable", [release(NEWER), release(NEWEST)])
            for channel, version in [
                ("beta", NEWEST),  # not its channel
                ("stable", NEWER),  # a version it knows
                ("stable", software_version()),  # not newer than its software
                ("stable", NEWEST),
            ]:
                bus.publish(UpdateNoticed(UpdateNotice(channel, version)))
            await until(module, lambda u: u.available == NEWEST)
            assert files.reads == ["stable", "stable"]

    asyncio.run(main())


class Cached(SimUpdateChannels):
    """A host behind a cache, which serves the copy that it holds until it goes stale."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.held: dict[str, ChannelFile] = {}

    async def read(self, channel: str) -> ChannelFile | None:
        file = await super().read(channel)
        if file is not None and channel in self.held:
            return dataclasses.replace(file, releases=self.held.pop(channel).releases)
        return file


@pytest.mark.parametrize("stale_in", [0.0, 0.05, None])
def test_a_notice_reads_once_more_once_the_copy_read_goes_stale(
    stale_in: float | None, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = Cached(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        files.stale_in = stale_in
        async with running(bus, files, automatic=False) as module:
            await read(module)
            files.held["stable"] = files.files["stable"]  # the cache's copy, from before
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            if stale_in is None:  # nothing said when it goes stale: the next check reads it
                await waiting.until(lambda: len(files.reads) == 2, TIMEOUT)
                await asyncio.sleep(0.1)
                assert module.update.available == NEWER
            else:
                await until(module, lambda u: u.available == NEWEST)
            assert files.reads == ["stable"] * (2 if stale_in is None else 3)

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert not caplog.records  # nor did the read that came of the notice fail


@pytest.mark.parametrize("heard", ["notice", "move"])
def test_a_stale_copy_is_read_again_only_if_nothing_else_was(heard: str) -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        files = Cached(channels=CHANNELS, releases={"stable": (release(NEWER),), "beta": ()})
        files.stale_in = 0.5  # long past what the robot takes to hear the rest
        async with running(bus, files, automatic=False) as module:
            await read(module)
            files.held["stable"] = files.files["stable"]
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.reads) == 2, TIMEOUT)
            if heard == "notice":  # another notice reads the file, which lists it now
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
                await until(module, lambda u: u.available == NEWEST)
                expected = ["stable"] * 3
            else:  # its owner moves it to another channel, which it reads
                await ask(module, answers, "configure", channel="beta")
                await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)
                expected = ["stable", "stable", "beta"]
            await asyncio.sleep(0.6)  # past the time the copy went stale
            assert files.reads == expected

    virtual_time.run(main())


def test_an_update_required_installs_whatever_the_switch_phase_or_cancel() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        record.kept = heard(automatic=False, skipped=NEWER)
        answers = bus.subscribe(UpdatesChanged)
        lines = bus.subscribe(SettingOffered)
        files = channels(release(NEWER, rollout_percent=0))
        async with running(bus, files, sim, record) as module:
            assert (await read(module)).install is None
            bus.publish(CloudStatus(False, update_required=True))
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)
            assert files.reads == ["stable", "stable"]  # it looked at once
            assert record.kept == heard(None, False, None, Install(NEWER, WAITING), Origin.REQUIRED)
            answer = await ask(module, answers, "cancel", version=NEWER)
            assert (answer.refused, answer.update.install) == (None, update.install)
            assert record.kept == heard(None, False, None, Install(NEWER, WAITING), Origin.REQUIRED)
            bus.publish(CloudStatus(True, update_required=True))  # still required
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
            assert files.reads == ["stable", "stable"]  # not again before it installs
            shown = await texts(lines)
            assert (
                "Update required. Version 99.0.0 will install once the robot is on its charger"
                in (shown)
            )
            assert shown[-1] == f"Update required. Restarting into version {NEWER}"
        assert [r.version for r in sim.downloads] == [NEWER]

    asyncio.run(main())


@pytest.mark.parametrize("automatic", [True, False])
def test_a_lifted_requirement_leaves_what_waits_to_the_switch(automatic: bool) -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        lines = bus.subscribe(SettingOffered)
        files = channels(release(NEWER))
        async with running(bus, files, record=record, automatic=automatic) as module:
            await read(module)
            bus.publish(CloudStatus(False, update_required=True))
            await waiting.until(lambda: record.kept.origin is Origin.REQUIRED, TIMEOUT)
            bus.publish(CloudStatus(False))  # offline: what it last heard still holds
            bus.publish(CloudStatus(True))  # the cloud takes the robot's software again
            await waiting.until(lambda: record.kept.origin is not Origin.REQUIRED, TIMEOUT)
            if automatic:
                assert record.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWN)
            else:
                assert record.kept == heard() and module.update.install is None
            assert not (await texts(lines))[-1].startswith("Update required")

    asyncio.run(main())


def test_a_failure_that_would_happen_again_waits_for_a_newer_version() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater("invalid_update"), heard_record()
        lines = bus.subscribe(SettingOffered)
        files = channels(release(NEWER))
        async with running(bus, files, sim, record, check_period=0.01) as module:
            bus.publish(CHARGING)
            update = await until(module, lambda u: u.install is not None and u.install.error)
            failed = Install(NEWER, FAILED, None, InstallError.INVALID_UPDATE)
            assert update.install == failed and record.kept == heard(install=failed)
            reads = len(files.reads)
            await waiting.until(lambda: len(files.reads) > reads + 3, TIMEOUT)
            assert len(sim.downloads) == 1  # it checked again, and did not retry
            assert f"Version {NEWER} did not install: it is not a valid update" in (
                await texts(lines)
            )
            sim.fails = None
            files.publish("stable", [release(NEWER), release(NEWEST)])
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER, NEWEST]

    asyncio.run(main())


def test_an_update_required_does_not_install_again_what_would_fail_again() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater("invalid_update"), heard_record()
        files = channels(release(NEWER))
        async with running(bus, files, sim, record, automatic=False) as module:
            await read(module)
            bus.publish(CHARGING)
            bus.publish(CloudStatus(False, update_required=True))
            await until(module, lambda u: u.install is not None and u.install.error)
            reads = len(files.reads)
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))  # before the file has it
            await waiting.until(lambda: len(files.reads) == reads + 1, TIMEOUT)
            await asyncio.sleep(0.05)  # the time an install would take to start
            assert len(sim.downloads) == 1
            assert module.update.install == Install(
                NEWER, FAILED, None, InstallError.INVALID_UPDATE
            )
            sim.fails = None
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER, NEWEST]

    asyncio.run(main())


def test_a_failure_that_may_pass_waits_for_the_next_check() -> None:
    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater("download_failed"), channels(release(NEWER))
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.error)
            files.publish("stable", [release(NEWER), release(NEWEST, model="other")])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)  # not a check
            assert module.update.install == Install(
                NEWER, FAILED, None, InstallError.DOWNLOAD_FAILED
            )
        assert len(sim.downloads) == 1

    asyncio.run(main())


def test_a_failure_that_may_pass_is_tried_again_at_the_next_check() -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater("download_failed")
        async with running(bus, channels(release(NEWER)), sim, check_period=0.05) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.error)
            sim.fails = None
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER, NEWER]

    asyncio.run(main())


@pytest.mark.parametrize("fails", ["download_failed", "invalid_update"])
def test_the_owner_may_try_a_failed_install_again(fails: str) -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater(fails)
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, automatic=False) as module:
            await read(module)
            await ask(module, answers, "install", version=NEWER)
            await until(module, lambda u: u.install is not None and u.install.error)
            sim.fails = None
            answer = await ask(module, answers, "install", version=NEWER)
            assert answer.refused is None
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER, NEWER]

    asyncio.run(main())


def test_an_install_that_cannot_be_written_fails(caplog: pytest.LogCaptureFixture) -> None:
    class Broken(SimUpdater):
        async def write(self, *_: Any) -> None:
            raise OSError("the disk is full")

    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        sim = Broken(download_seconds=0, write_seconds=0, steps=10, fails="")
        async with running(bus, channels(release(NEWER)), sim, automatic=False) as module:
            await read(module)
            await ask(module, answers, "install", version=NEWER)
            update = await until(module, lambda u: u.install is not None and u.install.error)
            assert update.install == Install(NEWER, FAILED, None, InstallError.INSTALL_FAILED)

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "the updater failed to write version" in caplog.text


@pytest.mark.parametrize(
    ("state", "settled", "origin"),
    [
        # A download pauses, to go on from what the robot holds (ADR-0029, decision 3).
        (DOWNLOADING, Install(NEWER, WAITING), Origin.OWN),
        # The robot went back from it: it waits for a newer one.
        (RESTARTING, Install(NEWER, FAILED, None, InstallError.ROLLED_BACK), None),
    ],
)
def test_a_restart_settles_the_install_it_interrupted(
    state: InstallState, settled: Install, origin: Origin | None
) -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        record.kept = heard(install=Install(NEWER, state), origin=Origin.OWN)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), record=record) as module:
            first = (await updates.get()).update.install
            assert first is not None and dataclasses.replace(first, waiting_for=None) == settled
            assert record.kept == heard(install=settled, origin=origin)
            assert (await read(module)).install == first

    asyncio.run(main())


@pytest.mark.parametrize("version", [software_version(), "0.0.1"])
@pytest.mark.parametrize("state", [FAILED, WAITING, RESTARTING])
def test_an_install_of_a_version_the_robot_runs_is_gone(version: str, state: InstallState) -> None:
    """It installed since: this install, by hand, or one whose start the record could not
    keep."""

    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        if state is FAILED:
            install = Install(version, state, None, InstallError.INSTALL_FAILED)
            record.kept = heard(install=install)
        else:
            record.kept = heard(install=Install(version, state), origin=Origin.OWN)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(), record=record):
            assert (await updates.get()).update.install is None
        assert (record.saves, record.kept) == (1, heard())

    asyncio.run(main())


def test_an_install_that_waits_survives_a_restart() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        record.kept = heard(install=Install(NEWER, WAITING), origin=Origin.OWNER)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            assert (await updates.get()).update.install == Install(NEWER, WAITING)
            await until(module, lambda u: u.install is not None and u.install.state is RESTARTING)
        assert [r.version for r in sim.downloads] == [NEWER]

    asyncio.run(main())


def in_state(state: InstallState, progress: int | None = None) -> Callable[[UpdateState], bool]:
    """Whether an update's install is in ``state``, and as far as ``progress``, if given."""

    def check(update: UpdateState) -> bool:
        install = update.install
        return (
            install is not None
            and install.state is state
            and (progress is None or install.progress == progress)
        )

    return check


def told(updates: list[UpdatesChanged]) -> list[Install]:
    """The installs that the robot told, each once, as it changed."""
    installs = [m.update.install for m in updates]
    before = [None, *installs[:-1]]
    return [i for i, b in zip(installs, before, strict=True) if i is not None and i != b]


def test_the_robot_installs_as_the_update_example_says(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its robot, on 0.7.2, installs 0.8.0 as platform/protocols/cloud/examples/update.json
    has it: each percent of the download, which pauses at 40 off its charger and goes on
    from there once back on it, after a read of the file; then each of the write.
    test_websocket_cloud.py replays the example's messages on the link."""
    path = platform_dir() / "cloud" / "examples" / "update.json"
    steps = filled(json.loads(path.read_text(encoding="utf-8"))["messages"])
    said = [s["message"]["update"] for s in steps if s["message"]["type"] == "device.changed"]
    expected = [update_state(update).install for update in said]
    monkeypatch.setattr("ai_robot.modules.updates.software_version", lambda: "0.7.2")

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(steps=100), SimUpdateRecord()
        files = channels(release("0.8.0"))
        record.kept = Kept(holding=False)
        sim.stop_at = 40
        updates = bus.subscribe(UpdatesChanged, maxsize=2 * len(expected))  # each, and more
        async with running(bus, files, sim, record) as module:
            await until(module, in_state(WAITING))
            bus.publish(CHARGING)
            await until(module, in_state(DOWNLOADING, 40))
            bus.publish(UNPLUGGED)
            await until(module, in_state(WAITING))
            reads, sim.stop_at = len(files.reads), None
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
            assert len(files.reads) == reads + 1
        assert told(await drained(updates)) == expected
        assert [r.version for r in sim.downloads] == ["0.8.0", "0.8.0"]

    asyncio.run(main())


def test_the_owners_download_pauses_only_while_the_robot_is_busy() -> None:
    """An install that its owner asked for needs no charger: only a conversation pauses
    its download, which goes on from what the robot holds (ADR-0029, decision 3)."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(steps=100), heard_record()
        sim.stop_at = 40
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, record, automatic=False) as module:
            await read(module)
            bus.publish(CHARGING)
            await settled(module, lambda: module.charging)
            await ask(module, answers, "install", version=NEWER)
            await until(module, in_state(DOWNLOADING, 40))
            bus.publish(UNPLUGGED)
            await settled(module, lambda: not module.charging)
            assert module.update is not None
            assert module.update.install == Install(NEWER, DOWNLOADING, 40)
            # Its progress is not kept: only the cloud needs it.
            assert record.kept == heard(install=Install(NEWER, DOWNLOADING), origin=Origin.OWNER)
            await busy(bus, module)
            assert module.update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWNER)
            assert sim.held_download == (NEWER, 40)
            sim.stop_at = None
            bus.publish(IDLE)
            await until(module, in_state(RESTARTING))
        assert [r.version for r in sim.downloads] == [NEWER, NEWER]

    asyncio.run(main())


@pytest.mark.parametrize(("action", "version"), [("cancel", NEWER), ("install", NEWEST)])
def test_an_install_that_a_pause_left_waiting_may_be_cancelled_or_replaced(
    action: str, version: str
) -> None:
    """Back in waiting, it is an install that waits; the robot lets go of its download
    once no install wants it (Updates, A pause; ADR-0029, decision 4)."""

    async def main() -> None:
        bus, sim = Bus(QUEUE), updater(steps=100)
        sim.stop_at = 40
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER))
        async with running(bus, files, sim, automatic=False) as module:
            await read(module)
            await ask(module, answers, "install", version=NEWER)
            await until(module, in_state(DOWNLOADING, 40))
            await busy(bus, module)
            files.publish("stable", [release(NEWER), release(NEWEST)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, lambda u: u.available == NEWEST)
            discards = sim.discards
            answer = await ask(module, answers, action, version=version)
            assert answer.refused is None
            assert (answer.update.install is None) == (action == "cancel")
            assert sim.held_download is None and sim.discards == discards + 1

    asyncio.run(main())


def test_a_download_that_a_restart_paused_goes_on_from_what_the_robot_holds() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        sim.held_download = (NEWER, 40)
        record.kept = heard(install=Install(NEWER, DOWNLOADING), origin=Origin.OWN)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await read(module)
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
        installs = told(await drained(updates))
        assert [i.progress for i in installs if i.state is DOWNLOADING] == list(range(40, 101, 10))

    asyncio.run(main())


class Wrote(SimUpdater):
    """A write that began before the robot started ended as ``ended`` says: written,
    failed with an error, a failure of the updater itself, or stopped by a cut
    (``False``)."""

    def __init__(self, ended: bool | InstallError | Exception) -> None:
        super().__init__(download_seconds=0, write_seconds=0, steps=10, fails="")
        self.ended = ended

    async def written(self, version: str, progress: Callable[[int], None]) -> bool:
        progress(50)
        progress(100)
        if isinstance(self.ended, InstallError):
            raise InstallFailed(self.ended)
        if isinstance(self.ended, Exception):
            raise self.ended
        return self.ended


@pytest.mark.parametrize(
    ("ended", "settled"),
    [
        (True, Install(NEWER, RESTARTING)),
        (InstallError.INSTALL_FAILED, Install(NEWER, FAILED, None, InstallError.INSTALL_FAILED)),
        (OSError("the bus is gone"), Install(NEWER, FAILED, None, InstallError.INSTALL_FAILED)),
    ],
)
def test_a_restart_finds_how_the_write_it_interrupted_ended(
    ended: bool | InstallError | Exception, settled: Install, caplog: pytest.LogCaptureFixture
) -> None:
    """It waits for a write that goes on, telling how far it is, then restarts into the
    version written, or fails the install (ADR-0029, decision 5)."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), Wrote(ended), heard_record()
        record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN)
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await until(module, lambda u: u.install == settled)
        assert sim.restarts == (ended is True)
        writes = [Install(NEWER, INSTALLING, progress) for progress in (None, 50, 100)]
        assert told(await drained(updates)) == [*writes, settled]

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert ("cannot tell how the write" in caplog.text) == isinstance(ended, OSError)


def test_a_write_that_a_cut_stopped_is_written_again() -> None:
    """In its next safe state, from the download that the robot holds whole (Updates, A
    pause; ADR-0029, decision 5)."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), Wrote(False), heard_record()
        sim.held_download = (NEWER, 100)
        record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await until(module, in_state(WAITING))
            waits = heard(install=Install(NEWER, WAITING), origin=Origin.OWN, cut=NEWER)
            assert record.kept == waits
            await read(module)
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
            assert record.kept == heard(install=Install(NEWER, RESTARTING), origin=Origin.OWN)
        assert sim.downloads == [] and [r.version for r in sim.writes] == [NEWER]

    asyncio.run(main())


class Late(Wrote):
    """A write whose end the updater tells only once the test lets it: after the start's
    read, as an updater whose service comes up after the robot's may."""

    def __init__(self, ended: bool | InstallError | Exception) -> None:
        super().__init__(ended)
        self.answer = asyncio.Event()

    async def written(self, version: str, progress: Callable[[int], None]) -> bool:
        await self.answer.wait()
        return await super().written(version, progress)


def test_a_cut_told_after_the_starts_read_is_written_again_in_the_next_safe_state() -> None:
    """The install that a cut sent back to waiting has its release, though the start's
    read came while the write was still settled (Updates, A pause)."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), Late(False), heard_record()
        sim.held_download = (NEWER, 100)
        record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await read(module)
            sim.answer.set()
            await until(module, in_state(WAITING))
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
        assert [r.version for r in sim.writes] == [NEWER]

    asyncio.run(main())


def test_a_second_cut_fails_the_install() -> None:
    async def main() -> None:
        bus, sim, record = Bus(QUEUE), Wrote(False), heard_record()
        record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN, cut=NEWER)
        failed = Install(NEWER, FAILED, None, InstallError.INSTALL_FAILED)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            await until(module, lambda u: u.install == failed)
            assert record.kept == heard(install=failed)
        assert sim.writes == []

    asyncio.run(main())


def test_a_failure_found_at_start_is_tried_again_only_in_the_next_period() -> None:
    """A second cut, found as the robot starts, fails the install until the next check,
    not the start's: a write that itself brings the robot down is tried once a period
    (ADR-0029, decision 5)."""

    async def main() -> None:
        bus, sim, record, period = Bus(QUEUE), Wrote(False), heard_record(), 0.4
        record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN, cut=NEWER)
        files = channels(release(NEWER))
        async with running(bus, files, sim, record, check_period=period) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.state is FAILED)
            await until(module, in_state(RESTARTING))
            assert asyncio.get_running_loop().time() >= period
        assert [r.version for r in sim.writes] == [NEWER]

    virtual_time.run(main())


def test_a_failure_kept_from_before_the_start_is_tried_again_at_the_first_check() -> None:
    """The start's check is the next one for a failure that the robot kept from before
    it started."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        record.kept = heard(install=Install(NEWER, FAILED, None, InstallError.DOWNLOAD_FAILED))
        files = channels(release(NEWER))
        async with running(bus, files, sim, record, check_period=3600) as module:
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))

    asyncio.run(main())


def test_an_install_whose_write_failed_writes_again_the_download_it_holds() -> None:
    """The download stays while its release is the one to install (ADR-0029, decision
    4): tried again at the next check, the install goes straight to its write."""

    async def main() -> None:
        bus, sim = Bus(QUEUE), updater("install_failed")
        async with running(bus, channels(release(NEWER)), sim, check_period=0.05) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.error)
            sim.fails = None
            await until(module, in_state(RESTARTING))
        assert [r.version for r in sim.downloads] == [NEWER]
        assert [r.version for r in sim.writes] == [NEWER, NEWER]

    asyncio.run(main())


OLD, NEW = "0" * 64, "1" * 64  # the SHA-256s of a version's bundle, signed twice


class Resigned(SimUpdater):
    """One whose address holds the bundle of SHA-256 ``holds``, and gives it to whoever
    asks for another; ``found`` runs as it finds so."""

    def __init__(self, holds: str = NEW, found: Callable[[], None] = lambda: None) -> None:
        super().__init__(download_seconds=0, write_seconds=0, steps=1, fails="")
        self.holds = holds
        self.found = found

    async def download(self, release: Release, progress: Callable[[int], None]) -> None:
        if release.sha256 == self.holds:
            await super().download(release, progress)
            return
        self.downloads.append(release)
        progress(0)
        self.held_download = None
        self.found()
        raise WrongBundle

    @property
    def asked(self) -> list[str]:
        return [release.sha256 for release in self.downloads]


@pytest.mark.parametrize("origin", [Origin.OWN, Origin.OWNER, Origin.REQUIRED])
def test_a_release_signed_again_since_the_file_was_read_is_installed(origin: Origin) -> None:
    """ADR-0029, decision 2."""

    async def main() -> None:
        bus, files = Bus(QUEUE), channels(release(NEWER, sha256=OLD))
        files.stale_in = 0.05
        sim = Resigned(found=lambda: files.publish("stable", [release(NEWER, sha256=NEW)]))
        answers, updates = bus.subscribe(UpdatesChanged), bus.subscribe(UpdatesChanged)
        async with running(bus, files, sim, automatic=origin is Origin.OWN) as module:
            await read(module)
            if origin is Origin.OWNER:
                await ask(module, answers, "install", version=NEWER)
            elif origin is Origin.REQUIRED:
                bus.publish(CloudStatus(False, update_required=True))
                await until(module, in_state(WAITING))
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
            assert module.kept.origin is origin
            await asyncio.sleep(0.1)  # past the time that the copy went stale
        assert sim.asked == [OLD, NEW] and [r.sha256 for r in sim.writes] == [NEW]
        # As it starts, before each install, or as the cloud requires one, and once in doubt:
        # the copy read then names the new bundle.
        assert len(files.reads) == (3 if origin is Origin.REQUIRED else 4)
        installs = told(await drained(updates))
        states = [state for state, _ in itertools.groupby(i.state for i in installs)]
        assert states == [WAITING, DOWNLOADING, WAITING, DOWNLOADING, INSTALLING, RESTARTING]

    virtual_time.run(main())


def test_an_install_waits_while_the_file_of_a_bundle_in_doubt_is_read() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        old = release(NEWER, sha256=OLD)
        files = Gated(channels=CHANNELS, releases={"stable": (old,), "beta": ()})
        sim = Resigned(found=files.gate.clear)
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            await waiting.until(lambda: sim.asked, TIMEOUT)
            await until(module, in_state(WAITING))
            waits = Install(NEWER, WAITING)
            assert module.record.kept == heard(install=waits, origin=Origin.OWN)
            await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)
            assert module.update.install == waits
            sim.holds = OLD
            files.gate.set()
            await until(module, in_state(RESTARTING))

    asyncio.run(main())


def test_a_cached_file_that_names_the_bundle_in_doubt_is_read_again_once_stale() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        old = release(NEWER, sha256=OLD)
        files = Cached(channels=CHANNELS, releases={"stable": (old,), "beta": ()})
        files.stale_in = 0.3

        def signed_again() -> None:
            files.held["stable"] = files.files["stable"]  # the cache's copy, from before
            files.publish("stable", [release(NEWER, sha256=NEW)])

        sim = Resigned(found=signed_again)
        lines = bus.subscribe(SettingOffered)
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)
            await busy(bus, module)
            bus.publish(IDLE)  # back in a safe state, which starts what waits
            await settled(module, lambda: module.idle)
            await asyncio.sleep(0.1)
            assert module.update.install == Install(NEWER, WAITING)
            assert sim.asked == [OLD]
            waits = f"Version {NEWER} will install once the robot checks for updates again"
            assert (await texts(lines))[-1] == waits
            await until(module, in_state(RESTARTING))
        assert sim.asked == [OLD, NEW]
        # As it starts, before each install, and twice in doubt.
        assert files.reads == ["stable"] * 5

    virtual_time.run(main())


@pytest.mark.parametrize("stale_in", [None, 0.0, 3600.0])
def test_a_file_that_still_names_the_bundle_in_doubt_is_tried_again(
    stale_in: float | None,
) -> None:
    """By the next check at the latest: the host may have given another bundle once."""

    async def main() -> None:
        bus, files = Bus(QUEUE), channels(release(NEWER, sha256=OLD))
        files.stale_in = stale_in
        sim = Resigned()

        def once() -> None:
            sim.holds = OLD

        sim.found = once
        period = 3600.0 if stale_in != 3600.0 else 0.3
        async with running(bus, files, sim, check_period=period) as module:
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
        assert sim.asked == [OLD, OLD]
        if stale_in is None:  # it reads the file as it starts, before each install, in doubt
            assert files.reads == ["stable"] * 4

    virtual_time.run(main())


@pytest.mark.parametrize("read", ["first", "once stale"])
@pytest.mark.parametrize("how", ["unreadable", "refused"])
def test_a_bundle_in_doubt_whose_file_cannot_be_read_fails_until_the_next_check(
    read: str, how: str
) -> None:
    async def main() -> None:
        bus, files = Bus(QUEUE), channels(release(NEWER, sha256=OLD))
        files.stale_in = 0.05
        sim = Resigned()

        def lost() -> None:
            getattr(files, how).add("stable")

        if read == "first":
            sim.found = lost
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            if read == "once stale":
                await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)
                lost()
            await until(module, in_state(FAILED))
            assert module.update.install.error is InstallError.DOWNLOAD_FAILED
            assert module.record.kept == heard(install=module.update.install)
            getattr(files, how).clear()
            files.publish("stable", [release(NEWER, sha256=NEW)])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            reads = len(files.reads)
            await waiting.until(lambda: len(files.reads) == reads + 1, TIMEOUT)
            await asyncio.sleep(0.05)  # the time an install would take to start
            assert sim.asked == [OLD]
            module._checks += 1  # as the next check has it
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await until(module, in_state(RESTARTING))

    virtual_time.run(main())


def test_a_bundle_in_doubt_that_the_channel_no_longer_offers_is_not_installed() -> None:
    async def main() -> None:
        bus, files = Bus(QUEUE), channels(release(NEWER, sha256=OLD))
        sim = Resigned(found=lambda: files.publish("stable", []))
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.available is None and u.install is None)
            assert module.record.kept == heard()

    asyncio.run(main())


@pytest.mark.parametrize("meanwhile", ["install", "cancel"])
def test_a_doubt_leaves_what_its_owner_chose_since(meanwhile: str) -> None:
    """The file cannot be read again, but its owner replaced the install, or cancelled it."""

    class Lost(SimUpdateChannels):
        """A host that takes its time to fail the read of a file in doubt."""

        gate = asyncio.Event()

        async def read(self, channel: str) -> ChannelFile | None:
            file = await super().read(channel)
            if len(self.reads) == 3:  # after the start's, and the install's
                await self.gate.wait()
                raise FileUnread("the network is down")
            return file

    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        old, newest = release(NEWER, sha256=OLD), release(NEWEST, sha256=NEW)
        files = Lost(channels=CHANNELS, releases={"stable": (old,), "beta": ()})
        async with running(bus, files, Resigned(), automatic=False) as module:
            await read(module)
            await ask(module, answers, "install", version=NEWER)
            await waiting.until(lambda: len(files.reads) == 3, TIMEOUT)
            if meanwhile == "install":
                files.publish("stable", [old, newest])
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
                await until(module, lambda u: u.available == NEWEST)
                assert (await ask(module, answers, "install", version=NEWEST)).refused is None
                expected = (await until(module, in_state(RESTARTING))).install
            else:
                expected = (await ask(module, answers, "cancel", version=NEWER)).update.install
                assert expected is None
            files.gate.set()
            await waiting.until(lambda: not module._doubted, TIMEOUT)
            await asyncio.sleep(0.05)
            assert module.update.install == expected

    asyncio.run(main())


@pytest.mark.parametrize("error", [InstallFailed(InstallError.INSTALL_FAILED), OSError("no bus")])
@pytest.mark.parametrize("before", [True, False])
def test_a_restart_that_the_system_refuses_fails_the_install(
    error: Exception, before: bool
) -> None:
    """Left restarting, the next start would take it for a version that did not start."""

    class Stays(SimUpdater):
        async def written(self, version: str, progress: Callable[[int], None]) -> bool:
            return True

        async def restart(self) -> None:
            await super().restart()
            raise error

    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        sim = Stays(download_seconds=0, write_seconds=0, steps=10, fails="")
        if before:  # its write ended while the robot was off
            record.kept = heard(install=Install(NEWER, INSTALLING), origin=Origin.OWN)
        async with running(bus, channels(release(NEWER)), sim, record) as module:
            bus.publish(CHARGING)
            failed = Install(NEWER, FAILED, error=InstallError.INSTALL_FAILED)
            await until(module, lambda u: u.install == failed)
            assert record.kept == heard(install=failed)
        assert sim.restarts == 1

    asyncio.run(main())


def test_a_factory_reset_pauses_the_download_and_starts_nothing() -> None:
    async def main() -> None:
        bus, sim = Bus(QUEUE), updater(steps=100)
        sim.stop_at = 40
        async with running(bus, channels(release(NEWER)), sim) as module:
            bus.publish(CHARGING)
            await until(module, in_state(DOWNLOADING, 40))
            bus.publish(Resetting(ResetStage.LEAVING))
            update = await until(module, in_state(WAITING))
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            sim.stop_at = None
            for state in (BUSY, IDLE, UNPLUGGED, CHARGING):
                bus.publish(state)
            await settled(module, lambda: module.idle and module.charging)
            await asyncio.sleep(0.05)  # the time an install would take to start
            assert module.update == update
        assert len(sim.downloads) == 1

    asyncio.run(main())


class HeldWrite(SimUpdater):
    """A write that goes on until the test lets it end."""

    def __init__(self) -> None:
        super().__init__(download_seconds=0, write_seconds=0, steps=10, fails="")
        self.writing = asyncio.Event()
        self.go = asyncio.Event()

    async def write(self, release: Release, progress: Callable[[int], None]) -> None:
        self.writing.set()
        await self.go.wait()
        await super().write(release, progress)


def test_a_write_goes_on_when_the_robot_is_busy_and_off_its_charger() -> None:
    """Only a download pauses: a write that has begun goes on (ADR-0029, decision 3)."""

    async def main() -> None:
        bus, sim = Bus(QUEUE), HeldWrite()
        sim.held_download = (NEWER, 100)
        async with running(bus, channels(release(NEWER)), sim) as module:
            bus.publish(CHARGING)
            await within(sim.writing.wait(), TIMEOUT)
            await busy(bus, module)
            bus.publish(UNPLUGGED)
            await settled(module, lambda: not module.charging)
            assert module.kept.install == Install(NEWER, INSTALLING, 0)
            sim.go.set()
            await until(module, in_state(RESTARTING))
        assert [r.version for r in sim.writes] == [NEWER]

    asyncio.run(main())


def test_the_install_tells_its_progress_only_as_it_rises_in_each_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """At most 101 reports each time the install enters a state, whatever the updater
    says: not a percent that goes back, nor the download's once the write began, nor what
    is no whole percent, which leaves the updater going on (Updates, progress)."""

    class Jumpy(SimUpdater):
        late: Callable[[int], None]

        async def download(self, release: Release, progress: Callable[[int], None]) -> None:
            self.late = progress
            for percent in (50, 30, 50, 100):
                progress(percent)
            self.held_download = release.version, 100

        async def write(self, release: Release, progress: Callable[[int], None]) -> None:
            self.late(60)  # the download's, once it is over
            for percent in (40, 101, 20, 60.5, 40, 100):
                progress(percent)  # type: ignore[arg-type]  # as a faulty updater may

    async def main() -> None:
        bus = Bus(QUEUE)
        sim = Jumpy(download_seconds=0, write_seconds=0, steps=10, fails="")
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim) as module:
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
        installs = [m.update.install for m in await drained(updates)]
        progress = [
            (i.state, i.progress) for i in installs if i and i.state in (DOWNLOADING, INSTALLING)
        ]
        assert progress == [
            *((DOWNLOADING, percent) for percent in (0, 50, 100)),
            *((INSTALLING, percent) for percent in (0, 40, 100)),
        ]
        assert caplog.text.count("the updater tells no whole percent") == 2

    asyncio.run(main())


@pytest.mark.parametrize("held", [101, -1, True, 50.0, "50", OSError("the disk is gone")])
def test_an_updater_that_cannot_say_what_it_holds_downloads_from_the_start(
    held: Any, caplog: pytest.LogCaptureFixture
) -> None:
    class Garbled(SimUpdater):
        async def held(self, release: Release) -> int:
            if isinstance(held, Exception):
                raise held
            return held  # type: ignore[no-any-return]

    async def main() -> None:
        bus = Bus(QUEUE)
        sim = Garbled(download_seconds=0, write_seconds=0, steps=10, fails="")
        updates = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim) as module:
            bus.publish(CHARGING)
            await until(module, in_state(RESTARTING))
        downloads = [i for i in told(await drained(updates)) if i.state is DOWNLOADING]
        assert downloads[0] == Install(NEWER, DOWNLOADING, 0)

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert f"of version {NEWER}" in caplog.text


@pytest.mark.parametrize(
    ("fails", "automatic", "lets_go"),
    [
        ("invalid_update", True, True),  # the same release would fail again
        ("download_failed", True, False),  # the next check tries it again
        ("download_failed", False, True),  # only its owner would try it again
    ],
)
def test_the_robot_lets_go_of_a_download_that_no_install_wants(
    fails: str, automatic: bool, lets_go: bool
) -> None:
    """ADR-0029, decision 4."""

    async def main() -> None:
        bus, sim = Bus(QUEUE), updater(fails)
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), sim, automatic=automatic) as module:
            await read(module)
            discards = sim.discards
            bus.publish(CHARGING)
            if not automatic:
                await ask(module, answers, "install", version=NEWER)
            await until(module, lambda u: u.install is not None and u.install.error)
            assert sim.discards == discards + lets_go

    asyncio.run(main())


def test_the_robot_lets_go_of_a_download_that_its_channel_no_longer_offers() -> None:
    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater("download_failed"), channels(release(NEWER))
        async with running(bus, files, sim) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.error)
            discards = sim.discards
            files.publish("stable", [])
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: sim.discards == discards + 1, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize(("install", "lets_go"), [(None, True), (Install(NEWER, WAITING), False)])
def test_a_robot_that_starts_lets_go_of_a_download_that_no_install_wants(
    install: Install | None, lets_go: bool
) -> None:
    """As one that a power cut left (ADR-0029, decision 4)."""

    async def main() -> None:
        bus, sim, record = Bus(QUEUE), updater(), heard_record()
        sim.held_download = (NEWER, 40)
        record.kept = heard(install=install, origin=None if install is None else Origin.OWNER)
        async with running(bus, channels(), sim, record, automatic=False):
            assert (sim.held_download is None) == lets_go

    asyncio.run(main())


def test_a_channel_it_can_no_longer_follow_is_its_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        record = heard_record()
        record.kept = heard(channel="nightly", automatic=False)
        async with running(Bus(QUEUE), channels(), record=record) as module:
            assert module.update is not None and module.update.channel == "stable"
        assert record.kept == heard(automatic=False)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert "no longer one it can follow" in caplog.text


def test_the_owners_choices_go_once_the_robot_is_no_longer_theirs() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        record.kept = heard(channel="beta", automatic=False, skipped="99.0.1")
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), beta=(release(NEWEST),))
        async with running(bus, files, record=record) as module:
            assert (await read(module)).channel == "beta"
            await busy(bus, module)
            await ask(module, answers, "install", version=NEWEST)
            bus.publish(BindingChanged("robot-1", True))  # bound to its owner still
            await settled(module, lambda: module.robot_id == "robot-1")
            assert record.kept.origin is Origin.OWNER
            bus.publish(BindingChanged("robot-1", False))
            update = await until(module, lambda u: u.available == NEWER)
            assert (update.channel, update.automatic) == ("stable", True)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWN)

    asyncio.run(main())


def test_an_install_that_its_owner_asked_for_goes_with_them() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), record=record, automatic=False) as module:
            await read(module)
            await busy(bus, module)
            await ask(module, answers, "install", version=NEWER)
            bus.publish(BindingChanged("robot-1", True))
            await settled(module, lambda: module.robot_id == "robot-1")
            assert record.kept.origin is Origin.OWNER
            bus.publish(BindingChanged("robot-1", False))
            update = await until(module, lambda u: u.install is None)
            assert update == UpdateState("stable", False, NEWER, None, CHANNELS, BOTH)
            assert record.kept == heard()

    asyncio.run(main())


def test_an_install_that_the_cloud_requires_stays_once_the_robot_is_no_longer_theirs() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), heard_record()
        record.kept = heard(channel="beta", automatic=False)
        files = channels(release(NEWER), beta=(release(NEWEST),))
        async with running(bus, files, record=record) as module:
            await read(module)
            bus.publish(CloudStatus(False, update_required=True))
            await waiting.until(lambda: record.kept.origin is Origin.REQUIRED, TIMEOUT)
            required = record.kept
            files.unreadable.add("stable")  # so that only the unbinding changes it
            bus.publish(BindingChanged("robot-1", True))
            await settled(module, lambda: module.robot_id == "robot-1")
            bus.publish(BindingChanged("robot-1", False))
            await waiting.until(lambda: record.kept.channel is None, TIMEOUT)
            await waiting.until(lambda: files.reads[-1] == "stable", TIMEOUT)
            assert record.kept == dataclasses.replace(required, channel=None, automatic=None)
            assert required.install == Install(NEWEST, WAITING)

    asyncio.run(main())


def test_what_cannot_be_kept_is_still_told_and_kept_later(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        bus, failing = Bus(QUEUE), FailingRecord()
        failing.kept = heard()
        async with running(bus, channels(release(NEWER)), record=failing) as module:
            await until(module, lambda u: u.install is not None)
            assert failing.kept == heard()
            failing.full = False
            await busy(bus, module)  # the next thing it hears: it tries again
            assert failing.kept == heard(install=Install(NEWER, WAITING), origin=Origin.OWN)

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "cannot keep what the robot keeps of its updates" in caplog.text


class LandingRecord(SimUpdateRecord):
    """Its save, once begun, runs to its end, as one in a thread does: it lands only once
    let ``go``."""

    def __init__(self) -> None:
        super().__init__()
        self.kept = heard()
        self.saving = asyncio.Event()
        self.go = asyncio.Event()
        self._landing: asyncio.Future[None] | None = None

    async def save(self, kept: Kept) -> None:
        self._landing = asyncio.ensure_future(self._land(kept))
        await asyncio.shield(self._landing)

    async def _land(self, kept: Kept) -> None:
        self.saving.set()
        await self.go.wait()
        self.kept = kept


def test_the_last_change_lands_though_the_robot_stops() -> None:
    """A choice made just before a stop, whose save is under way: it lands before the
    module has stopped, or a robot that starts again at once could read the record
    without it."""

    async def main() -> None:
        bus, record = Bus(QUEUE), LandingRecord()
        module = module_for(bus, channels(), record=record)
        await module.start()
        run = asyncio.create_task(module.run())
        request = UpdateRequest("1:1", UpdateAction.CONFIGURE, automatic=False)
        bus.publish(UpdateRequested(request))
        await within(record.saving.wait(), TIMEOUT)
        run.cancel()  # as the app stops a module: its run, then its stop
        with contextlib.suppress(asyncio.CancelledError):
            await run
        stopping = asyncio.create_task(module.stop())
        for _ in range(10):  # turns enough to stop, were it not to wait
            await asyncio.sleep(0)
        assert not stopping.done() and record.kept == heard()
        record.go.set()
        await within(stopping, TIMEOUT)
        assert record.kept == heard(automatic=False)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("files", "why"),
    [(BrokenChannels, ""), (SimUpdateChannels, ": the simulated file is unreadable")],
)
def test_a_file_that_cannot_be_read_changes_nothing(
    files: type[SimUpdateChannels], why: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        channels = files(channels=CHANNELS, releases={"stable": [release(NEWER)]})
        channels.unreadable.add("stable")
        async with running(Bus(QUEUE), channels) as module:
            await waiting.until(lambda: caplog.messages, TIMEOUT)
            assert module.file is None
            assert module.update == UpdateState("stable", True, None, None, CHANNELS, BOTH)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert caplog.messages == ["cannot read the stable channel's file" + why]


# ---- a file that could not be read, read again ----


class Timed(SimUpdateChannels):
    """Channels that keep when each read came, by the event loop's clock: run on virtual
    time (virtual_time.py), the waits between them are exact."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.times: list[float] = []

    async def read(self, channel: str) -> ChannelFile | None:
        self.times.append(asyncio.get_running_loop().time())
        return await super().read(channel)

    def waits(self) -> list[float]:
        """The seconds between each read and the next."""
        return [later - earlier for earlier, later in itertools.pairwise(self.times)]


def test_a_file_that_could_not_be_read_is_read_again_soon_then_ever_less_often() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = Timed(channels=CHANNELS, releases={"stable": (release(NEWER),)})
        files.unreadable.add("stable")
        async with running(bus, files, reread_first=0.002, reread_max=60.0) as module:
            # Read again 0.002 s later, then 0.004 … 0.512 s after the ninth read.
            await waiting.until(lambda: len(files.times) >= 9, TIMEOUT)
            files.unreadable.clear()
            assert (await read(module)).available == NEWER
            assert files.waits() == pytest.approx([0.002 * 2**n for n in range(9)])
            # The next time that it cannot read it, it starts again from the first wait.
            files.unreadable.add("stable")
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.times) >= 13, TIMEOUT)
            assert files.waits()[10:12] == pytest.approx([0.002, 0.004])

    virtual_time.run(main())


@pytest.mark.parametrize("during", ["wait", "read"])
def test_a_read_that_fails_after_one_that_did_not_starts_the_waits_again(during: str) -> None:
    """Though both came within one of its waits, or one of its reads again: the next read
    comes ``reread_first`` later, not once the longer wait has ended."""

    async def main() -> None:
        bus, loop = Bus(QUEUE), asyncio.get_running_loop()
        files = Timed(channels=CHANNELS, releases={"stable": (release(NEWER),)})
        files.unreadable.add("stable")
        async with running(bus, files, reread_first=0.01, reread_max=1.0) as module:
            await waiting.until(lambda: len(files.times) >= 5, TIMEOUT)  # then 0.16 s
            if during == "wait":
                files.unreadable.clear()
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWER)))
                await read(module)
                files.unreadable.add("stable")
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
                await waiting.until(lambda: len(files.times) >= 7, TIMEOUT)
                since = files.times[6]
            else:
                async with module._lock:  # the read again that works ends once let go
                    files.unreadable.clear()
                    await waiting.until(lambda: len(files.times) >= 6, TIMEOUT)
                    files.unreadable.add("stable")
                    bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
                    await waiting.until(lambda: len(files.times) >= 7, TIMEOUT)
                since = loop.time()
            await waiting.until(lambda: len(files.times) >= 8, TIMEOUT)
            assert files.times[7] - since == pytest.approx(0.01)

    virtual_time.run(main())


class SlowOnce(Timed):
    """Channels whose next read, once ``held``, answers only when the test opens its gate."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.held = False
        self.gate = asyncio.Event()

    async def read(self, channel: str) -> ChannelFile | None:
        held, self.held = self.held, False
        file = None
        with contextlib.suppress(FileUnread):
            file = await super().read(channel)
        if held:
            await self.gate.wait()
        if file is None:
            raise FileUnread("no route")
        return file


def test_a_file_read_after_a_later_read_failed_starts_the_waits_again() -> None:
    """The loop's read again is slow, and a notice's, which began after it, fails first: the
    robot has the file, and the next read comes ``reread_first`` later."""

    async def main() -> None:
        bus, loop = Bus(QUEUE), asyncio.get_running_loop()
        files = SlowOnce(channels=CHANNELS, releases={"stable": (release(NEWER),)})
        files.unreadable.add("stable")
        async with running(bus, files, reread_first=0.01, reread_max=1.0) as module:
            await waiting.until(lambda: len(files.times) >= 5, TIMEOUT)  # then 0.16 s
            files.unreadable.clear()
            files.held = True
            await waiting.until(lambda: len(files.times) >= 6, TIMEOUT)
            files.unreadable.add("stable")
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.times) >= 7, TIMEOUT)
            files.gate.set()
            since = loop.time()
            assert (await read(module)).available == NEWER
            await waiting.until(lambda: len(files.times) >= 8, TIMEOUT)
            assert files.times[7] - since == pytest.approx(0.01)

    virtual_time.run(main())


def test_a_read_that_fails_after_a_later_one_did_starts_no_wait_again() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = SlowOnce(channels=CHANNELS, releases={"stable": (release(NEWER),)})
        files.unreadable.add("stable")
        async with running(bus, files, reread_first=0.01, reread_max=1.0):
            await waiting.until(lambda: len(files.times) >= 5, TIMEOUT)  # then 0.16 s
            files.held = True
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.times) >= 6, TIMEOUT)
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.times) >= 7, TIMEOUT)
            files.gate.set()
            await waiting.until(lambda: len(files.times) >= 8, TIMEOUT)
            assert files.times[7] - files.times[4] == pytest.approx(0.16)

    virtual_time.run(main())


@pytest.mark.parametrize("left", ["waits", "answers"])
def test_the_waits_start_again_on_the_channel_that_it_moved_to(left: str) -> None:
    """Whatever the reads of the channel that it left did, one that answers only after the
    move included."""

    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        files = SlowOnce(channels=CHANNELS, releases={"stable": (), "beta": ()})
        files.unreadable.update(CHANNELS)
        async with running(bus, files, reread_first=0.02, reread_max=1.0) as module:
            await waiting.until(lambda: len(files.times) >= 5, TIMEOUT)  # then 0.32 s
            if left == "answers":
                files.unreadable.discard("stable")
                files.held = True
                bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
                await waiting.until(lambda: len(files.times) >= 6, TIMEOUT)
            before = len(files.times)
            await ask(module, answers, "configure", channel="beta")
            await waiting.until(lambda: len(files.times) > before, TIMEOUT)
            await asyncio.sleep(0.01)  # within the first wait
            files.gate.set()
            await waiting.until(lambda: len(files.times) >= before + 4, TIMEOUT)
            assert files.waits()[before:][:3] == pytest.approx([0.02, 0.04, 0.08])

    virtual_time.run(main())


def test_a_file_that_cannot_be_read_is_read_again_as_often_as_its_longest_wait() -> None:
    async def main() -> None:
        files = Timed(channels=CHANNELS, releases={"stable": ()})
        files.unreadable.add("stable")
        async with running(Bus(QUEUE), files, reread_first=0.01, reread_max=0.02):
            await waiting.until(lambda: len(files.times) >= 12, TIMEOUT)
            assert files.waits()[:11] == pytest.approx([0.01] + [0.02] * 10)

    virtual_time.run(main())


def test_a_file_read_since_it_could_not_be_is_not_read_again() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        files = channels(release(NEWER))
        files.unreadable.add("stable")
        async with running(bus, files, reread_first=0.3) as module:
            await waiting.until(lambda: files.reads, TIMEOUT)
            files.unreadable.clear()
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWER)))
            assert (await read(module)).available == NEWER
            await asyncio.sleep(0.45)  # past the time that it would read it again
            assert files.reads == ["stable", "stable"]

    virtual_time.run(main())


@pytest.mark.parametrize("files", [BrokenChannels, SimUpdateChannels])
def test_a_file_that_the_robot_refuses_waits_for_the_next_check(
    files: type[SimUpdateChannels],
) -> None:
    async def main() -> None:
        channels = files(channels=CHANNELS, releases={"stable": (release(NEWER),)})
        channels.refused.add("stable")
        async with running(Bus(QUEUE), channels, reread_first=0.01):
            await asyncio.sleep(0.2)
            assert channels.reads == ["stable"]
        channels.reads.clear()
        async with running(Bus(QUEUE), channels, check_period=0.01):
            await waiting.until(lambda: len(channels.reads) >= 3, TIMEOUT)

    virtual_time.run(main())


class SlowStable(SimUpdateChannels):
    """A host whose answer for the stable channel comes once the test opens its gate."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gate = asyncio.Event()
        self.asked: list[str] = []  # the channels, as each read began

    async def read(self, channel: str) -> ChannelFile | None:
        self.asked.append(channel)
        if channel == "stable":
            await self.gate.wait()
        return await super().read(channel)


@pytest.mark.parametrize("unreadable", ["stable", "beta"])
def test_only_the_file_of_the_channel_that_it_follows_is_read_again(unreadable: str) -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        answers = bus.subscribe(UpdatesChanged)
        files = SlowStable(channels=CHANNELS, releases={"stable": (), "beta": ()})
        files.unreadable.add(unreadable)
        async with running(bus, files, reread_first=0.1) as module:
            await waiting.until(lambda: files.asked == ["stable"], TIMEOUT)
            await ask(module, answers, "configure", channel="beta")
            await waiting.until(lambda: files.asked == ["stable", "beta"], TIMEOUT)
            files.gate.set()  # the channel that it left answers last
            if unreadable == "beta":
                await waiting.until(lambda: len(files.asked) >= 4, TIMEOUT)
                assert files.asked[2:4] == ["beta", "beta"]
            else:
                await asyncio.sleep(0.25)
                assert files.asked == ["stable", "beta"]

    virtual_time.run(main())


def test_reading_a_file_again_is_no_check() -> None:
    """A failed install is tried again at the next check, not at the next read."""

    async def main() -> None:
        bus, sim, files = Bus(QUEUE), updater("download_failed"), channels(release(NEWER))
        async with running(bus, files, sim, reread_first=0.01) as module:
            bus.publish(CHARGING)
            await until(module, lambda u: u.install is not None and u.install.error)
            files.unreadable.add("stable")
            reads = len(files.reads)
            bus.publish(UpdateNoticed(UpdateNotice("stable", NEWEST)))
            await waiting.until(lambda: len(files.reads) >= reads + 3, TIMEOUT)
            files.unreadable.clear()
            files.publish("stable", [release(NEWER), release(NEWEST, model="other")])
            await waiting.until(lambda: module.file == files.files["stable"], TIMEOUT)
            assert module.update.install == Install(
                NEWER, FAILED, None, InstallError.DOWNLOAD_FAILED
            )
        assert len(sim.downloads) == 1

    virtual_time.run(main())


# ---- a robot that lost its data (A device that lost its data, since 3.12) ----


def checks(files: SimUpdateChannels, more: int) -> Callable[[], bool]:
    """Whether the robot read its channel's file ``more`` times since now."""
    reads = len(files.reads)
    return lambda: len(files.reads) >= reads + more


def test_a_robot_that_lost_its_data_installs_nothing_by_itself_until_a_clouds_hello() -> None:
    """What it keeps from its first start or the loss of its data holds back its own
    install, from one check to the next and across a restart, until a cloud's hello."""

    async def main() -> None:
        record, files = SimUpdateRecord(), channels(release(NEWER))
        async with running(Bus(QUEUE), files, record=record, check_period=0.01) as module:
            assert await read(module) == UpdateState("stable", True, NEWER, None, CHANNELS, BOTH)
            await waiting.until(checks(files, 3), TIMEOUT)
            assert module.update is not None and module.update.install is None
            since = record.kept.holding_since
            assert since is not None and abs(since - time.time()) < TIMEOUT
        bus = Bus(QUEUE)
        async with running(bus, files, record=record) as module:
            await read(module)
            assert module.update.install is None
            assert record.kept.holding_since == since  # counted from the first check
            bus.publish(CloudStatus(False))  # no hello read
            bus.publish(CloudStatus(True))
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)
            assert update.defaults == BOTH  # its choices are its defaults still
        install = Install(NEWER, WAITING)
        assert record.kept == heard(install=install, origin=Origin.OWN)

    asyncio.run(main())


def test_the_hold_ends_once_its_bound_passes_on_a_synchronized_clock(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        record, files, clock = (
            SimUpdateRecord(),
            channels(release(NEWER)),
            SimClock(synchronized=True),
        )
        settings = {"check_period": 0.01, "defaults_hold": 60.0}
        async with running(Bus(QUEUE), files, record=record, clock=clock, **settings) as module:
            await waiting.until(lambda: record.kept.holding_since is not None, TIMEOUT)
            since = record.kept.holding_since
            clock.ahead = 30.0
            await waiting.until(checks(files, 3), TIMEOUT)
            assert module.update.install is None and record.kept.holding
            clock.synchronized, clock.ahead = False, 120.0  # a check on it counts nothing
            await waiting.until(checks(files, 3), TIMEOUT)
            assert module.update.install is None and record.kept.holding_since == since
            clock.synchronized = True
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)
        assert record.kept == Kept(
            install=Install(NEWER, WAITING),
            origin=Origin.OWN,
            holding=False,
            software=software_version(),
        )

    with caplog.at_level(logging.INFO):
        asyncio.run(main())
    assert "no cloud's hello within" in caplog.text


class BrokenClock(SimClock):
    async def now(self) -> float | None:
        raise OSError("the system bus is gone")


@pytest.mark.parametrize(
    ("files", "kept", "clock"),
    [
        (channels(release(NEWER)), Kept(), SimClock(synchronized=False)),
        (channels(release(NEWER)), Kept(), BrokenClock(synchronized=True)),
        (channels(), Kept(), SimClock(synchronized=True)),  # nothing to hold back
        (channels(release(NEWER)), Kept(automatic=False), SimClock(synchronized=True)),
    ],
    ids=["unsynchronized", "unknown", "no release", "automatic off"],
)
def test_the_hold_counts_only_on_a_synchronized_clock_what_it_holds_back(
    files: SimUpdateChannels, kept: Kept, clock: SimClock, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        record = SimUpdateRecord()
        record.kept = kept
        settings = {"check_period": 0.01, "defaults_hold": 1e-9}
        async with running(Bus(QUEUE), files, record=record, clock=clock, **settings) as module:
            await waiting.until(checks(files, 3), TIMEOUT)
            assert module.update is not None and module.update.install is None
        assert (record.kept.holding, record.kept.holding_since) == (True, None)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    if isinstance(clock, BrokenClock):
        assert "cannot tell whether the robot's clock is synchronized" in caplog.text


def test_a_hold_that_began_on_a_clock_set_ahead_counts_from_now() -> None:
    async def main() -> None:
        record, files = SimUpdateRecord(), channels(release(NEWER))
        later = time.time() + 30 * 24 * 3600.0
        record.kept = Kept(holding_since=later)  # counted while its clock ran ahead
        settings = {"check_period": 0.01, "defaults_hold": 60.0}
        async with running(Bus(QUEUE), files, record=record, **settings) as module:
            await waiting.until(checks(files, 3), TIMEOUT)
            since = record.kept.holding_since
            assert since is not None and since <= time.time()
            assert module.update.install is None

    asyncio.run(main())


@pytest.mark.parametrize("kept", [Kept(channel="stable", automatic=True), heard()])
def test_a_robot_that_holds_its_owners_choices_or_heard_a_cloud_holds_nothing_back(
    kept: Kept,
) -> None:
    async def main() -> None:
        record = SimUpdateRecord()
        record.kept = kept
        async with running(Bus(QUEUE), channels(release(NEWER)), record=record) as module:
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWER, WAITING, waiting_for=WaitingFor.CHARGER)
        assert record.kept.holding_since is None

    asyncio.run(main())


def test_the_owners_install_and_the_clouds_go_through_the_hold() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), SimUpdateRecord()
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), release(NEWEST))
        async with running(bus, files, record=record) as module:
            await read(module)
            await busy(bus, module)
            answer = await ask(module, answers, "install", version=NEWEST)
            assert answer.update.install == Install(NEWEST, WAITING, waiting_for=WaitingFor.IDLE)
            await ask(module, answers, "cancel", version=NEWEST)
            assert module.update.install is None
            bus.publish(CloudStatus(False, update_required=True))
            update = await until(module, lambda u: u.install is not None)
            assert update.install == Install(NEWEST, WAITING, waiting_for=WaitingFor.IDLE)
            assert record.kept.origin is Origin.REQUIRED and record.kept.holding

    asyncio.run(main())


def test_the_robot_takes_back_the_channel_it_holds_as_its_default() -> None:
    """The owner turned the switch off on the robot since it lost its data: that stands,
    and the channel that the cloud gives back moves it."""

    async def main() -> None:
        bus, record = Bus(QUEUE), SimUpdateRecord()
        record.kept = Kept(automatic=False)
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), beta=(release(NEWEST),))
        async with running(bus, files, record=record) as module:
            await read(module)
            answer = await ask(module, answers, "take_back", channel="beta", automatic=True)
            assert answer.refused is None
            assert answer.update == UpdateState("beta", False, None, None, CHANNELS)
            assert (await until(module, lambda u: u.available is not None)).available == NEWEST
            assert files.reads[-1] == "beta"
        assert record.kept == heard(channel="beta", automatic=False)

    asyncio.run(main())


def test_the_robot_takes_back_the_switch_and_keeps_its_owners_channel() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), SimUpdateRecord()
        record.kept = Kept(channel="stable")
        answers = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), beta=(release(NEWEST),))
        async with running(bus, files, record=record) as module:
            await read(module)
            answer = await ask(module, answers, "take_back", channel="beta", automatic=False)
            assert answer.update == UpdateState("stable", False, NEWER, None, CHANNELS)
        assert record.kept == heard(channel="stable", automatic=False)

    asyncio.run(main())


def test_a_channel_given_back_that_the_robot_cannot_follow_stays_its_default() -> None:
    async def main() -> None:
        bus, record = Bus(QUEUE), SimUpdateRecord()
        answers = bus.subscribe(UpdatesChanged)
        async with running(bus, channels(release(NEWER)), record=record) as module:
            await read(module)
            answer = await ask(module, answers, "take_back", channel="nightly", automatic=False)
            assert answer.refused is None  # nothing to refuse: the cloud's hello gave it
            assert answer.update == UpdateState(
                "stable", False, NEWER, None, CHANNELS, ("channel",)
            )
        assert record.kept == heard(automatic=False)

    asyncio.run(main())


# ---- a fallback (Updates: rolled_back) ----


@pytest.mark.parametrize("newest", [False, True])
def test_a_fallback_reports_the_version_left_and_never_installs_it_again(
    newest: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """The version that the robot ran last stopped starting, and the robot went back: it
    reports that version as an install that failed, rolled_back, and installs by itself
    only a newer one."""

    async def main() -> None:
        bus, record = Bus(QUEUE), SimUpdateRecord()
        record.kept = heard(software=NEWER)
        updates = bus.subscribe(UpdatesChanged)
        files = channels(release(NEWER), *([release(NEWEST)] if newest else []))
        left = Install(NEWER, FAILED, None, InstallError.ROLLED_BACK)
        async with running(bus, files, record=record) as module:
            assert (await updates.get()).update.install == left
            update = await read(module)
            if newest:
                assert update.install == Install(NEWEST, WAITING, waiting_for=WaitingFor.CHARGER)
            else:
                assert update.install == left
                assert record.kept == heard(install=left)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert f"version {NEWER} stopped starting: the robot went back" in caplog.text


@pytest.mark.parametrize("software", [None, "0.0.1"])
def test_a_robot_that_ran_no_newer_version_reports_no_fallback(software: str | None) -> None:
    """A record that lost its data names no version; one that names an older version was
    kept before an install of the version that runs now."""

    async def main() -> None:
        record = SimUpdateRecord()
        record.kept = heard(software=software)
        updates = Bus(QUEUE)
        async with running(updates, channels(), record=record) as module:
            assert module.update is not None and module.update.install is None
        assert record.kept == heard()

    asyncio.run(main())


def test_a_robot_run_from_source_keeps_no_version_and_sees_no_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its version, "(not installed)", is none that SemVer reads: the robot starts, keeps
    no version as the one that it ran last, and takes none for a fallback."""
    monkeypatch.setattr("ai_robot.modules.updates.software_version", lambda: "(not installed)")

    async def main() -> None:
        record = SimUpdateRecord()
        record.kept = heard(software=NEWER)
        async with running(Bus(QUEUE), channels(), record=record) as module:
            assert module.update is not None and module.update.install is None
        assert record.kept == heard(software=None)

    asyncio.run(main())
