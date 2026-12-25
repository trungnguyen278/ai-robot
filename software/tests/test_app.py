# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from waiting import within

from ai_robot.adapters import ADAPTERS
from ai_robot.app import App, ModuleError
from ai_robot.core.config import ConfigError, load_config
from ai_robot.core.module import Module, ModuleContext
from ai_robot.messages import BatteryReport, PortOpened, RestartRequested, SoundLevel
from ai_robot.modules import MODULES
from ai_robot.ports import Color, Lights


def run(app: App, seconds: float) -> None:
    """Run ``app`` for ``seconds``, or until it fails."""

    async def main() -> None:
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(seconds, stop.set)
        await app.run(stop)

    asyncio.run(main())


def run_until(app: App, done: Callable[[], bool], timeout: float = 10.0) -> None:
    """Run ``app`` until ``done()`` is true, failing after ``timeout`` seconds."""

    async def main() -> None:
        stop = asyncio.Event()

        async def watch() -> None:
            began = time.monotonic()
            try:
                while not done():
                    assert time.monotonic() - began < timeout, "the robot did not get going"
                    await asyncio.sleep(0.01)
            finally:
                stop.set()  # also on a failure, or the robot runs on and the test hangs

        watcher = asyncio.create_task(watch())
        await app.run(stop)
        await watcher

    asyncio.run(main())


class RecordingLights(Lights):
    def __init__(
        self, *, events: list[str], fails: bool = False, errors: list[str] | None = None
    ) -> None:
        self.events = events
        self.fails = fails  # to open, as a part that does not answer
        self.errors = errors or []  # of the first attempts to open, one each

    async def open(self) -> None:
        self.events.append("open lights")
        if self.fails:
            raise OSError("the lights do not answer")
        if self.errors:
            raise OSError(self.errors.pop(0))

    async def close(self) -> None:
        self.events.append("close lights")

    async def fill(self, color: Color) -> None:
        pass


class Recorder(Module):
    """Records its lifecycle, and misbehaves where ``fail_in`` says."""

    def __init__(self, ctx: ModuleContext, *, events: list[str], fail_in: str = "") -> None:
        super().__init__(ctx)
        self.events = events
        self.fail_in = fail_in

    async def start(self) -> None:
        self.events.append(f"start {self.name}")
        if self.fail_in == "start":
            raise RuntimeError("start failed")
        if self.fail_in == "slow start":
            await asyncio.sleep(10)

    async def run(self) -> None:
        self.events.append(f"run {self.name}")
        if self.fail_in == "run":
            raise RuntimeError("run failed")
        try:
            await super().run()
        except asyncio.CancelledError:
            if self.fail_in == "cancel":
                raise OSError("failed while stopping") from None
            if self.fail_in == "ignore cancel":
                await asyncio.sleep(1)  # a bug: goes on after being cancelled
            raise

    async def stop(self) -> None:
        self.events.append(f"stop {self.name}")
        if self.fail_in == "slow stop":
            await asyncio.sleep(10)


class LightsRecorder(Recorder):
    owns = ("lights",)


class LightsOptional(Recorder):
    """Runs without its lights, as the cloud module does without the robot's identity."""

    owns = ("lights",)
    optional = ("lights",)

    async def start(self) -> None:
        self.events.append("with lights" if self.opened("lights") else "without lights")
        self.ports_opened = self.bus.subscribe(PortOpened)
        await super().start()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._listen())
            await super().run()

    async def _listen(self) -> None:
        opened = await self.ports_opened.get()
        self.events.append(f"{opened.port} opened: {self.opened('lights')}")


class Needy(Recorder):
    """Waits for answers from ``second`` on the bus, as the reset does from the cloud."""

    needs = ("second",)


class Restarter(Recorder):
    """Asks the robot to start again, as the factory reset does once it erased it."""

    async def run(self) -> None:
        self.bus.publish(RestartRequested())
        await super().run()


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setitem(MODULES, "first", LightsRecorder)
    monkeypatch.setitem(MODULES, "second", Recorder)
    monkeypatch.setitem(ADAPTERS["lights"], "recording", RecordingLights)
    return []


def config(
    events: list[str], enabled: list[str], timeout: float = 5.0, **settings: dict[str, Any]
) -> dict[str, Any]:
    tables = {name: {"events": events, **settings.get(name, {})} for name in enabled}
    return {
        "robot": {"display_name": "Robot", "kind": "robot", "model": "concept-v0"},
        "app": {
            "shutdown_step_timeout": timeout,
            "bus_queue": 7,  # not the shipped 100, to see that it is used
            "reopen_first": 30.0,
            "reopen_max": 60.0,
        },
        "modules": {"enabled": enabled, **tables},
        "ports": {"lights": {"adapter": "recording", "events": events}},
    }


