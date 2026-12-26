# SPDX-License-Identifier: MIT
"""Simulated update channels and updater, and what the robot keeps of its updates in
memory."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ai_robot.core.releases import ChannelFile, Release, checked
from ai_robot.ports.updates import (
    FileUnread,
    InstallError,
    InstallFailed,
    Kept,
    UpdateChannels,
    Updater,
    UpdateRecord,
    channels,
)

log = logging.getLogger(__name__)


class SimUpdateChannels(UpdateChannels):
    """Channels whose files list the ``releases`` in the settings, by channel: tables of
    a release's fields, as a channel file has them (platform/protocols/updates/
    README.md), checked against its schema, so that a release that the file could not
    hold fails the build. A channel that it names, and that ``channels`` does not, fails
    it too. Tests change a channel's releases (``publish``), make its file one that cannot
    be read (``unreadable``) or that the robot refuses (``refused``), or give its copies a
    time to go stale, as a cache would (``stale_in``)."""

    def __init__(
        self, *, channels: Sequence[str], releases: Mapping[str, Sequence[Mapping[str, Any]]]
    ) -> None:
        self._channels = _channels(channels)
        unknown = sorted(set(releases) - set(self._channels))
        if unknown:
            raise ValueError(f"releases: channels that it cannot follow: {unknown}")
        self.files: dict[str, ChannelFile] = {}
        for channel in self._channels:
            self.publish(channel, releases.get(channel, ()))
        self.reads: list[str] = []  # the channels it was asked to read, in order
        self.unreadable: set[str] = set()  # channels whose file cannot be read
        self.refused: set[str] = set()  # channels whose file the robot refuses
        self.stale_in: float | None = None  # how soon a copy goes stale, as a cache says

    @property
    def channels(self) -> tuple[str, ...]:
        return self._channels

    async def read(self, channel: str) -> ChannelFile | None:
        self.reads.append(channel)
        if channel in self.unreadable:
            raise FileUnread("the simulated file is unreadable")
        if channel in self.refused:
            log.warning("refused the simulated %s channel's file", channel)
            return None
        return dataclasses.replace(self.files[channel], stale_in=self.stale_in)

    def publish(self, channel: str, releases: Sequence[Mapping[str, Any]]) -> None:
        """``channel``'s file lists ``releases`` from now on."""
        data = {"channel": channel, "releases": [dict(release) for release in releases]}
        try:
            self.files[channel] = checked(data, channel)
        except ValueError as error:
            raise ValueError(f"releases of {channel}: {error}") from None


def _channels(names: Sequence[str]) -> tuple[str, ...]:
    if isinstance(names, str) or not names:
        raise ValueError("channels must name at least one channel")
    try:
        return channels(list(names))
    except ValueError as error:
        raise ValueError(f"channels: {error}") from None


class SimUpdater(Updater):
    """Installs nothing. It downloads a release in ``download_seconds``, from what it
    holds of it, and writes it in ``write_seconds``, saying how far each is in ``steps``
    steps; then fails with ``fails`` if the settings name an install's error:
    ``download_failed`` before the download gets anything, ``invalid_update`` once it is
    whole, which deletes it, and ``install_failed`` at the end of the write. It holds one
    release's download, in memory, across pauses, until it is written or discarded.

    It restarts nothing: a robot that it updated thus starts again on its old version,
    which the cloud then sees as rolled back. A write that began before the robot started
    stopped with the robot, as a cut would stop it. Tests hold a write before it ends
    (``hold``), and stop a download once it holds a percent (``stop_at``)."""

    def __init__(
        self, *, download_seconds: float, write_seconds: float, steps: int, fails: str
    ) -> None:
        for name, seconds in (
            ("download_seconds", download_seconds),
            ("write_seconds", write_seconds),
        ):
            if not 0 <= seconds < float("inf"):
                raise ValueError(f"{name} must be at least 0")
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 100:
            raise ValueError(
                "steps must be a whole number from 1 to 100: a step is a percent at least"
            )
        self.download_seconds = download_seconds
        self.write_seconds = write_seconds
        self.steps = steps
        self.fails = InstallError(fails) if fails else None
        if self.fails is InstallError.ROLLED_BACK:
            raise ValueError("fails: rolled_back is what a restart finds, not an install")
        self.held_download: tuple[str, int] | None = None  # its release's version, and percent
        self.downloads: list[Release] = []  # the releases it was asked to download
        self.writes: list[Release] = []  # the releases it was asked to write
        self.discards = 0
        self.restarts = 0
        self.hold = asyncio.Event()  # cleared, a write waits for it before it ends
        self.hold.set()
        self.stop_at: int | None = None  # a download that holds this percent waits there

    def _percents(self, start: int) -> list[int]:
        """The percents that it says, in steps, from ``start``."""
        return [start, *(p for s in range(self.steps + 1) if (p := s * 100 // self.steps) > start)]

    def _holds(self, version: str) -> int:
        held = self.held_download
        return held[1] if held is not None and held[0] == version else 0

    async def held(self, release: Release) -> int:
        return self._holds(release.version)

    async def download(self, release: Release, progress: Callable[[int], None]) -> None:
        self.downloads.append(release)
        log.info("the simulated updater downloads version %s", release.version)
        start = self._holds(release.version)
        self.held_download = release.version, start
        if self.fails is InstallError.DOWNLOAD_FAILED:
            raise InstallFailed(self.fails)
        percents = self._percents(start)
        for index, percent in enumerate(percents):
            if index:
                await asyncio.sleep(self.download_seconds / self.steps)
            self.held_download = release.version, percent
            progress(percent)
            if self.stop_at is not None and percent >= self.stop_at:
                await asyncio.Event().wait()  # until paused
        if self.fails is InstallError.INVALID_UPDATE:
            self.held_download = None
            raise InstallFailed(self.fails)

    async def discard(self) -> None:
        self.discards += 1
        self.held_download = None

    async def write(self, release: Release, progress: Callable[[int], None]) -> None:
        self.writes.append(release)
        if self.held_download != (release.version, 100):
            log.error(
                "the simulated updater holds no whole download of version %s", release.version
            )
            raise InstallFailed(InstallError.INSTALL_FAILED)
        log.info("the simulated updater writes version %s", release.version)
        for index, percent in enumerate(self._percents(0)):
            if index:
                await asyncio.sleep(self.write_seconds / self.steps)
            progress(percent)
        await self.hold.wait()
        if self.fails is InstallError.INSTALL_FAILED:
            raise InstallFailed(self.fails)
        self.held_download = None

    async def written(self, version: str, progress: Callable[[int], None]) -> bool:
        log.info("the simulated write of version %s stopped with the robot", version)
        return False

    async def restart(self) -> None:
        self.restarts += 1
        log.info("the simulated robot would restart into the version it wrote now")


class SimUpdateRecord(UpdateRecord):
    """Starts with nothing kept; forgets on stop."""

    def __init__(self) -> None:
        self.kept = Kept()
        self.saves = 0  # how many times it was asked to keep something

    async def load(self) -> Kept:
        return self.kept

    async def save(self, kept: Kept) -> None:
        self.saves += 1
        self.kept = kept
