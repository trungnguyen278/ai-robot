# SPDX-License-Identifier: MIT
"""The robot's updates: the channels it can follow and their files, the updater that
installs a release, and what the robot keeps of its updates across restarts
(docs/decisions/0014-updates.md). The cloud sees them as the robot's ``update``
(platform/protocols/cloud/README.md, Updates), and relays its owner's requests about them
(the same, Update requests)."""

from __future__ import annotations

import math
import re
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ai_robot.core.releases import ChannelFile, Release
from ai_robot.core.versions import readable
from ai_robot.ports.base import Port

# A channel's name, as the cloud link carries it ($defs/code): stable or beta.
CHANNEL = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_CHANNELS = 16  # the channels that the cloud link carries in ``channels``
MAX_VERSION = 64  # characters in the longest version the cloud link carries ($defs/semver)
# The owner's choices that the robot can hold only as its defaults, in the order that
# ``defaults`` names them (A device that lost its data).
CHOICES = ("channel", "automatic")


class InstallState(StrEnum):
    """Where an install is (platform/protocols/cloud/README.md, Updates)."""

    WAITING = "waiting"  # told to install, it waits for a state it judges safe (SEC-8)
    DOWNLOADING = "downloading"  # it downloads the update, to install it next
    # It writes the update, held whole: straight here when the robot holds it already.
    INSTALLING = "installing"
    RESTARTING = "restarting"  # into the new version, on trial
    FAILED = "failed"  # and its error says why


# The states that an install's progress measures, the only ones that carry it, as only
# waiting carries waiting_for and failed error (Updates, progress, since 3.13; said so
# since 3.14).
MEASURED = frozenset({InstallState.DOWNLOADING, InstallState.INSTALLING})


class InstallError(StrEnum):
    """Why an install failed (platform/protocols/cloud/README.md, Updates)."""

    DOWNLOAD_FAILED = "download_failed"
    INVALID_UPDATE = "invalid_update"  # its signature or digest, or older than the robot's (SEC-11)
    INSTALL_FAILED = "install_failed"
    ROLLED_BACK = "rolled_back"  # the new version did not start: the robot went back


class WaitingFor(StrEnum):
    """Why an install waits (platform/protocols/cloud/README.md, Updates): the first
    state that it needs and that does not hold yet."""

    IDLE = "idle"  # the robot finishes what it does, such as a conversation
    CHARGER = "charger"  # the robot is not on its charger


class Origin(StrEnum):
    """Who chose an install that waits or is under way."""

    OWN = "own"  # the robot, by itself, as its owner allows (automatic)
    OWNER = "owner"  # its owner, who asked from the app
    REQUIRED = "required"  # the cloud requires it (platform/protocols/cloud/README.md)


@dataclass(frozen=True, slots=True)
class Install:
    """An install under way, or the last one, if it failed: the ``version`` it installs,
    in SemVer; its ``state``; why it waits, with ``waiting`` only (``waiting_for``); how
    far it is in that state, in whole percent from 0 to 100, with ``downloading`` and
    ``installing`` only, when the updater knows (``progress``); and, once failed, why
    (``error``)."""

    version: str
    state: InstallState
    progress: int | None = None
    error: InstallError | None = None
    waiting_for: WaitingFor | None = None

    def __post_init__(self) -> None:
        if not is_version(self.version):
            raise ValueError(
                f"an install's version must be SemVer's, of {MAX_VERSION} characters at most"
            )
        object.__setattr__(self, "state", InstallState(self.state))
        if self.error is not None:
            object.__setattr__(self, "error", InstallError(self.error))
        if (self.state is InstallState.FAILED) != (self.error is not None):
            raise ValueError("a failed install, and only one, says why it failed")
        if self.waiting_for is not None:
            object.__setattr__(self, "waiting_for", WaitingFor(self.waiting_for))
            if self.state is not InstallState.WAITING:
                raise ValueError("only an install that waits says what it waits for")
        progress = self.progress
        if progress is not None and (
            isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100
        ):
            raise ValueError("an install's progress is a whole percent, from 0 to 100")
        if progress is not None and self.state not in MEASURED:
            raise ValueError("only an install that downloads or installs says how far it is")


