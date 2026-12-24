# SPDX-License-Identifier: MIT
"""System: the robot's own health, its locale, and its power button."""

from __future__ import annotations

import asyncio
import itertools
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ai_robot.core.checks import positive, within
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.settings import SettingsHost
from ai_robot.messages import (
    BatteryReport,
    ExpressionRequest,
    LocaleApplied,
    LocaleChanged,
    LocaleRequested,
    NoticeRequest,
    PortOpened,
    SceneRequest,
    Setting,
    SettingKind,
    SettingRequested,
    SettingSection,
    SetupRequested,
    WakeReason,
    WakeUp,
)
from ai_robot.ports import (
    BatteryStatus,
    Button,
    ButtonEvent,
    Buttons,
    Color,
    Lights,
    Power,
    Shutdown,
    ShutdownRefused,
    TimeZone,
)
from ai_robot.ports.image import check_color
from ai_robot.ports.shutdown import Blocker

OFF: Color = (0, 0, 0)

CHARGING_SCENE = "charging"
# The notice of a refused shutdown, and the most characters it takes of another program's
# who and why (protocol/screen/vocabulary.json, notices.shutdown_refused): a longer one is
# cut, and ends with CUT, as Windows cuts a reason to show it (ShutdownBlockReasonCreate).
SHUTDOWN_REFUSED = "shutdown_refused"
WHO_LENGTH = 64
WHY_LENGTH = 160
CUT = "\u2026"

