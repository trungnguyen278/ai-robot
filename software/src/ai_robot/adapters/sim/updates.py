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
    InstallError,
    InstallFailed,
    Kept,
    UpdateChannels,
    Updater,
    UpdateRecord,
    channels,
)

log = logging.getLogger(__name__)

STEPS = 10  # how many times the simulated updater says how far it is, after 0


class SimUpdateChannels(UpdateChannels):
    """Channels whose files list the ``releases`` in the settings, by channel: tables of
    a release's fields, as a channel file has them (platform/protocols/updates/
    README.md), checked against its schema, so that a release that the file could not
    hold fails the build. A channel that it names, and that ``channels`` does not, fails
    it too. Tests change a channel's releases (``publish``), make it unreadable, or
    give its copies a time to go stale, as a cache would."""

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
        self.stale_in: float | None = None  # how soon a copy goes stale, as a cache says

    @property
    def channels(self) -> tuple[str, ...]:
        return self._channels

    async def read(self, channel: str) -> ChannelFile | None:
        self.reads.append(channel)
        if channel in self.unreadable:
            log.warning("the simulated %s channel's file cannot be read", channel)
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
    """Installs nothing: it takes ``seconds`` to say that it installed a release,
    telling its progress in steps of a tenth, then fails with ``fails`` if the settings
    name an install's error (``download_failed``, ``invalid_update``, ``install_failed``),
    and restarts nothing. A robot that it updated thus starts again on its old version,
    which the cloud then sees as rolled back. Tests hold an install (``hold``)."""

    def __init__(self, *, seconds: float, fails: str) -> None:
        if not 0 <= seconds < float("inf"):
            raise ValueError("seconds must be at least 0")
        self.seconds = seconds
        self.fails = InstallError(fails) if fails else None
        if self.fails is InstallError.ROLLED_BACK:
            raise ValueError("fails: rolled_back is what a restart finds, not an install")
        self.installed: list[Release] = []  # the releases it was asked to install
        self.restarts = 0
        self.hold = asyncio.Event()  # cleared, an install waits for it before it ends
        self.hold.set()

    async def install(self, release: Release, progress: Callable[[int], None]) -> None:
        self.installed.append(release)
        log.info("the simulated updater installs version %s", release.version)
        for step in range(STEPS + 1):
            progress(step * 100 // STEPS)
            if step < STEPS:
                await asyncio.sleep(self.seconds / STEPS)
        await self.hold.wait()
        if self.fails is not None:
            raise InstallFailed(self.fails)

    async def restart(self) -> None:
        self.restarts += 1
        log.info("the simulated robot would restart into the version it installed now")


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