@dataclass(frozen=True, slots=True)
class UpdateState:
    """The robot's updates: the ``channel`` it follows, of those it can follow
    (``channels``, in its configuration's order); whether it installs updates by itself,
    as its owner allows (``automatic``); the newest version its channel offers, in
    SemVer, once the robot has read the channel's file (``available``); and the
    ``install`` under way, or the last one, if it failed; and of its owner's choices,
    ``channel`` and ``automatic``, those that it holds only as its defaults, because it
    lost its data or was never given them (``defaults``, in ``CHOICES``' order)."""

    channel: str
    automatic: bool
    available: str | None = None
    install: Install | None = None
    channels: tuple[str, ...] = ()
    defaults: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not CHANNEL.fullmatch(self.channel):
            raise ValueError("a channel's name is a code: small letters, digits and _")
        if not isinstance(self.automatic, bool):
            raise ValueError("automatic must be true or false")
        if self.available is not None and not is_version(self.available):
            raise ValueError(
                f"an available version must be SemVer's, of {MAX_VERSION} characters at most"
            )
        object.__setattr__(self, "channels", channels(self.channels))
        if self.channels and self.channel not in self.channels:
            raise ValueError("the channel followed is one of the channels")
        defaults = tuple(self.defaults)
        if defaults != tuple(choice for choice in CHOICES if choice in defaults):
            raise ValueError(f"defaults names each of {', '.join(CHOICES)} once at most, in order")
        object.__setattr__(self, "defaults", defaults)


