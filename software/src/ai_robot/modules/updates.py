# SPDX-License-Identifier: MIT
"""Updates: what the robot's updater says, as the cloud and the robot's owner see it."""

from __future__ import annotations

import asyncio
import dataclasses

from ai_robot import software_version
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.settings import SettingsHost
from ai_robot.core.versions import newer
from ai_robot.messages import CloudStatus, Setting, SettingKind, SettingSection, UpdatesChanged
from ai_robot.ports.updates import (
    Install,
    InstallError,
    InstallState,
    Updater,
    UpdateRecord,
    UpdateState,
)

STATUS_SETTING = "updates.status"

# Why an install failed, as the robot's owner reads it on the screen.
FAILURES = {
    InstallError.DOWNLOAD_FAILED: "it could not be downloaded",
    InstallError.INVALID_UPDATE: "it is not a valid update",
    InstallError.INSTALL_FAILED: "it could not be installed",
    InstallError.ROLLED_BACK: "it did not start, so the robot went back",
}


class UpdatesModule(Module):
    """Follows the robot's updater (docs/decisions/0014-updates.md), and tells the cloud
    what it says (``UpdatesChanged``), as the cloud link has it
    (platform/protocols/cloud/README.md, Updates):

    - ``available`` only when it is newer than the robot's software, by SemVer's
      precedence;
    - **a failed install stays,** across the robot's restarts, until another install
      starts, so that the cloud sees the last error (OPS-1). The ``update_record``
      keeps it.

    **Update required** (the same, Update required): when the cloud requires an update
    (``CloudStatus``), the robot shows it, and its updater looks at its channel at once,
    rather than at its next look. The updater installs what it finds as any update: by
    itself, if the owner allows automatic updates, or when the owner asks.

    The settings' About section shows how the robot's updates go.
    """

    owns = ("updater", "update_record")

    def __init__(self, ctx: ModuleContext) -> None:
        super().__init__(ctx)
        self.updater = self.port("updater", Updater)
        self.record = self.port("update_record", UpdateRecord)
        self.software = software_version()
        self.failed: Install | None = None  # the last failed install, until another starts
        self.update: UpdateState | None = None  # as the cloud sees it, once said
        self.required = False  # the cloud requires an update
        self._statuses = self.bus.subscribe(CloudStatus)
        self.settings = SettingsHost(self)

    async def start(self) -> None:
        failed = await self.record.load()
        if failed is not None and not newer(failed.version, self.software):
            # The robot runs that version, or a newer one: it was installed since, by hand,
            # or by an install whose start the record could not keep.
            await self._keep(None)
        else:
            self.failed = failed
        await self._take(await self.updater.state())  # in the robot's first hello
        assert self.update is not None
        about = SettingKind.INFO, SettingSection.ABOUT
        self.settings.add(Setting(STATUS_SETTING, *about, "Updates", self._text(self.update)))
        self.settings.offer()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._follow_updater())
            tasks.create_task(self._follow_cloud())
            tasks.create_task(self.settings.serve())

    async def stop(self) -> None:
        self._statuses.close()
        self.settings.close()

    async def _follow_updater(self) -> None:
        while True:
            await self._take(await self.updater.state())
            self._show()

    async def _follow_cloud(self) -> None:
        async for status in self._statuses:
            if status.update_required == self.required:
                continue
            self.required = status.update_required
            self._show()
            if self.required:
                await self.updater.check()

    async def _take(self, state: UpdateState) -> None:
        """Tell the cloud what the updater says, as the link has it."""
        install = state.install
        if install is not None and install != self.failed:
            failed = install if install.state is InstallState.FAILED else None
            if failed != self.failed:  # once an install fails or starts, not at each step
                await self._keep(failed)
        available = state.available
        if available is not None and not newer(available, self.software):
            available = None  # the robot runs it, or a newer one
        if install is None:
            install = self.failed  # until another install starts
        update = dataclasses.replace(state, available=available, install=install)
        if update != self.update:
            self.update = update
            self.bus.publish(UpdatesChanged(update))

    async def _keep(self, failed: Install | None) -> None:
        """Keep ``failed`` as the last failed install, or that none is, across restarts."""
        self.failed = failed
        try:
            await self.record.save(failed)
        except OSError as error:
            self.log.error("cannot keep the robot's last failed install: %s", error)

    def _show(self) -> None:
        if self.update is not None:
            self.settings.update(STATUS_SETTING, self._text(self.update))

    def _text(self, update: UpdateState) -> str:
        """How the robot's updates go, in a line for its owner."""
        install = update.install
        if install is None:
            text = "No update available"
            if update.available is not None:
                text = f"Version {update.available} available"
        else:
            text = _install_text(install)
        return f"Update required. {text}" if self.required else text


def _install_text(install: Install) -> str:
    version = install.version
    progress = "" if install.progress is None else f": {install.progress}%"
    match install.state:
        case InstallState.WAITING:
            return f"Version {version} waits for a safe moment to install"
        case InstallState.DOWNLOADING:
            return f"Downloading version {version}{progress}"
        case InstallState.INSTALLING:
            return f"Installing version {version}{progress}"
        case InstallState.RESTARTING:
            return f"Restarting into version {version}"
    assert install.error is not None
    return f"Version {version} did not install: {FAILURES[install.error]}"
