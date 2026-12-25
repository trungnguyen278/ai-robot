# SPDX-License-Identifier: MIT
"""The system module: battery reports, the charging scene, the robot's locale, and its
power button."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TypeVar

import pytest
from buses import QUEUE
from waiting import until, within

from ai_robot.adapters.sim.body import SimLights, SimPower
from ai_robot.adapters.sim.buttons import SimButtons
from ai_robot.adapters.sim.shutdown import SimShutdown
from ai_robot.adapters.sim.time_zone import SimTimeZone
from ai_robot.core.bus import Bus, Message, Subscription
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.messages import (
    BatteryReport,
    ExpressionRequest,
    LocaleApplied,
    LocaleChanged,
    LocaleRequested,
    NoticeRequest,
    PortOpened,
    SceneRequest,
    SettingChanged,
    SettingOffered,
    SettingRequested,
    SetupRequested,
    WakeReason,
    WakeUp,
)
from ai_robot.modules.system import (
    CHARGING_SCENE,
    CUT,
    LANGUAGES_SETTING,
    SHUTDOWN_REFUSED,
    WHO_LENGTH,
    WHY_LENGTH,
    SystemModule,
)
from ai_robot.ports import BatteryStatus, Blocker

VOCABULARY = Path(__file__).resolve().parents[2] / "protocol" / "screen" / "vocabulary.json"
BASE = Path(__file__).resolve().parents[1] / "config" / "base.toml"
INTERVAL = 0.01
CHARGING_SECONDS = 4.0
SETTINGS = {
    "battery_interval": INTERVAL,
    "charging_scene_seconds": CHARGING_SECONDS,
    "ready_color": [0, 40, 0],
    "low_battery_percent": 15.0,
    "language_names": {"vi": "Vietnamese", "en": "English"},
    "languages": ["vi"],
    "double_press": 0.05,
    "refused_expression": "confused",
    "refused_seconds": 2.0,
    "refused_blockers": 2,
}
WINDOW = SETTINGS["double_press"]
TIMEOUT = 5.0


def ports() -> dict[str, object]:
    return {
        "power": SimPower(voltage=7.4, percent=50.0, charging=False),
        "lights": SimLights(),
        "time_zone": SimTimeZone(zone="UTC"),
        "buttons": SimButtons(),
        "shutdown": SimShutdown(),
    }


def context(
    bus: Bus, ports: dict[str, object], unopened: frozenset[str] = frozenset()
) -> ModuleContext:
    return ModuleContext(
        name="system",
        bus=bus,
        ports=ports,  # type: ignore[arg-type]
        robot=RobotInfo(display_name="Robot", kind="robot", model="concept-v0"),
        log=logging.getLogger("test"),
        unopened=unopened,
    )


def scenes_for(readings: list[bool | None]) -> list[SceneRequest]:
    """The scene requests the system module makes while the battery reports ``readings``
    (charging or not, or unknown), each for a few battery intervals."""

    async def main() -> list[SceneRequest]:
        bus = Bus(QUEUE)
        adapters = ports()
        power = adapters["power"]
        assert isinstance(power, SimPower)
        module = SystemModule(context(bus, adapters), **SETTINGS)
        requests = bus.subscribe(SceneRequest)
        reports = bus.subscribe(BatteryReport)
        await module.start()
        task = asyncio.create_task(module.run())
        try:
            for charging in readings:
                power.status = BatteryStatus(voltage=7.4, percent=50.0, charging=charging)
                for _ in range(3):  # wait until the module has read it a few times
                    while (await reports.get()).status.charging != charging:
                        pass
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await module.stop()
        return [await requests.get() for _ in range(requests.pending)]

    return asyncio.run(main())


def test_plugging_in_shows_the_charging_scene() -> None:
    plugged = SceneRequest("system", CHARGING_SCENE, duration=CHARGING_SECONDS)
    assert scenes_for([False, True]) == [plugged]
    assert scenes_for([False, True, False]) == [plugged, SceneRequest("system", None)]


def test_starting_on_the_charger_shows_nothing() -> None:
    assert scenes_for([True, True]) == []


def test_unknown_readings_change_nothing() -> None:
    plugged = SceneRequest("system", CHARGING_SCENE, duration=CHARGING_SECONDS)
    assert scenes_for([False, True, None, True]) == [plugged]
    assert scenes_for([None, True, None]) == []


def test_the_charging_scene_and_the_refused_face_and_notice_are_in_the_protocol() -> None:
    vocabulary = json.loads(VOCABULARY.read_text(encoding="utf-8"))
    assert CHARGING_SCENE in vocabulary["scenes"]
    system = tomllib.loads(BASE.read_text(encoding="utf-8"))["modules"]["system"]
    assert system["refused_expression"] in vocabulary["expressions"]
    items = vocabulary["notices"][SHUTDOWN_REFUSED]["data"]["blockers"]["items"]
    assert (items["who"]["max_length"], items["why"]["max_length"]) == (WHO_LENGTH, WHY_LENGTH)


@pytest.mark.parametrize(
    ("percent", "charging", "low"),
    [
        (15.0, False, True),
        (15.5, False, False),
        (10.0, True, False),  # plugged in: not low, even if empty
        (10.0, None, True),  # unknown charger: low, to be safe
        (None, False, None),  # unknown charge: unknown
    ],
)
def test_the_system_judges_the_battery_low(
    percent: float | None, charging: bool | None, low: bool | None
) -> None:
    module = SystemModule(context(Bus(QUEUE), ports()), **SETTINGS)
    assert module.is_low(BatteryStatus(voltage=7.4, percent=percent, charging=charging)) is low


# ---- the locale ----


M = TypeVar("M", bound=Message)


async def next_of(subscription: Subscription[M]) -> M:
    return await within(subscription.get(), TIMEOUT)


@contextlib.asynccontextmanager
async def running_system(
    bus: Bus,
    adapters: dict[str, object],
    kept: str | None = None,
    unopened: frozenset[str] = frozenset(),
) -> AsyncIterator[SystemModule]:
    """The system module, running. ``kept`` is the owner's languages, kept from before a
    restart: the settings module sends them once every module exists. ``unopened``, the
    ports that did not open."""
    module = SystemModule(context(bus, adapters, unopened), **SETTINGS)
    if kept is not None:
        bus.publish(SettingChanged(LANGUAGES_SETTING, kept))
    await module.start()
    task = asyncio.create_task(module.run())
    try:
        yield module
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await module.stop()


def test_the_system_tells_the_locale_once_the_owners_languages_are_applied() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        locales = bus.subscribe(LocaleChanged)
        async with running_system(bus, ports(), kept="en,vi"):
            assert await next_of(locales) == LocaleChanged(("en", "vi"), "UTC")

    asyncio.run(main())


def test_the_languages_setting_offers_every_order_of_the_languages() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        offers = bus.subscribe(SettingOffered)
        async with running_system(bus, ports()):
            offered = {}
            while LANGUAGES_SETTING not in offered or "system.time_zone" not in offered:
                setting = (await next_of(offers)).setting
                offered[setting.name] = setting
        choices = offered[LANGUAGES_SETTING].schema["oneOf"]
        assert [(c["const"], c["title"]) for c in choices] == [
            ("vi", "Vietnamese"),
            ("en", "English"),
            ("vi,en", "Vietnamese, then English"),
            ("en,vi", "English, then Vietnamese"),
        ]
        assert offered["system.time_zone"].value == "UTC"

    asyncio.run(main())


def test_set_up_gives_the_languages_it_supports_and_a_time_zone() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        adapters = ports()
        applied, kept = bus.subscribe(LocaleApplied), bus.subscribe(SettingRequested)
        locales = bus.subscribe(LocaleChanged)
        async with running_system(bus, adapters) as module:
            assert await next_of(locales) == LocaleChanged(("vi",), "UTC")
            bus.publish(LocaleRequested("r1", ("fr", "EN-gb", "vi", "en"), "Asia/Ho_Chi_Minh"))
            answer = await next_of(applied)
            assert answer == LocaleApplied("r1", ("en", "vi"), "Asia/Ho_Chi_Minh")
            # Kept as the owner's choice, through the settings module.
            assert await next_of(kept) == SettingRequested(LANGUAGES_SETTING, "en,vi")
            assert await next_of(locales) == LocaleChanged(("vi",), "Asia/Ho_Chi_Minh")
            assert await adapters["time_zone"].current() == "Asia/Ho_Chi_Minh"  # type: ignore[attr-defined]
            bus.publish(SettingChanged(LANGUAGES_SETTING, "en,vi"))  # as settings sends it
            assert await next_of(locales) == LocaleChanged(("en", "vi"), "Asia/Ho_Chi_Minh")
            assert module.languages == ("en", "vi")

    asyncio.run(main())


def test_a_time_zone_the_robot_cannot_take_changes_nothing() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        adapters = ports()
        applied, kept = bus.subscribe(LocaleApplied), bus.subscribe(SettingRequested)
        async with running_system(bus, adapters):
            bus.publish(LocaleRequested("r1", ("en",), "Mars/Olympus_Mons"))
            answer = await next_of(applied)
            assert (answer.error, answer.languages, answer.time_zone) == (
                "time_zone",
                ("vi",),
                "UTC",
            )
            assert kept.pending == 0
            assert await adapters["time_zone"].current() == "UTC"  # type: ignore[attr-defined]

    asyncio.run(main())


def test_languages_it_does_not_support_leave_its_own() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        applied, kept = bus.subscribe(LocaleApplied), bus.subscribe(SettingRequested)
        async with running_system(bus, ports()):
            bus.publish(LocaleRequested("r1", ("fr", "de-CH")))
            assert await next_of(applied) == LocaleApplied("r1", ("vi",), "UTC")
            assert kept.pending == 0

    asyncio.run(main())


@pytest.mark.parametrize(
    ("names", "languages"),
    [
        ({}, ["vi"]),
        ({"vi": "Vietnamese"}, []),
        ({"vi": "Vietnamese"}, ["en"]),
        ({"vi": "Vietnamese"}, ["vi", "vi"]),
        ({"vi_VN": "Vietnamese"}, ["vi_VN"]),
        ({"vi": ""}, ["vi"]),
    ],
)
def test_the_languages_are_checked(names: dict[str, str], languages: list[str]) -> None:
    settings = {**SETTINGS, "language_names": names, "languages": languages}
    with pytest.raises(ValueError, match="language"):
        SystemModule(context(Bus(QUEUE), ports()), **settings)


# ---- the power button (docs/decisions/0033-set-up-from-the-power-button.md) ----


class PowerButton:
    """The system module, running with its simulated power button and shutdown."""

    def __init__(self, unopened: frozenset[str] = frozenset()) -> None:
        self.bus = Bus(QUEUE)
        self.adapters = ports()
        buttons, shutdown = self.adapters["buttons"], self.adapters["shutdown"]
        assert isinstance(buttons, SimButtons) and isinstance(shutdown, SimShutdown)
        self.buttons, self.shutdown = buttons, shutdown
        self.asks = self.bus.subscribe(SetupRequested)
        self.wakes = self.bus.subscribe(WakeUp)
        self.faces = self.bus.subscribe(ExpressionRequest)
        self.notices = self.bus.subscribe(NoticeRequest)
        self.unopened = unopened

    def running(self) -> contextlib.AbstractAsyncContextManager[SystemModule]:
        return running_system(self.bus, self.adapters, unopened=self.unopened)

    def press(self, times: int = 1) -> None:
        for _ in range(times):
            self.buttons.press()
            self.buttons.release()

    async def shut_down(self, times: int = 1) -> None:
        """Wait until the system has been asked to shut down ``times`` times."""
        await until(lambda: self.shutdown.asked >= times, TIMEOUT)


def test_one_press_of_the_power_button_shuts_the_robot_down_once_the_window_has_passed() -> None:
    async def main() -> None:
        button = PowerButton()
        async with button.running():
            button.buttons.press()
            await asyncio.sleep(3 * WINDOW)
            assert button.shutdown.asked == 0  # held: nothing until it is released
            button.buttons.release()
            since = asyncio.get_running_loop().time()
            await button.shut_down()
            assert asyncio.get_running_loop().time() - since >= WINDOW * 0.5
            button.press()  # a press after the window is one of its own
            await button.shut_down(2)
            assert button.asks.pending == button.wakes.pending == button.faces.pending == 0

    asyncio.run(main())


def test_two_presses_open_set_up_at_once_and_do_not_shut_the_robot_down() -> None:
    async def main() -> None:
        button = PowerButton()
        async with button.running():
            button.press()
            button.buttons.press()  # its release has not come yet
            assert await next_of(button.asks) == SetupRequested()
            assert await next_of(button.wakes) == WakeUp("system", WakeReason.BUTTON)
            button.buttons.release()
            button.press()  # within the window of the second: nothing
            await asyncio.sleep(4 * WINDOW)
            assert button.shutdown.asked == 0 and button.asks.pending == 0
            button.press(2)  # a new series
            assert await next_of(button.asks) == SetupRequested()
            await asyncio.sleep(4 * WINDOW)
            assert button.shutdown.asked == 0

    asyncio.run(main())


def test_presses_whose_release_or_press_was_lost_make_no_double_press() -> None:
    """A press seen while one is held starts a series: its release was lost. A release
    whose press was lost is no press."""

    async def main() -> None:
        button = PowerButton()
        async with button.running():
            button.buttons.release()
            await asyncio.sleep(3 * WINDOW)
            assert button.shutdown.asked == 0
            button.buttons.press()
            button.buttons.press()
            button.buttons.release()
            await button.shut_down()
            assert button.asks.pending == 0

    asyncio.run(main())


def test_presses_count_from_one_press_to_the_next_not_from_a_release() -> None:
    """The second press counts within the window from the first press, as Android's
    detector counts: past it, even soon after a long press's release, two presses are two
    single presses, and the first stands as soon as the second comes."""

    async def main() -> None:
        button = PowerButton()
        async with button.running():
            released = asyncio.get_running_loop().time()
            button.buttons.press(at=released - 0.8 * WINDOW)
            button.buttons.release(at=released)
            await asyncio.sleep(0.4 * WINDOW)
            button.buttons.press()  # 1.2 windows after the first press, or later
            await button.shut_down()
            button.buttons.release()
            await button.shut_down(2)
            assert button.asks.pending == 0

    asyncio.run(main())


def test_a_press_read_as_the_window_closes_counts_by_its_own_time() -> None:
    """The loop, busy past the window's end, takes the second press in the same turn as
    the timeout that ends the wait for it: the press, left unread by the cancellation,
    still counts."""

    async def main() -> None:
        button = PowerButton()
        loop = asyncio.get_running_loop()
        async with button.running():
            released = loop.time()
            button.buttons.press(at=released - 0.2 * WINDOW)
            button.buttons.release(at=released)  # the window ends one window after
            second = released + 0.7 * WINDOW  # 0.9 windows after the first press
            loop.call_at(released + 0.5 * WINDOW, time.sleep, WINDOW)  # busy past its end
            loop.call_at(second, lambda: button.buttons.press(at=second))
            assert await next_of(button.asks) == SetupRequested()
            await asyncio.sleep(4 * WINDOW)
            assert button.shutdown.asked == 0

    asyncio.run(main())


@pytest.mark.parametrize(("apart", "opens"), [(1.0, False), (0.5 * WINDOW, True)])
def test_presses_made_before_the_button_is_read_count_by_their_times(
    apart: float, opens: bool
) -> None:
    """Presses that wait in the adapter while the robot starts count by when they came:
    two a second apart are two single presses, not a double press."""

    async def main() -> None:
        button = PowerButton()
        first = asyncio.get_running_loop().time() - 2.0
        for press in (first, first + apart):
            button.buttons.press(at=press)
            button.buttons.release(at=press + 0.1 * WINDOW)
        async with button.running():
            if opens:
                assert await next_of(button.asks) == SetupRequested()
                await asyncio.sleep(4 * WINDOW)
                assert button.shutdown.asked == 0
            else:
                await button.shut_down(2)
                assert button.asks.pending == 0

    asyncio.run(main())


def test_a_shutdown_the_system_refuses_is_answered_on_the_screen(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        button = PowerButton()
        button.shutdown.refusing = True
        async with button.running():
            button.press()
            await button.shut_down()
            assert await next_of(button.wakes) == WakeUp("system", WakeReason.BUTTON)
            face = await next_of(button.faces)
            assert face == ExpressionRequest("system", "confused", duration=2.0)
            notice = await next_of(button.notices)  # it names nothing: the fixed text
            assert notice == NoticeRequest(
                "system", SHUTDOWN_REFUSED, {"blockers": [], "more": 0}, duration=2.0
            )
            button.press(2)  # the button still works
            assert await next_of(button.asks) == SetupRequested()

    asyncio.run(main())
    assert "the system did not shut down" in caplog.text


LONG_WHO = "w" * (WHO_LENGTH + 1)
LONG_WHY = "y" * (WHY_LENGTH + 1)


@pytest.mark.parametrize(
    ("blockers", "data"),
    [
        (
            [Blocker("Backup", "Copying the photos")],
            {"blockers": [{"who": "Backup", "why": "Copying the photos"}], "more": 0},
        ),
        (  # as many as the notice names
            [Blocker("A", "1"), Blocker("B", "")],
            {"blockers": [{"who": "A", "why": "1"}, {"who": "B", "why": ""}], "more": 0},
        ),
        (  # more than it names: how many more
            [Blocker("A", "1"), Blocker("B", "2"), Blocker("C", "3"), Blocker("D", "4")],
            {"blockers": [{"who": "A", "why": "1"}, {"who": "B", "why": "2"}], "more": 2},
        ),
        (  # the robot's own lock, by its reason
            [Blocker(reason="power_key"), Blocker("A", "1")],
            {"blockers": [{"reason": "power_key"}, {"who": "A", "why": "1"}], "more": 0},
        ),
        (  # another program's words, cut to what the notice takes
            [Blocker(LONG_WHO, LONG_WHY), Blocker(LONG_WHO[1:], LONG_WHY[1:])],
            {
                "blockers": [
                    {
                        "who": LONG_WHO[: WHO_LENGTH - 1] + CUT,
                        "why": LONG_WHY[: WHY_LENGTH - 1] + CUT,
                    },
                    {"who": LONG_WHO[1:], "why": LONG_WHY[1:]},
                ],
                "more": 0,
            },
        ),
        ([], {"blockers": [], "more": 0}),  # none named: the fixed text
    ],
)
def test_a_refused_shutdown_s_notice_names_what_blocks_it(
    blockers: list[Blocker], data: dict[str, object]
) -> None:
    async def main() -> None:
        button = PowerButton()
        button.shutdown.refusing = True
        button.shutdown.blockers = blockers
        async with button.running():
            button.press()
            await button.shut_down()
            notice = await next_of(button.notices)
            assert notice == NoticeRequest("system", SHUTDOWN_REFUSED, data, duration=2.0)

    asyncio.run(main())


def test_a_shutdown_the_system_does_not_answer_names_nothing() -> None:
    async def main() -> None:
        button = PowerButton()

        async def unanswered() -> None:
            button.shutdown.asked += 1
            raise ConnectionError("logind did not answer PowerOff")

        button.shutdown.power_off = unanswered  # type: ignore[method-assign]
        async with button.running():
            button.press()
            await button.shut_down()
            notice = await next_of(button.notices)
            assert notice == NoticeRequest(
                "system", SHUTDOWN_REFUSED, {"blockers": [], "more": 0}, duration=2.0
            )

    asyncio.run(main())


def test_a_power_button_that_did_not_open_is_read_once_it_opens() -> None:
    async def main() -> None:
        button = PowerButton(unopened=frozenset({"buttons"}))
        async with button.running():
            button.press()
            button.bus.publish(PortOpened("identity"))
            await asyncio.sleep(3 * WINDOW)
            assert button.shutdown.asked == 0
            button.bus.publish(PortOpened("buttons"))
            await button.shut_down()

    asyncio.run(main())


def test_a_power_button_that_can_no_longer_be_read_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        button = PowerButton()
        reports = button.bus.subscribe(BatteryReport)
        async with button.running():
            button.buttons.lose()
            await until(lambda: "the power button can no longer be read" in caplog.text, TIMEOUT)
            for _ in range(reports.pending):
                await reports.get()
            await next_of(reports)  # the rest of the module goes on

    asyncio.run(main())


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("double_press", 0.0),
        ("double_press", -0.3),
        ("refused_seconds", 0.0),
        ("refused_expression", ""),
        ("refused_blockers", 0),
        ("refused_blockers", 1.5),
        ("refused_blockers", True),
    ],
)
def test_the_power_buttons_settings_are_checked(setting: str, value: object) -> None:
    with pytest.raises(ValueError, match=setting):
        SystemModule(context(Bus(QUEUE), ports()), **{**SETTINGS, setting: value})