def channels(names: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """``names`` as the channels the robot can follow: codes, each once, and at most
    ``MAX_CHANNELS`` of them, which the cloud link carries."""
    names = tuple(names)
    if not all(isinstance(name, str) and CHANNEL.fullmatch(name) for name in names):
        raise ValueError("a channel's name is a code: small letters, digits and _")
    if len(set(names)) != len(names):
        raise ValueError("each channel is named once")
    if len(names) > MAX_CHANNELS:
        raise ValueError(f"at most {MAX_CHANNELS} channels")
    return names


def is_version(text: object) -> bool:
    """Whether ``text`` is a version that SemVer reads and the cloud link carries: a
    longer one would make the robot's message invalid, and the cloud would end the
    session over it. Anything but text is none, such as a list read from a record."""
    return isinstance(text, str) and len(text) <= MAX_VERSION and readable(text)


# ---- The owner's requests (platform/protocols/cloud/README.md, Update requests) ----


class UpdateAction(StrEnum):
    """What the robot's owner asks, through the cloud."""

    INSTALL = "install"  # install ``version`` now, in a safe state
    CANCEL = "cancel"  # drop the install of ``version`` while it waits
    CONFIGURE = "configure"  # turn automatic updates on or off, follow another channel
    # The cloud's hello gives back the owner's choices that the robot holds only as its
    # defaults: it takes each that it still holds so (A device that lost its data).
    TAKE_BACK = "take_back"


@dataclass(frozen=True, slots=True)
class UpdateRequest:
    """A request of the robot's owner about its updates, which the cloud relays: ``id``
    is unique among the requests the link has received; ``version``, with ``install``
    and ``cancel``; ``automatic``, ``channel`` or both, with ``configure`` and
    ``take_back``."""

    id: str
    action: UpdateAction
    version: str | None = None
    automatic: bool | None = None
    channel: str | None = None


class Refusal(StrEnum):
    """Why the robot does not do what a request asks (platform/protocols/cloud/
    README.md, Update requests; the link's ``error`` codes)."""

    UPDATE_UNAVAILABLE = "update_unavailable"  # not ``available``, and no install of it
    UPDATE_IN_PROGRESS = "update_in_progress"  # an install has started
    UNKNOWN_CHANNEL = "unknown_channel"  # not one of ``channels``
    NOT_SUPPORTED = "not_supported"  # the robot does not update itself
    INTERNAL = "internal"  # the robot could not answer


@dataclass(frozen=True, slots=True)
class UpdateNotice:
    """The cloud tells of a ``version`` that ``channel``'s file offers the robot
    (platform/protocols/cloud/README.md, Update notices). The robot reads the file, and
    never trusts the notice (SEC-11)."""

    channel: str
    version: str


# ---- Ports ----


class FileUnread(Exception):
    """A channel's file could not be read now, as while the robot has no network. The
    message says why, and names neither an address nor a value."""


class UpdateChannels(Port):
    """The update channels that the robot can follow, and their files
    (platform/protocols/updates/README.md), from the addresses in its configuration.
    The robot reads a channel's file itself: RAUC installs a bundle that it is given,
    and has no channels of its own."""

    @property
    @abstractmethod
    def channels(self) -> tuple[str, ...]:
        """The channels that the robot can follow, in its configuration's order."""

    @abstractmethod
    async def read(self, channel: str) -> ChannelFile | None:
        """Read ``channel``'s file now (Reading the file). ``channel`` is one of
        ``channels``. Neither of its two failures changes what the robot knew:

        - ``FileUnread`` is raised when its host did not give it, as while the robot has no
          network: the robot asks again soon.
        - ``None`` is returned for a file that the robot refuses (past its size, not JSON
          that every side can hold, failing ``$defs/from_publisher``, or of another
          channel), which the adapter logs: the robot reads it again at its next check.

        The file says when the copy read goes stale (``stale_in``), if its host says:
        after a notice of a version that the copy does not list, the robot reads once
        more then, since a cache may have held an older copy. A read waits for no
        cache: it takes the copy that it gets."""


class InstallFailed(Exception):
    """An install failed, and ``error`` says why."""

    def __init__(self, error: InstallError) -> None:
        super().__init__(error.value)
        self.error = InstallError(error)


class WrongBundle(Exception):
    """The bundle at a release's address is not the one that its channel's file names, as
    after its publisher signed the release again."""


class Updater(Port):
    """Installs a release in two steps (docs/decisions/0014-updates.md, as
    docs/decisions/0029-download-then-install.md amends it):

    - **It downloads** the release's bundle whole, into a file of its own, which it checks
      against the release's size and SHA-256 (platform/protocols/updates/README.md,
      Trusting an update). It holds one release's download at a time, across pauses and
      restarts, and keeps beside it what it needs to go on from it (ADR-0029, decisions 2
      and 4).
    - **It writes** the file as RAUC installs one, into the slot that is not running,
      after checking its signature, that it is for this robot, and that its version is
      the release's and above the robot's software; the next start then tries that slot.

    RAUC's D-Bus interface starts a write (``InstallBundle``), says how far it is
    (``Progress``) and when it is done (``Completed``), and has no way to stop one: a
    write that has started goes on until it is done or fails
    (https://rauc.readthedocs.io/en/latest/reference.html, read 2026-12-04). The robot
    therefore pauses only a download, and cancels only an install that waits."""

    @abstractmethod
    async def held(self, release: Release) -> int:
        """How much of ``release``'s bundle the robot holds, in whole percent, rounded
        down: 100 once it is whole and checked, so that its install goes straight to the
        write; 0 for none, as when the download held is another release's."""

    @abstractmethod
    async def download(self, release: Release, progress: Callable[[int], None]) -> None:
        """Download what the robot does not hold yet of ``release``'s bundle, telling
        ``progress`` how much it holds, in whole percent, as it changes; a download of
        another bundle takes the place of the one held. Returns once the bundle is whole
        and checked; raises ``InstallFailed`` (``download_failed``, ``invalid_update``)
        if it cannot be. Cancelled, it stops and keeps what it holds: a pause, which the
        next call goes on from.

        ``WrongBundle`` is raised, with nothing held any more, when the address gives
        another bundle than ``release``'s. It judges nothing yet: the file that named the
        bundle may be older than the bundle. The caller reads the channel's file again,
        and asks for the release that it names then. Asked for the same bundle once more,
        the updater downloads it from the start, or raises ``InstallFailed`` at once
        (ADR-0029, decision 2)."""

    @abstractmethod
    async def discard(self) -> None:
        """Delete the download held, whole or not, if any: no install wants it now."""

    @abstractmethod
    async def write(self, release: Release, progress: Callable[[int], None]) -> None:
        """Write ``release``, whose bundle the robot holds whole, telling ``progress`` how
        far the write is, in whole percent, as it changes. Returns once the release is
        written and will start at the next restart, its download deleted; raises
        ``InstallFailed`` (``invalid_update``, ``install_failed``) if it cannot be. A
        write that has begun goes on, even when the call is cancelled."""

    @abstractmethod
    async def written(self, version: str, progress: Callable[[int], None]) -> bool:
        """How the write of ``version``, which began before the robot started, ended
        (ADR-0029, decision 5): it waits for one that still goes on, as when only the
        robot's service restarted, telling ``progress`` how far it is; then whether the
        version is written, to start at the next restart, or ``False`` if a cut, of the
        power or of the updater, stopped the write. Raises ``InstallFailed``
        (``install_failed``) for a write that failed."""

    @abstractmethod
    async def restart(self) -> None:
        """Restart the robot into the release just written, on trial. Raises
        ``InstallFailed`` (``install_failed``) if the system does not restart it."""


@dataclass(frozen=True, slots=True)
class Kept:
    """What the robot keeps of its updates across its restarts: its owner's choices,
    which go with its registration (the ``channel`` it follows, its ``automatic``
    switch, and the version whose install its owner cancelled, ``skipped``), each
    ``None`` while the owner has made none; and the ``install`` that waits, is under way
    or has failed, with who chose it (``origin``), but for a failure.

    Whether it still holds back the installs that it would choose by itself while a
    choice is only its default (``holding``): from its first start or the loss of its
    data, so ``Kept()``, until it reads a cloud's hello or the hold's bound passes, which
    counts from ``holding_since``, in seconds since the epoch, once a synchronized clock
    gave it (A device that lost its data, Before a cloud's hello; ADR-0029, decision 8).
    And the version that it ran last (``software``), so that a robot that went back to
    the version before sees it (Update required, A fallback): ``None`` if none is known,
    as after a run from source, whose version SemVer cannot read. And the version whose
    write a cut stopped once (``cut``), which the robot writes again in its next safe
    state, while that install waits or is under way: a second cut fails it (ADR-0029,
    decision 5)."""

    channel: str | None = None
    automatic: bool | None = None
    skipped: str | None = None
    install: Install | None = None
    origin: Origin | None = None
    holding: bool = True
    holding_since: float | None = None
    software: str | None = None
    cut: str | None = None

    def __post_init__(self) -> None:
        if self.channel is not None and not CHANNEL.fullmatch(self.channel):
            raise ValueError("a channel's name is a code: small letters, digits and _")
        if self.automatic is not None and not isinstance(self.automatic, bool):
            raise ValueError("automatic must be true or false")
        if self.skipped is not None and not is_version(self.skipped):
            raise ValueError("a skipped version must be SemVer's")
        if self.origin is not None:
            object.__setattr__(self, "origin", Origin(self.origin))
        failed = self.install is not None and self.install.state is InstallState.FAILED
        if (self.install is None or failed) != (self.origin is None):
            raise ValueError("an install that waits or is under way, and only one, has an origin")
        if not isinstance(self.holding, bool):
            raise ValueError("holding must be true or false")
        since = self.holding_since
        if since is not None:
            if isinstance(since, bool) or not isinstance(since, int | float):
                raise ValueError("a hold's start is a number of seconds")
            if not (math.isfinite(since) and since >= 0) or not self.holding:
                raise ValueError("only a hold that goes on starts, at a time since the epoch")
        if self.software is not None and not is_version(self.software):
            raise ValueError("the version that the robot ran last must be SemVer's")
        if self.cut is not None and not is_version(self.cut):
            raise ValueError("the version whose write a cut stopped must be SemVer's")


class UpdateRecord(Port):
    """Keeps what the robot keeps of its updates (``Kept``) across its restarts, so that
    its owner's choices and an install that waits stay, and the cloud sees the last
    error (OPS-1). A factory reset erases it."""

    @abstractmethod
    async def load(self) -> Kept:
        """What was last kept; ``Kept()`` if nothing was, or if it cannot be read."""

    @abstractmethod
    async def save(self, kept: Kept) -> None:
        """Keep ``kept``, replacing what was kept, whole or not at all."""
