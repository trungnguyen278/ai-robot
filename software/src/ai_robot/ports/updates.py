# SPDX-License-Identifier: MIT
"""The robot's updater: the channel it follows, what that channel offers, and the install
under way (docs/decisions/0014-updates.md). The cloud sees them as the robot's
``update`` (platform/protocols/cloud/README.md, Updates)."""

from __future__ import annotations

import re
from abc import abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from ai_robot.core.versions import readable
from ai_robot.ports.base import Port

# A channel's name, as the cloud link carries it ($defs/code): stable or beta.
CHANNEL = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_VERSION = 64  # characters in the longest version the cloud link carries ($defs/semver)


class InstallState(StrEnum):
    """Where an install is (platform/protocols/cloud/README.md, Updates)."""

    WAITING = "waiting"  # told to install, it waits for a state it judges safe (SEC-8)
    DOWNLOADING = "downloading"  # it downloads the update, to install it next
    INSTALLING = "installing"  # it installs it: the robot streams it, so it starts here
    RESTARTING = "restarting"  # into the new version, on trial
    FAILED = "failed"  # and its error says why


class InstallError(StrEnum):
    """Why an install failed (platform/protocols/cloud/README.md, Updates)."""

    DOWNLOAD_FAILED = "download_failed"
    INVALID_UPDATE = "invalid_update"  # its signature or digest, or older than the robot's (SEC-11)
    INSTALL_FAILED = "install_failed"
    ROLLED_BACK = "rolled_back"  # the new version did not start: the robot went back


@dataclass(frozen=True, slots=True)
class Install:
    """An install under way, or the last one, if it failed: the ``version`` it installs,
    in SemVer; its ``state``; how far it is, in whole percent from 0 to 100, when the
    updater knows (``progress``); and, once failed, why (``error``)."""

    version: str
    state: InstallState
    progress: int | None = None
    error: InstallError | None = None

    def __post_init__(self) -> None:
        if not _version(self.version):
            raise ValueError(
                f"an install's version must be SemVer's, of {MAX_VERSION} characters at most"
            )
        object.__setattr__(self, "state", InstallState(self.state))
        if self.error is not None:
            object.__setattr__(self, "error", InstallError(self.error))
        if (self.state is InstallState.FAILED) != (self.error is not None):
            raise ValueError("a failed install, and only one, says why it failed")
        progress = self.progress
        if progress is not None and (
            isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100
        ):
            raise ValueError("an install's progress is a whole percent, from 0 to 100")


@dataclass(frozen=True, slots=True)
class UpdateState:
    """The robot's updates: the ``channel`` it follows; whether it installs updates by
    itself, as its owner allows (``automatic``); the newest version its channel offers,
    in SemVer, once the updater has looked (``available``); and the ``install`` under way,
    or the last one, if it failed."""

    channel: str
    automatic: bool
    available: str | None = None
    install: Install | None = None

    def __post_init__(self) -> None:
        if not CHANNEL.fullmatch(self.channel):
            raise ValueError("a channel's name is a code: small letters, digits and _")
        if not isinstance(self.automatic, bool):
            raise ValueError("automatic must be true or false")
        if self.available is not None and not _version(self.available):
            raise ValueError(
                f"an available version must be SemVer's, of {MAX_VERSION} characters at most"
            )


def _version(text: str) -> bool:
    """Whether ``text`` is a version that SemVer reads and the cloud link carries: a
    longer one would make the robot's message invalid, and the cloud would end the
    session over it."""
    return len(text) <= MAX_VERSION and readable(text)


class Updater(Port):
    """The robot's updater (docs/decisions/0014-updates.md): it follows an update
    channel, looks at what it offers, and installs whole signed images with RAUC: by
    itself in a safe state, if its owner allows it, or when told. A version its channel
    offers that ``UpdateState`` or ``Install`` refuses, it logs, and neither offers nor
    installs."""

    @abstractmethod
    async def state(self) -> UpdateState:
        """Wait for the updater's next state: its state at once, the first time, then
        each change."""

    @abstractmethod
    async def check(self) -> None:
        """Look at what the channel offers now, rather than at the next look: the cloud
        requires an update (platform/protocols/cloud/README.md, Update required). What it
        finds comes from ``state``; a failure to look is the updater's to log."""


class UpdateRecord(Port):
    """Keeps the robot's last failed install across its restarts, until another install
    starts, so that the cloud sees the last error (OPS-1). A factory reset erases it."""

    @abstractmethod
    async def load(self) -> Install | None:
        """The failed install last kept; ``None`` if none was, or if it cannot be read."""

    @abstractmethod
    async def save(self, failed: Install | None) -> None:
        """Keep ``failed``, or that none is, replacing what was kept, whole or not at all."""
