# SPDX-License-Identifier: MIT
"""The robot's updater: a bundle downloaded whole, then installed by RAUC, into which logind
restarts the robot (docs/decisions/0014-updates.md; docs/decisions/0029-download-then-install.md).

RAUC lets any user call it (its D-Bus policy, data/de.pengutronix.rauc.conf, 1.15.1). The
restart needs polkit's leave (``adapters/systemd/logind.py``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from ai_robot import software_version
from ai_robot.adapters.dbus import CallError
from ai_robot.adapters.rauc.download import WHOLE, DiskError, Downloader
from ai_robot.adapters.rauc.service import Manifest, Rauc, rauc, refused
from ai_robot.adapters.systemd import logind
from ai_robot.core.checks import count, positive
from ai_robot.core.releases import Release
from ai_robot.core.versions import newer, precedence
from ai_robot.ports.updates import InstallError, InstallFailed, Updater

log = logging.getLogger(__name__)

# GetSlotStatus's words (src/service.c, src/slot.c, src/install.c; RAUC 1.15.1).
INACTIVE = "inactive"  # the state of a slot that the system does not run from
OK, FAILED = "ok", "failed"  # how the last write of a slot ended; "pending" until it does
# Refusals of a bundle by RAUC, each with no install running, that make it not valid.
INSPECTIONS = 2


class _NotWritten(Exception):
    """Why a version is not written, or no restart would follow."""


class RaucUpdater(Updater):
    """Downloads into ``folder``, which RAUC reads too, and has RAUC install from there.

    - **The download's settings** (``room``, ``stall``, ``attempts``, ``retry_delay``,
      ``redirects``) are ``Downloader``'s.
    - **RAUC and logind** are on the D-Bus ``bus``, ``system`` or the address of another bus,
      as the tests use; each has ``timeout`` seconds for an answer. A write takes the time
      that it takes."""

    def __init__(
        self,
        *,
        folder: str,
        room: int,
        stall: float,
        attempts: int,
        retry_delay: float,
        redirects: int,
        bus: str,
        timeout: float,
    ) -> None:
        place = Path(folder).expanduser()
        if not place.is_absolute():  # RAUC, another program, opens the bundle by its path
            raise ValueError("folder must be an absolute path, or one in the home folder (~)")
        if not bus:
            raise ValueError("bus must not be empty")
        self.bus_address = bus
        self.timeout = positive("timeout", timeout)
        self._downloads = Downloader(
            place,
            room=count("room", room),
            stall=positive("stall", stall),
            attempts=count("attempts", attempts),
            retry_delay=positive("retry_delay", retry_delay),
            redirects=count("redirects", redirects),
        )

    async def open(self) -> None:
        await self._downloads.open()

    async def close(self) -> None:
        await self._downloads.close()

    async def held(self, release: Release) -> int:
        return await self._downloads.held(release)

    async def download(self, release: Release, progress: Callable[[int], None]) -> None:
        await self._downloads.download(release, progress)

    async def discard(self) -> None:
        await self._downloads.discard()

    async def write(self, release: Release, progress: Callable[[int], None]) -> None:
        try:
            if await self.held(release) != WHOLE:
                raise _NotWritten("its bundle is no longer whole on the disk")
            await self._can_restart()
            async with rauc(self.bus_address, self.timeout) as service:
                manifest = await self._inspected(service, release)
                await service.install(self._downloads.path, manifest)
                if not await service.ends(progress):
                    raise _NotWritten("RAUC did not install it")
        except (_NotWritten, ConnectionError, DiskError) as error:
            log.error("version %s is not written: %r", release.version, str(error))
            self._downloads.forget()  # the disk may be why
            raise InstallFailed(InstallError.INSTALL_FAILED) from None
        await self._written()

    async def written(self, version: str, progress: Callable[[int], None]) -> bool:
        try:
            while True:
                async with rauc(self.bus_address, self.timeout) as service:
                    if not await service.busy():
                        written = _judged(await service.slots(), version)
                        break
                    if await service.ends(progress) is False:
                        raise _NotWritten("RAUC did not install it")
                # It ended, or RAUC left as it wrote: the slots say which.
        except (_NotWritten, ConnectionError) as error:
            log.error("version %s is not written: %r", version, str(error))
            raise InstallFailed(InstallError.INSTALL_FAILED) from None
        if written:
            await self._written()
        return written

    async def restart(self) -> None:
        try:
            # RAUC armed the trial as the write ended, but a power cut since then disarmed it:
            # a Pi whose power goes loses tryboot's state (Raspberry Pi's documentation,
            # "Fail-safe OS updates", read 2026-12-27).
            async with rauc(self.bus_address, self.timeout) as service:
                await service.try_other()
            await logind.ask(self.bus_address, self.timeout, "Reboot", "b", [False])
        except ConnectionError as error:
            log.error("the robot cannot restart into its update: %r", str(error))
            raise InstallFailed(InstallError.INSTALL_FAILED) from None

    async def _can_restart(self) -> None:
        """``_NotWritten`` unless logind would restart the robot when asked: a write that no
        restart can follow would be made again at each check, for nothing."""
        (answer,) = await logind.ask(self.bus_address, self.timeout, "CanReboot")
        if answer != "yes":
            raise _NotWritten(f"logind would not restart the robot: {answer!r}")

    async def _inspected(self, service: Rauc, release: Release) -> Manifest:
        """The manifest of the bundle downloaded, for ``release``: ``InstallFailed`` if RAUC
        does not trust it, or if it is another update than the channel's file says
        (platform/protocols/updates/README.md, Trusting an update)."""
        manifest = await self._trusted(service, release)
        version = manifest.version  # None if the manifest gives none: not the release's
        if manifest.compatible != await service.compatible():
            why = "it is not for this robot"
        elif version is None or precedence(version) != precedence(release.version):
            why = "it is of another version"
        elif not newer(version, software_version()):
            why = "it is not above the robot's software"
        else:
            return manifest
        log.error("version %s: its bundle is refused: %s", release.version, why)
        raise InstallFailed(InstallError.INVALID_UPDATE)

    async def _trusted(self, service: Rauc, release: Release) -> Manifest:
        """The manifest of the bundle downloaded, once RAUC has checked the bundle. RAUC
        refuses to inspect it while it installs another, whoever asked for that install,
        which may end before ``busy`` asks: a refusal says that the bundle is not valid only
        if it comes again, with no install running each time."""
        error = None
        for _ in range(INSPECTIONS):
            try:
                return await service.inspect(self._downloads.path)
            except CallError as refusal:
                if not refused(refusal) or await service.busy():
                    raise
                error = refusal
        log.error("version %s: RAUC refuses its bundle: %r", release.version, str(error))
        raise InstallFailed(InstallError.INVALID_UPDATE)

    async def _written(self) -> None:
        """The bundle is in its slot: its download goes. One that stays is no failure of the
        install, and the next start deletes it."""
        try:
            await self.discard()
        except DiskError as error:
            log.warning("cannot delete the bundle that is installed: %s", error)


def _judged(slots: list[dict[str, object]], version: str) -> bool:
    """Whether the slots that the system does not run from hold ``version``, whole, by what
    RAUC keeps of their last write, or a cut stopped it. ``_NotWritten`` if the write of one
    failed. RAUC calls a slot ``pending`` before it writes it, and names the new
    bundle's version once it has (src/install.c, ``handle_slot_install_plan``)."""
    others = [slot for slot in slots if slot.get("state") == INACTIVE]
    ends = [slot.get("status") for slot in others if _is(slot.get("bundle.version"), version)]
    if FAILED in ends:
        raise _NotWritten("RAUC says that its write failed")
    return bool(others) and ends == [OK] * len(others)


def _is(other: object, version: str) -> bool:
    return isinstance(other, str) and precedence(other) == precedence(version)