def test_lifecycle_order(events: list[str]) -> None:
    run(App(config(events, ["first", "second"])), 0.05)
    assert events == [
        "open lights",
        "start first",
        "start second",
        "run first",
        "run second",
        "stop second",
        "stop first",
        "close lights",
    ]


def test_a_failing_module_stops_the_robot(events: list[str]) -> None:
    app = App(config(events, ["first", "second"], second={"fail_in": "run"}))
    with pytest.raises(ModuleError, match="'second' failed") as caught:
        run(app, 10)
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert events[-3:] == ["stop second", "stop first", "close lights"]


def test_a_module_failing_to_start_stops_the_ones_already_started(events: list[str]) -> None:
    app = App(config(events, ["first", "second"], second={"fail_in": "start"}))
    with pytest.raises(ModuleError, match="'second' failed to start"):
        run(app, 10)
    assert events == ["open lights", "start first", "start second", "stop first", "close lights"]


def test_a_port_its_module_runs_without_does_not_stop_the_robot(
    events: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The module starts without it, and knows; its adapter, which holds nothing, is not
    closed (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7)."""
    monkeypatch.setitem(MODULES, "first", LightsOptional)
    table = config(events, ["first", "second"])
    table["ports"]["lights"]["fails"] = True
    app = App(table)
    run(app, 0.05)
    assert events == [
        "open lights",
        "without lights",
        "start first",
        "start second",
        "run first",
        "run second",
        "stop second",
        "stop first",
    ]
    assert app.unopened == {"lights"}
    assert "port 'lights' did not open; its module runs without it" in caplog.text
    with pytest.raises(KeyError, match="does not own port 'screen'"):
        app.modules[0].opened("screen")
    events.clear()
    run(App(config(events, ["first"])), 0.05)
    assert events[:3] == ["open lights", "with lights", "start first"]


def test_a_port_its_module_runs_without_is_tried_again_until_it_opens(
    events: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Ever less often, each failure logged when it says something new; then its module
    learns that it opened, and it is closed as any other."""
    waits: list[float] = []
    sleep = asyncio.sleep

    async def skipped(delay: float, *args: Any) -> None:
        task = asyncio.current_task()
        if task is not None and task.get_name() == "opening port lights":
            waits.append(delay)
            delay = 0
        await sleep(delay, *args)

    monkeypatch.setattr(asyncio, "sleep", skipped)
    monkeypatch.setitem(MODULES, "first", LightsOptional)
    table = config(events, ["first", "second"])
    table["app"].update(reopen_first=1.0, reopen_max=5.0)
    table["ports"]["lights"]["errors"] = ["no answer", *["no driver"] * 3, "busy"]
    app = App(table)
    caplog.set_level("INFO")
    run_until(app, lambda: "lights opened: True" in events)
    assert waits == [1.0, 2.0, 4.0, 5.0, 5.0]
    assert events.count("open lights") == 6
    assert events[-3:] == ["stop second", "stop first", "close lights"]
    assert app.unopened == set()
    said = [r.getMessage() for r in caplog.records if "port 'lights'" in r.getMessage()]
    assert said == [
        "port 'lights' did not open; its module runs without it: no answer",
        "port 'lights' still does not open: no driver",
        "port 'lights' still does not open: busy",
        "port 'lights' has opened",
    ]


def test_a_port_its_module_needs_stops_the_robot_if_it_does_not_open(
    events: list[str],
) -> None:
    table = config(events, ["first", "second"])
    table["ports"]["lights"]["fails"] = True
    with pytest.raises(OSError, match="the lights do not answer"):
        run(App(table), 10)
    assert events == ["open lights"]


def test_a_module_runs_only_without_ports_it_owns(
    events: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Stray(Recorder):
        optional = ("lights",)

    monkeypatch.setitem(MODULES, "stray", Stray)
    with pytest.raises(TypeError, match=r"'stray' names ports it does not own optional"):
        App(config(events, ["stray"])).build()


def test_ports_nobody_owns_get_no_adapter(events: list[str]) -> None:
    app = App(config(events, ["second"]))
    app.build()
    assert app.adapters == {}


def test_two_modules_cannot_own_the_same_port(
    events: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(MODULES, "other", LightsRecorder)
    with pytest.raises(ConfigError, match="'lights' is claimed by both 'first' and 'other'"):
        App(config(events, ["first", "other"])).build()


def test_an_owned_port_must_be_configured(events: list[str]) -> None:
    table = config(events, ["first"])
    del table["ports"]["lights"]
    with pytest.raises(ConfigError, match=r"\[ports\.lights\] is missing"):
        App(table).build()


def test_unknown_module(events: list[str]) -> None:
    with pytest.raises(ConfigError, match="unknown module 'third'"):
        App(config(events, ["third"])).build()


@pytest.mark.parametrize(
    ("key", "names", "problem"),
    [
        ("disabled", ["third"], r"modules\.disabled: unknown module 'third'"),
        ("disabled", ["first", "first"], r"modules\.disabled: 'first' is listed twice"),
        ("disabled", "first", r"modules\.disabled must be a list"),
        ("enabled", ["first", "second", "first"], r"modules\.enabled: 'first' is listed twice"),
    ],
)
def test_the_module_lists_name_each_known_module_once(
    events: list[str], key: str, names: Any, problem: str
) -> None:
    table = config(events, ["first", "second"])
    table["modules"][key] = names
    with pytest.raises(ConfigError, match=problem):
        App(table).build()


def test_a_profile_leaves_out_a_module_without_repeating_the_list(shipped_config: Path) -> None:
    table = load_config("desktop", shipped_config)
    assert table["modules"]["disabled"] == []
    table["modules"]["disabled"] = ["updates"]
    app = App(table)
    app.build()
    enabled = table["modules"]["enabled"]
    assert [module.name for module in app.modules] == [n for n in enabled if n != "updates"]
    assert not {"update_channels", "updater", "update_record"} & set(app.adapters)


def test_the_pi_says_nothing_of_updates_it_does_not_make(shipped_config: Path) -> None:
    """Only a device that updates itself reports its updates (platform/protocols/cloud/
    README.md, hello), and the Pi has no updater until its image brings RAUC's
    (docs/decisions/0014-updates.md): the simulated one would report a channel and
    automatic updates that are not true."""
    assert load_config("pi", shipped_config)["modules"]["disabled"] == ["updates"]


def test_one_machine_leaves_out_modules_besides_its_profiles(shipped_config: Path) -> None:
    """local.toml adds to the modules that the profile leaves out: it does not run the
    updates module again by leaving out another."""
    local = shipped_config / "local.toml"
    local.write_text('[modules]\ndisabled = ["behavior"]\n', encoding="utf-8")
    assert load_config("pi", shipped_config)["modules"]["disabled"] == ["updates", "behavior"]
    local.write_text('[modules]\ndisabled = ["", "behavior"]\n', encoding="utf-8")
    assert load_config("pi", shipped_config)["modules"]["disabled"] == ["behavior"]


def test_a_module_starts_only_with_the_modules_it_needs(
    events: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(MODULES, "needy", Needy)
    with pytest.raises(ConfigError, match="'needy' needs 'second'"):
        App(config(events, ["first", "needy"])).build()
    app = App(config(events, ["needy", "second"]))  # in any order
    app.build()
    assert [module.name for module in app.modules] == ["needy", "second"]


def test_the_reset_needs_the_cloud(shipped_config: Path) -> None:
    table = load_config("desktop", shipped_config)
    table["modules"]["enabled"].remove("cloud")
    with pytest.raises(ConfigError, match="'reset' needs 'cloud'"):
        App(table).build()


def test_unknown_adapter(events: list[str]) -> None:
    table = config(events, ["first"])
    table["ports"]["lights"]["adapter"] = "laser"
    with pytest.raises(ConfigError, match=r"ports\.lights\.adapter"):
        App(table).build()


def test_misspelt_setting(events: list[str]) -> None:
    with pytest.raises(ConfigError, match=r"modules\.second: .*'fail_inn'"):
        App(config(events, ["second"], second={"fail_inn": "run"})).build()


def test_invalid_setting_value(shipped_config: Path) -> None:
    table = load_config("desktop", shipped_config)
    table["modules"]["system"]["battery_interval"] = 0
    with pytest.raises(ConfigError, match=r"modules\.system: battery_interval must be a positive"):
        App(table).build()


def test_hardware_settings_have_no_defaults_in_code(shipped_config: Path) -> None:
    table = load_config("desktop", shipped_config)
    del table["ports"]["camera"]["width"]
    with pytest.raises(ConfigError, match=r"ports\.camera \(sim\): missing .*'width'"):
        App(table).build()


def test_desktop_profile(shipped_config: Path) -> None:
    table = load_config("desktop", shipped_config)
    table["ports"]["screen"]["web"]["port"] = 0  # any free port
    app = App(table)
    app.build()
    levels = app.bus.subscribe(SoundLevel)
    batteries = app.bus.subscribe(BatteryReport)
    screen: Any = app.adapters["screen"]
    lights: Any = app.adapters["lights"]

    def going() -> bool:
        """Every module at work: sound, battery reports, and the battery on screen."""
        shown = screen.state is not None and screen.state.battery is not None
        return shown and levels.pending > 0 and batteries.pending > 0

    run_until(app, going)
    # The default face, or the sleepy one if the configured sunset has passed.
    assert screen.state.expression in {"neutral", "sleepy"}
    assert lights.color == (0, 0, 0)  # switched off when stopping


def test_stopping_during_startup(events: list[str]) -> None:
    app = App(config(events, ["first", "second"], second={"fail_in": "slow start"}))
    began = time.monotonic()
    run(app, 0.05)
    assert time.monotonic() - began < 1
    assert events == ["open lights", "start first", "start second", "stop first", "close lights"]


def test_a_module_ignoring_cancellation_does_not_block_the_shutdown(
    events: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    settings = config(events, ["first", "second"], 0.1, second={"fail_in": "ignore cancel"})
    run(App(settings), 0.05)
    assert events[-3:] == ["stop second", "stop first", "close lights"]
    assert "module second did not stop" in caplog.text


def test_a_slow_stop_does_not_block_the_shutdown(
    events: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    run(App(config(events, ["first", "second"], 0.1, second={"fail_in": "slow stop"})), 0.05)
    assert events[-2:] == ["stop first", "close lights"]
    assert "stopping module 'second' took more than" in caplog.text


def test_the_robots_name_and_the_applications_times_are_required(events: list[str]) -> None:
    settings = config(events, ["first"])
    with pytest.raises(ConfigError, match=r"robot\.display_name must be the name shown"):
        App({**settings, "robot": {}}).build()
    for key in ("shutdown_step_timeout", "reopen_first", "reopen_max"):
        for value in (0, -1, "5", True, None, float("inf")):
            broken = {**settings, "app": {**settings["app"], key: value}}
            with pytest.raises(ConfigError, match=rf"app\.{key} must be a positive"):
                App(broken).build()
    shorter = {**settings["app"], "reopen_first": 5.0, "reopen_max": 4.0}
    with pytest.raises(ConfigError, match=r"app\.reopen_max must be at least"):
        App({**settings, "app": shorter}).build()
    for value in (0, 1.5, "5", True, None):
        broken = {**settings, "app": {**settings["app"], "bus_queue": value}}
        with pytest.raises(ConfigError, match=r"app\.bus_queue must be a whole number from 1"):
            App(broken).build()


def test_the_bus_keeps_the_configured_queue(events: list[str]) -> None:
    app = App(config(events, ["first"]))
    app.build()
    assert app.bus.queue == 7


def test_errors_while_stopping_are_logged(
    events: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    run(App(config(events, ["first", "second"], second={"fail_in": "cancel"})), 0.05)
    assert "module second failed while stopping" in caplog.text
    assert events[-1] == "close lights"


def test_simultaneous_failures_are_all_reported(
    events: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    both = {"fail_in": "run"}
    app = App(config(events, ["first", "second"], first=both, second=both))
    with pytest.raises(ModuleError):
        run(app, 10)
    assert "also failed" in caplog.text


def test_a_module_can_have_the_robot_start_again(
    events: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(MODULES, "restarter", Restarter)
    app = App(config(events, ["first", "restarter"]))
    began = time.monotonic()
    run(app, 10)
    assert time.monotonic() - began < 5  # at once, not when stopped
    assert app.restart
    assert events[-3:] == ["stop restarter", "stop first", "close lights"]
    stopped = App(config(events, ["first"]))
    run(stopped, 0.01)
    assert not stopped.restart


def test_an_app_runs_only_once(events: list[str]) -> None:
    app = App(config(events, ["second"]))
    run(app, 0.01)
    with pytest.raises(RuntimeError, match="runs only once"):
        run(app, 0.01)


def test_a_tap_on_the_screen_reaches_the_face(shipped_config: Path) -> None:
    """From a page's tap, through behavior and screen, back to the page; then the clock."""
    table = load_config("desktop", shipped_config)
    table["ports"]["screen"]["web"]["port"] = 0
    table["modules"]["behavior"]["idle_minutes"] = 0.01  # 0.6 s
    app = App(table)
    app.build()
    screen: Any = app.adapters["screen"]

    async def main() -> None:
        stop = asyncio.Event()

        async def page() -> None:
            while screen.state is None:  # the robot is starting
                await asyncio.sleep(0.01)
            base = "http://{}:{}".format(*screen.address)
            async with aiohttp.ClientSession() as session, session.ws_connect(f"{base}/ws") as ws:

                async def state_where(test: Callable[[dict[str, Any]], bool]) -> None:
                    while True:
                        message = await ws.receive_json(timeout=5)
                        if message["type"] == "state" and test(message):
                            return

                await ws.send_json({"type": "touch", "x": 0.5, "y": 0.5})
                await state_where(lambda m: m["face"]["expression"] == "happy")
                await state_where(lambda m: (m["scene"] or {}).get("name") == "clock")
            stop.set()

        client = asyncio.create_task(page())
        await within(app.run(stop), 15)
        await client

    asyncio.run(main())