# A BCP 47 tag's form, as the protocols take it (ai-platform's schemas, $defs/language).
LANGUAGE_TAG = re.compile(r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*$")
LANGUAGES_SETTING = "system.languages"
TIME_ZONE_SETTING = "system.time_zone"


def _blocker(blocker: Blocker) -> dict[str, str]:
    """``blocker`` as the notice takes it: one of the robot's own locks by its reason,
    another program's by its who and why, cut to their lengths."""
    if blocker.reason is not None:
        return {"reason": blocker.reason}
    return {"who": _cut(blocker.who, WHO_LENGTH), "why": _cut(blocker.why, WHY_LENGTH)}


def _cut(text: str, length: int) -> str:
    """``text``, if it has at most ``length`` characters; else its start and ``CUT``, as
    many characters in all."""
    return text if len(text) <= length else text[: length - len(CUT)] + CUT


def _orders(tags: Sequence[str]) -> list[tuple[str, ...]]:
    """Every order of every set of ``tags``: what the owner can choose."""
    return [
        order for count in range(1, len(tags) + 1) for order in itertools.permutations(tags, count)
    ]


def _joined(languages: Sequence[str]) -> str:
    """The languages setting's value: the tags in order, joined by commas."""
    return ",".join(languages)


class SystemModule(Module):
    """Looks after the robot itself: battery reports, with whether the battery is low,
    the status light, the robot's locale, and its power button.

    It also shows the charging scene for ``charging_scene_seconds`` when the robot is
    plugged in:
    on a change from not charging to charging, not merely on a report that says
    charging (the robot may start on its charger), and an unknown reading changes
    nothing.

    **The locale** (ai-platform ADR-0002): the robot's languages, in the owner's order,
    and its time zone, the system's. It tells both (``LocaleChanged``) once the owner's
    choices are applied, and whenever they change.

    - **Languages** are a setting (docs/decisions/0016): any order of any of the
      languages in ``language_names``, which also gives their names on the panel.
      ``languages`` is the order as shipped.
    - **The time zone** shows on the panel. The app sets it at set-up, with the
      languages (``LocaleRequested``): the robot keeps the languages asked for that it
      supports, in their order, a region falling back to its language (``en-GB`` to
      ``en``), or its own if it supports none; and a time zone it cannot take changes
      nothing.

    **The power button** (docs/decisions/0033-set-up-from-the-power-button.md), its
    presses counted as Android's SingleKeyGestureDetector counts a key's, by the times
    the button changed, not those the robot read it at: a press that goes down within
    ``double_press`` seconds of the last one counted is the next of its series. The
    second opens set-up (``SetupRequested``) at once; one alone shuts the robot down
    ``double_press`` seconds after its release, or at once when a press comes too late
    to count, since nothing can change it then. Presses that follow the second, each
    within that time of the one before, do nothing, and a press held does nothing until
    it is released. A shutdown the system refuses is answered on the screen, for
    ``refused_seconds``: the face shows ``refused_expression``, the robot's cue, and a
    notice says why, with up to ``refused_blockers`` of the programs that block it, in
    their own words, and how many more (docs/decisions/0034). The buttons' port is
    optional: the robot runs without it, and reads the button once it opens, counting
    the presses that came before by their times; one that can no longer be read has
    given the key back to the system, which then shuts the robot down on a press.

    Planned: a clean shutdown on low battery (hardware/README.md, open issue 6), the
    Pi's temperature and throttling.
    """

    owns = ("power", "lights", "time_zone", "buttons", "shutdown")
    optional = ("buttons",)

    def __init__(
        self,
        ctx: ModuleContext,
        *,
        battery_interval: float,
        charging_scene_seconds: float,
        ready_color: list[int],
        low_battery_percent: float,
        language_names: Mapping[str, str],
        languages: list[str],
        double_press: float,
        refused_expression: str,
        refused_seconds: float,
        refused_blockers: int,
    ) -> None:
        super().__init__(ctx)
        self.double_press = positive("double_press", double_press)
        if not refused_expression:
            raise ValueError("refused_expression must name an expression")
        self.refused_expression = refused_expression
        self.refused_seconds = positive("refused_seconds", refused_seconds)
        if (
            isinstance(refused_blockers, bool)
            or not isinstance(refused_blockers, int)
            or refused_blockers < 1
        ):
            raise ValueError(
                f"refused_blockers must be a whole number from 1, got {refused_blockers!r}"
            )
        self.refused_blockers = refused_blockers
        self.battery_interval = positive("battery_interval", battery_interval)
        self.charging_scene_seconds = positive("charging_scene_seconds", charging_scene_seconds)
        self.ready_color = check_color(ready_color)  # the status light while the robot runs
        self.low_battery = within("low_battery_percent", low_battery_percent, 0, 100)
        self.language_names = self._check_names(language_names)
        self.languages = self._check_languages(languages)
        self.power = self.port("power", Power)
        self.lights = self.port("lights", Lights)
        self.time_zone = self.port("time_zone", TimeZone)
        self.buttons = self.port("buttons", Buttons)
        self.shutdown = self.port("shutdown", Shutdown)
        self.zone: str | None = None  # the time zone, once read
        self._charging: bool | None = None  # the last known charging state
        self._requests = self.bus.subscribe(LocaleRequested)
        self._opened = self.bus.subscribe(PortOpened)
        self.settings = SettingsHost(self)
        choices = [
            {
                "const": _joined(order),
                "title": ", then ".join(self.language_names[t] for t in order),
            }
            for order in _orders(list(self.language_names))
        ]
        self.settings.add(
            Setting(
                LANGUAGES_SETTING,
                SettingKind.VALUE,
                SettingSection.LOCALE,
                "Languages",
                _joined(self.languages),
                schema={"oneOf": choices},
                help="It shows the first, and understands each",
            ),
            self._set_languages,
        )

    async def start(self) -> None:
        await self.lights.fill(self.ready_color)
        self.zone = await self.time_zone.current()
        info = Setting(
            TIME_ZONE_SETTING, SettingKind.INFO, SettingSection.LOCALE, "Time zone", self.zone
        )
        self.settings.add(info)
        self.settings.offer()

    async def run(self) -> None:
        await self.settings.apply_pending()  # the owner's languages, before anyone hears them
        self._tell_locale()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._watch_battery())
            tasks.create_task(self._serve_requests())
            tasks.create_task(self.settings.serve())
            tasks.create_task(self._watch_buttons())

    async def stop(self) -> None:
        self._requests.close()
        self._opened.close()
        self.settings.close()
        await self.lights.fill(OFF)

    # ---- health ----

    async def _watch_battery(self) -> None:
        while True:
            status = await self.power.battery()
            self.bus.publish(BatteryReport(status, self.is_low(status)))
            self._watch_charger(status.charging)
            await asyncio.sleep(self.battery_interval)

    def is_low(self, status: BatteryStatus) -> bool | None:
        """Whether the battery is low: at or below ``low_battery_percent`` and not
        charging. ``None`` when the charge is unknown."""
        if status.percent is None:
            return None
        return status.percent <= self.low_battery and status.charging is not True

    def _watch_charger(self, charging: bool | None) -> None:
        if charging is None:
            return
        if charging and self._charging is False:
            self.bus.publish(
                SceneRequest(self.name, CHARGING_SCENE, duration=self.charging_scene_seconds)
            )
        elif not charging and self._charging:
            self.bus.publish(SceneRequest(self.name, None))
        self._charging = charging

    # ---- the power button ----

    async def _watch_buttons(self) -> None:
        """Read the power button, once its port is open, for as long as it can be read."""
        if not self.opened("buttons"):
            async for message in self._opened:
                if message.port == "buttons":
                    break
        self._opened.close()
        try:
            await self._read_buttons()
        except ConnectionError as error:
            self.log.error("the power button can no longer be read: %s", error)

    async def _read_buttons(self) -> None:
        """Count the presses by the times they came, as SingleKeyGestureDetector counts
        a key's (frameworks/base at 1cdfff5,
        services/core/java/com/android/server/policy/SingleKeyGestureDetector.java,
        lines 282-323 and 379-386; read 2026-12-24)."""
        presses = 0  # in the series under way
        last = 0.0  # when the series' last press went down
        down = False
        due: float | None = None  # when a single press acts, once it has been released
        while True:
            event = await self._next(due)
            if due is not None and (event is None or event.time >= due):
                due, presses = None, 0  # its time came with no press before it
                await self._shut_down()
            if event is None or event.button is not Button.POWER:
                continue
            if event.pressed:
                if down:  # the last release was lost: this press starts a series
                    presses = 0
                down = True
                if presses and event.time - last < self.double_press:
                    presses, due = presses + 1, None
                    if presses == 2:
                        self._open_setup()
                else:
                    if due is not None:  # too late to count: the single press stands
                        due = None
                        await self._shut_down()
                    presses = 1
                last = event.time
            elif down:  # a release whose press was lost is no press
                down = False
                if presses == 1:
                    due = event.time + self.double_press

    async def _next(self, due: float | None) -> ButtonEvent | None:
        """The next press or release, or ``None`` once ``due`` has come without one. One
        that came as the time did, which the timeout's cancellation left unread, is
        taken still: its own time says whether it came before."""
        try:
            async with asyncio.timeout_at(due):
                return await self.buttons.event()
        except TimeoutError:
            return self.buttons.event_nowait()

    def _open_setup(self) -> None:
        self.log.info("the power button, pressed twice: set-up opens")
        self.bus.publish(WakeUp(self.name, WakeReason.BUTTON))  # someone is there to look
        self.bus.publish(SetupRequested())

    async def _shut_down(self) -> None:
        self.log.info("the power button, pressed once: the robot shuts down")
        try:
            await self.shutdown.power_off()
        except ConnectionError as error:
            self.log.error("the system did not shut down: %s", error)
            # A system that does not answer names nothing, as one that refuses may.
            blockers = error.blockers if isinstance(error, ShutdownRefused) else ()
            self.bus.publish(WakeUp(self.name, WakeReason.BUTTON))  # someone is there to look
            self.bus.publish(
                ExpressionRequest(self.name, self.refused_expression, duration=self.refused_seconds)
            )
            self.bus.publish(
                NoticeRequest(
                    self.name,
                    SHUTDOWN_REFUSED,
                    self._refused(blockers),
                    duration=self.refused_seconds,
                )
            )

    def _refused(self, blockers: Sequence[Blocker]) -> dict[str, Any]:
        """The refused shutdown's notice: the first ``refused_blockers`` of ``blockers``,
        and how many more."""
        shown = blockers[: self.refused_blockers]
        return {"blockers": [_blocker(item) for item in shown], "more": len(blockers) - len(shown)}

    # ---- the locale ----

    async def _set_languages(self, value: str) -> None:
        self.languages = tuple(value.split(","))  # one of the setting's choices
        self._tell_locale()

    async def _serve_requests(self) -> None:
        async for request in self._requests:
            await self._on_request(request)

    async def _on_request(self, request: LocaleRequested) -> None:
        assert self.zone is not None
        if request.time_zone is not None and request.time_zone != self.zone:
            try:
                await self.time_zone.set(request.time_zone)
            except (ValueError, OSError) as error:
                self.log.warning("cannot take the time zone %r: %s", request.time_zone, error)
                self.bus.publish(
                    LocaleApplied(
                        request.request, self.languages, self.zone, "time_zone", str(error)
                    )
                )
                return
            self.zone = request.time_zone
            self.settings.update(TIME_ZONE_SETTING, self.zone)
            self.log.info("the time zone is now %s", self.zone)
            self._tell_locale()
        languages = self.languages
        if request.languages is not None:
            supported = (self._supported(tag) for tag in request.languages)
            kept = tuple(dict.fromkeys(tag for tag in supported if tag is not None))
            if kept and kept != self.languages:
                languages = kept
                # Kept and applied as the owner's choice, as one made on the panel is.
                self.bus.publish(SettingRequested(LANGUAGES_SETTING, _joined(kept)))
        self.bus.publish(LocaleApplied(request.request, languages, self.zone))

    def _supported(self, tag: str) -> str | None:
        """The language the robot supports for ``tag``: the tag itself, or the language
        its region falls back to (RFC 4647, §3.4), whatever their case."""
        parts = tag.lower().split("-")
        while parts:
            wanted = "-".join(parts)
            for known in self.language_names:
                if known.lower() == wanted:
                    return known
            parts.pop()
        return None

    def _tell_locale(self) -> None:
        if self.zone is not None:
            self.bus.publish(LocaleChanged(self.languages, self.zone))

    # ---- checks ----

    @staticmethod
    def _check_names(names: Mapping[str, str]) -> dict[str, str]:
        if not names:
            raise ValueError("language_names must name at least one language")
        for tag, name in names.items():
            if not LANGUAGE_TAG.match(tag) or not isinstance(name, str) or not name:
                raise ValueError(f"language_names: {tag!r} = {name!r} is not a tag and its name")
        return dict(names)

    def _check_languages(self, languages: list[str]) -> tuple[str, ...]:
        unknown = [tag for tag in languages if tag not in self.language_names]
        if not languages or unknown or len(set(languages)) != len(languages):
            raise ValueError(
                f"languages must be one or more of {', '.join(self.language_names)}, "
                f"each once, got {languages!r}"
            )
        return tuple(languages)
