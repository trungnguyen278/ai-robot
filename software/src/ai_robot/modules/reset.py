# SPDX-License-Identifier: MIT
"""Reset: the robot's factory reset, from its settings (docs/decisions/0023-factory-reset.md)."""

from __future__ import annotations

import asyncio

from ai_robot.core.checks import positive
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.settings import SettingsHost
from ai_robot.messages import (
    BindingChanged,
    HomeLeft,
    ResetStage,
    Resetting,
    RestartRequested,
    SavesBegan,
    SavesEnded,
    SceneRequest,
    ScreenPriority,
    Setting,
    SettingKind,
    SettingSection,
)
from ai_robot.ports.factory_reset import FactoryReset, ResetRefused, Restart

ACTION = "reset.factory"
SCENE = "reset"  # the screen's scene, which says how the reset goes (protocol/screen)
REFUSED = "refused"  # its state when the system cannot reset the robot now

# What the owner reads before Erase, on a robot that has its identity, and on one whose
# identity did not open, which could neither leave its home nor be set up again
# (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7).
CONFIRM = (
    "The robot forgets its Wi-Fi networks, its name and its settings, and leaves your home.",
    "It then starts as a new robot, to set up again.",
    "This cannot be undone.",
)
CONFIRM_UNIDENTIFIED = (
    "The robot forgets its Wi-Fi networks, its name and its settings.",
    "A part inside it is not responding: until it responds, the robot cannot be set up again.",
    "This cannot be undone.",
)


class ResetModule(Module):
    """Erases the robot when its owner asks, in its settings, and starts it again as a
    new robot.

    - **Asking.** The settings' About section ends with "Reset to factory settings". A
      second screen says what goes and that it cannot be undone, with Cancel and Erase.
      On a robot whose identity did not open, as ``cloud`` says (``BindingChanged``), it
      also says that the robot cannot be set up again as it is.
    - **Refused.** If the system cannot reset the robot now, nothing changes: the screen
      says so for ``note`` seconds, and the owner may ask again
      (docs/decisions/0028-a-second-reset-goes-on.md).
    - **Leaving.** Once the owner erases, the robot keeps that it is resetting
      (``factory_reset``), then ``cloud`` takes it out of its home (``Resetting``,
      ``HomeLeft``), so that the app no longer lists it. Set-up and the settings close
      and stay closed.
    - **Erasing.** It erases even when it could not leave, as it must not depend on the
      network (ETSI EN 303 645, provision 5.11-1); its screen first says, for ``note``
      seconds, to remove the robot in the app. It erases once no module saves any more
      (``SavesEnded``), so that nothing comes back. Then it starts again
      (``RestartRequested``), or the system restarts it.
    - **A save that does not land** within ``saves_timeout`` seconds stops the robot with an
      error, and it erases nothing: the save could land after the erase, as nothing stops
      one that has begun (docs/decisions/0039-the-erase-waits-for-the-saves.md).
    - **Cut short.** A reset cut short, by a power cut or an error, goes on at the next
      start.
    """

    owns = ("factory_reset",)
    needs = ("cloud",)  # which says whether the robot left its home (HomeLeft)

    def __init__(self, ctx: ModuleContext, *, note: float, saves_timeout: float) -> None:
        super().__init__(ctx)
        self.note = positive("note", note)
        self.saves_timeout = positive("saves_timeout", saves_timeout)
        self.reset = self.port("factory_reset", FactoryReset)
        self._left = self.bus.subscribe(HomeLeft)
        self._saves_began = self.bus.subscribe(SavesBegan)
        self._saves_ended = self.bus.subscribe(SavesEnded)
        self._bindings = self.bus.subscribe(BindingChanged)
        self.settings = SettingsHost(self)
        self.settings.add(
            Setting(
                ACTION,
                SettingKind.ACTION,
                SettingSection.ABOUT,
                "Reset to factory settings",
                help="Erases the robot, to give it away or set it up anew",
                confirm="Reset to factory settings?",
                confirm_lines=CONFIRM,
                confirm_label="Erase",
                closes=True,
            ),
            self._on_erase,
        )
        self._asked = asyncio.Event()
        self._began = False  # what says that a reset began is kept

    async def start(self) -> None:
        if await self.reset.pending():
            self.log.warning("a factory reset was cut short: it goes on")
            self._began = True
            self._stage(ResetStage.LEAVING)  # before any module runs: none opens set-up
        else:
            self.settings.offer()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.settings.serve())
            tasks.create_task(self._go())
            tasks.create_task(self._watch_identity())

    async def stop(self) -> None:
        self.settings.close()
        self._left.close()
        self._saves_began.close()
        self._saves_ended.close()
        self._bindings.close()

    async def _watch_identity(self) -> None:
        """Say what a reset would leave, before the owner erases the robot."""
        async for change in self._bindings:
            if not self._began:  # one cut short is not offered again
                lines = CONFIRM if change.robot is not None else CONFIRM_UNIDENTIFIED
                self.settings.change(ACTION, confirm_lines=lines)

    async def _on_erase(self, _: None) -> None:
        self._asked.set()

    async def _go(self) -> None:
        while not self._began:  # a reset cut short goes on at once
            await self._asked.wait()
            self._asked.clear()
            try:
                await self.reset.check()
            except ResetRefused as refusal:
                self.log.warning("the system cannot reset the robot now: %s", refusal)
                await self._refuse()
                continue
            self.log.warning("the owner resets the robot to its factory settings")
            await self.reset.begin()  # before it leaves: a reset cut short goes on
            self._began = True
            self._stage(ResetStage.LEAVING)
        left = await self._left.get()
        if not left.left:
            self.log.warning("the robot could not leave its home: the app may still list it")
            self._stage(ResetStage.NOT_LEFT)
            await asyncio.sleep(self.note)
        self._stage(ResetStage.ERASING)
        await self._wait_for_saves()
        restart = await self.reset.erase()
        if restart is Restart.PROCESS:
            self.bus.publish(RestartRequested())
        else:
            self.log.info("the robot waits for the system to restart it")

    async def _wait_for_saves(self) -> None:
        """Wait until every module that saves what the reset erases has ended its saves,
        as each does once a reset began. Past ``saves_timeout``, the robot stops with an
        error: its process ends only once the save has. Its next start goes on with the reset
        before any module runs (ADR-0023, decision 5): a save made as a module starts, as
        ``updates`` makes, is waited for and erased."""
        saving: set[str] = set()  # the modules that may still save: each said so as it started
        while self._saves_began.pending:
            saving.add((await self._saves_began.get()).owner)
        try:
            async with asyncio.timeout(self.saves_timeout):
                while saving:
                    saving.discard((await self._saves_ended.get()).owner)
        except TimeoutError:
            raise TimeoutError(
                f"the last saves of {', '.join(sorted(saving))} did not land within "
                f"{self.saves_timeout:g} s: the robot erases nothing until its next start"
            ) from None

    async def _refuse(self) -> None:
        """Say, for ``note`` seconds, that the robot cannot reset now."""
        self._show(REFUSED)
        await asyncio.sleep(self.note)
        self.bus.publish(SceneRequest(self.name, None))

    def _stage(self, stage: ResetStage) -> None:
        self.bus.publish(Resetting(stage))
        self._show(stage.value)

    def _show(self, state: str) -> None:
        self.bus.publish(
            SceneRequest(
                self.name, SCENE, {"state": state}, priority=ScreenPriority.ALERT, keep_awake=True
            )
        )
