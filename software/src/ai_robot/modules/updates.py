# SPDX-License-Identifier: MIT
"""Updates: the robot reads its channel's file, installs what it offers as its owner
allows, and tells the cloud and its owner how its updates go."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, TypeVar

from ai_robot import software_version
from ai_robot.core.bus import Message, Subscription
from ai_robot.core.checks import positive
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.releases import Bundle, ChannelFile, Reader, Release, choose, passes
from ai_robot.core.saves import Saves
from ai_robot.core.settings import SettingsHost
from ai_robot.core.tasks import start_task
from ai_robot.core.versions import newer
from ai_robot.messages import (
    BatteryReport,
    BindingChanged,
    CloudStatus,
    InteractionChanged,
    InteractionState,
    Resetting,
    Setting,
    SettingKind,
    SettingSection,
    UpdateNoticed,
    UpdateRequested,
    UpdatesChanged,
)
from ai_robot.ports.clock import Clock
from ai_robot.ports.updates import (
    CHOICES,
    FileUnread,
    Install,
    InstallError,
    InstallFailed,
    InstallState,
    Kept,
    Origin,
    Refusal,
    UpdateAction,
    UpdateChannels,
    Updater,
    UpdateRecord,
    UpdateRequest,
    UpdateState,
    WaitingFor,
    WrongBundle,
    is_version,
)

STATUS_SETTING = "updates.status"

# Why an install failed, as the robot's owner reads it on the screen.
FAILURES = {
    InstallError.DOWNLOAD_FAILED: "it could not be downloaded",
    InstallError.INVALID_UPDATE: "it is not a valid update",
    InstallError.INSTALL_FAILED: "it could not be installed",
    InstallError.ROLLED_BACK: "it did not start, so the robot went back",
}

# What an install waits for, as the robot's owner reads it on the screen.
WAITS = {
    WaitingFor.IDLE: "once the robot is idle",
    WaitingFor.CHARGER: "once the robot is on its charger",
}
# What an install that waits for no state needs, while the robot does not know its release.
UNKNOWN = "once the robot checks for updates again"

# Under way: an install in these states can no longer be cancelled or replaced.
UNDER_WAY = frozenset({InstallState.DOWNLOADING, InstallState.INSTALLING, InstallState.RESTARTING})

WHOLE = 100  # percent of a bundle that the robot holds whole

# Failures that the same release would meet again: its bundle is not valid, or it did not
# start. The robot takes only a newer version by itself after them (ADR-0014).
LASTING = frozenset({InstallError.INVALID_UPDATE, InstallError.ROLLED_BACK})

M = TypeVar("M", bound=Message)


def whole_percent(value: object) -> bool:
    """Whether what the updater said is a whole percent, from 0 to 100."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= WHOLE


@dataclasses.dataclass(frozen=True, slots=True)
class Reading:
    """What a read of a channel's file gave: ``number``, its place among the reads, in the
    order in which they began, and ``file``, or ``None`` if the read failed."""

    number: int
    file: ChannelFile | None


class UpdatesModule(Module):
    """The robot's updates (docs/decisions/0014-updates.md), as the cloud link has them
    (platform/protocols/cloud/README.md, Updates, Update notices, Update requests and
    Update required) and the update channels (platform/protocols/updates/README.md):

    - **It reads the file** of the channel that it follows every ``check_period``, at
      once when the cloud announces a version that it does not know, when its owner
      moves it to another channel, when the cloud requires an update, and before an
      install starts, but one that the cloud requires. One that it could not read, as at
      its start before its network is up, it reads again soon: ``reread_first`` later,
      then twice as long after each, up to ``reread_max``, and from ``reread_first``
      again once a read failed after one that did not. What the file offers, whatever
      its phase, it reports as ``available``.
    - **It installs by itself,** if its owner allows it (``automatic``), the highest
      release that passes and whose phase takes it in, above a version whose install
      its owner cancelled or that failed, when it is idle on its charger
      (ADR-0014, decision 7). An install that its owner asks for waits only for it to be
      idle; one that the cloud requires installs by itself, whatever the switch, the
      phase or a cancel, idle on its charger.
    - **It downloads, then writes:** an install downloads the release whole, then writes
      it, and goes straight to the write when the robot holds it whole already. It pauses
      a download once the robot leaves the state that it judges safe: the install waits
      again, and goes on from what the robot holds once back in that state. A write that
      a cut stopped, it writes again, once (docs/decisions/0029-download-then-install.md,
      decisions 3 and 5; platform/protocols/cloud/README.md, Updates). ``progress``
      counts each of the two from 0 to 100.
    - **It reads the file again** when a release's address gives another bundle than the
      file says, as after its publisher signed it again: the install waits, then goes on
      with the bundle that the file names (the same, decision 2).
    - **It pauses at a factory reset,** which erases the download.
    - **It answers its owner's requests** at once (``UpdateRequested``), with its
      ``update`` as the request leaves it, or a refusal (``UpdatesChanged``).
    - **It keeps** its owner's choices, an install that waits and the last failed one
      across its restarts (``update_record``), and forgets its owner's choices once the
      robot is no longer bound to them. A stop waits for the last save, and so does a
      factory reset, after whose beginning none begins (``Saves``).
    - **It names its defaults:** the choices that it holds only as its defaults, because
      it lost its data or was never given them. From its first start or the loss of its
      data, it installs nothing by itself while it holds one, until it reads a cloud's
      hello (``CloudStatus``), or until ``defaults_hold`` seconds have passed on a
      synchronized ``clock`` since the first check that held a release back; and it takes
      back the choices that the cloud's hello gives (``UpdateAction.TAKE_BACK``)
      (platform/protocols/cloud/README.md, A device that lost its data;
      docs/decisions/0029-download-then-install.md, decision 8).
    - **It sees a fallback:** a robot that starts on an older version than the one it ran
      last went back to the version before, which reports that version as an install
      that failed, ``rolled_back`` (Update required, A fallback).

    The settings' About section shows how the robot's updates go.
    """

    owns = ("update_channels", "updater", "update_record", "clock")

    def __init__(
        self,
        ctx: ModuleContext,
        *,
        channel: str,
        automatic: bool,
        check_period: float,
        reread_first: float,
        reread_max: float,
        defaults_hold: float,
    ) -> None:
        super().__init__(ctx)
        self.files = self.port("update_channels", UpdateChannels)
        self.updater = self.port("updater", Updater)
        self.record = self.port("update_record", UpdateRecord)
        self.clock = self.port("clock", Clock)
        if channel not in self.files.channels:
            raise ValueError(f"channel: not one of the channels ({', '.join(self.files.channels)})")
        if not isinstance(automatic, bool):
            raise ValueError("automatic must be true or false")
        self.default_channel = channel
        self.default_automatic = automatic
        self.check_period = positive("check_period", check_period)
        self.reread_first = positive("reread_first", reread_first)
        self.reread_max = positive("reread_max", reread_max)
        if self.reread_max < self.reread_first:
            raise ValueError("reread_max must not be below reread_first")
        self.defaults_hold = positive("defaults_hold", defaults_hold)
        self.software = software_version()
        self.kept = Kept()  # the owner's choices and the install, as last kept
        self.file: ChannelFile | None = None  # the followed channel's, as last read
        self.release: Release | None = None  # of the install that waits or is under way
        self.robot_id = ""  # once the cloud module says it: phases need it
        self.idle = True  # in no conversation (InteractionChanged)
        self._resetting = False  # a factory reset began (Resetting)
        self.charging = False  # on its charger (BatteryReport)
        self.required = False  # the cloud requires an update
        self.update: UpdateState | None = None  # as the cloud sees it, once said
        self._saved: Kept | None = None  # what the record holds
        self._saves = Saves(self, "what the robot keeps of its updates")
        # The check period that the robot is in, from the first, which begins as it
        # starts: a failure waits for the next, the start's included, so that one found at
        # start is not tried again at once (ADR-0029, decision 5: a second cut fails).
        self._checks = 1
        self._failed_at = 0  # the check period in which the last install failed
        self._stopping = False
        self._lock = asyncio.Lock()  # one change at a time
        self._installing: asyncio.Task[None] | None = None
        self._download: str | None = None  # the version whose download the robot may hold
        self._reads: set[asyncio.Task[Any]] = set()
        # Reads may be under way at once, each numbered as it began: a slow answer to an
        # earlier one is an older copy, and may come last.
        self._begun = 0  # the last read that began
        self._taken = 0  # the read whose file the robot took last
        self._unread = asyncio.Event()  # while its channel's file could not be read last
        # Set as a read fails after one that did not: its rereads start again from the first.
        self._unread_again = asyncio.Event()
        # The bundles that their addresses did not hold, each until the file is read again.
        self._doubted: set[Bundle] = set()
        self._subscriptions: list[Subscription[Any]] = []
        self._requests = self._subscribe(UpdateRequested)
        self._notices = self._subscribe(UpdateNoticed)
        self._statuses = self._subscribe(CloudStatus)
        self._interactions = self._subscribe(InteractionChanged)
        self._batteries = self._subscribe(BatteryReport)
        self._bindings = self._subscribe(BindingChanged)
        self._resets = self._subscribe(Resetting)
        self.settings = SettingsHost(self)

    def _subscribe(self, kind: type[M]) -> Subscription[M]:
        subscription = self.bus.subscribe(kind)
        self._subscriptions.append(subscription)
        return subscription

    @property
    def channel(self) -> str:
        return self.kept.channel or self.default_channel

    @property
    def automatic(self) -> bool:
        return self.default_automatic if self.kept.automatic is None else self.kept.automatic

    # ---- life ----

    async def start(self) -> None:
        self._saves.begin()
        self._saved = await self.record.load()
        self.kept = self._settle(self._saved)
        self._download = self._wanted()
        if self._download is None:
            await self._discard()  # one that no install wants, as one left by a power cut
        await self._keep()
        about = SettingKind.INFO, SettingSection.ABOUT
        self.settings.add(Setting(STATUS_SETTING, *about, "Updates", self._text(self._state())))
        self._publish()  # in the robot's first hello
        self.settings.offer()

    def _settle(self, kept: Kept) -> Kept:
        """What was kept, as the robot that starts now finds it."""
        if kept.channel is not None and kept.channel not in self.files.channels:
            self.log.warning("the channel its owner chose is no longer one it can follow")
            kept = dataclasses.replace(kept, channel=None)
        install = kept.install
        if (
            install is not None
            and install.state in UNDER_WAY
            and newer(install.version, self.software)
        ):
            if install.state is InstallState.DOWNLOADING:
                # A restart pauses a download, which goes on from what the robot holds in
                # its next safe state (ADR-0029, decision 3).
                waits = Install(install.version, InstallState.WAITING)
                kept = dataclasses.replace(kept, install=waits)
            elif install.state is InstallState.RESTARTING:
                # The robot started again on its old version: the new one did not start.
                failed = Install(
                    install.version, InstallState.FAILED, error=InstallError.ROLLED_BACK
                )
                kept = dataclasses.replace(kept, install=failed, origin=None)
            # A write that began: the updater says how it ended (``_written``).
        elif (
            kept.software is not None
            and is_version(self.software)
            and newer(kept.software, self.software)
        ):
            # The version that it ran last stopped starting, and the robot went back to
            # the version before: that version is its last install (Update required).
            self.log.warning("version %s stopped starting: the robot went back", kept.software)
            failed = Install(kept.software, InstallState.FAILED, error=InstallError.ROLLED_BACK)
            kept = dataclasses.replace(kept, install=failed, origin=None)
        elif install is not None and not newer(install.version, self.software):
            # The robot runs that version, or a newer one: installed by this install, by
            # hand, or by an install whose start the record could not keep.
            kept = dataclasses.replace(kept, install=None, origin=None)
        # A run from source has a version that SemVer cannot read: none is known then.
        software = self.software if is_version(self.software) else None
        return dataclasses.replace(kept, software=software)

    async def run(self) -> None:
        install = self.kept.install
        if install is not None and install.state is InstallState.INSTALLING:
            self._installing = start_task(
                self._written(install.version), "settling an update's write", self.log
            )
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._check())
            tasks.create_task(self._reread())
            tasks.create_task(self._follow(self._requests, self._on_request))
            tasks.create_task(self._follow(self._notices, self._on_notice))
            tasks.create_task(self._follow(self._statuses, self._on_status))
            tasks.create_task(self._follow(self._interactions, self._on_interaction))
            tasks.create_task(self._follow(self._batteries, self._on_battery))
            tasks.create_task(self._follow(self._bindings, self._on_binding))
            tasks.create_task(self._follow(self._resets, self._on_reset))
            tasks.create_task(self._saves.serve())
            tasks.create_task(self.settings.serve())

    async def stop(self) -> None:
        self._stopping = True
        for task in [self._installing, *self._reads]:
            if task is not None:
                task.cancel()
        for subscription in self._subscriptions:
            subscription.close()
        self.settings.close()
        await self._saves.close()  # the last change lands, as a choice made just before a stop

    @staticmethod
    async def _follow(
        subscription: Subscription[M], handle: Callable[[M], Awaitable[None]]
    ) -> None:
        async for message in subscription:
            await handle(message)

    # ---- reading the channel's file ----

    async def _check(self) -> None:
        while True:
            await self._read()
            await asyncio.sleep(self.check_period)
            self._checks += 1

    async def _reread(self) -> None:
        """Read the channel's file again while the last read of it could not be done. It
        is no check: a failed install waits for the next one (``_failed``), and so does a
        file that the robot refused (Reading the file). Its waits are counted from the
        first read of a run that failed, whichever did it: one that fails after one that
        did not, even within a wait, starts them again. So does one that did not fail,
        when a read that began after it has."""
        while True:
            await self._unread.wait()
            wait = self.reread_first
            while self._unread.is_set():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(wait):
                        await self._unread_again.wait()
                if self._unread_again.is_set():
                    self._unread_again.clear()
                    wait = self.reread_first
                    continue
                wait = min(2 * wait, self.reread_max)
                if self._unread.is_set():  # no other read was done meanwhile
                    await self._read()

    def _read_soon(self, reading: Coroutine[Any, Any, Any]) -> None:
        """Read the channel's file now, as ``reading`` does, without holding up what asked
        for it."""
        task = start_task(reading, "reading the update channel", self.log)
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)

    async def _read(self) -> ChannelFile | None:
        """Read the channel's file, and choose again from it: the file, if the robot has
        one from this read."""
        reading = await self._fetch(self.channel)
        now = await self._now() if self._holding() else None
        async with self._lock:
            if self._take(reading):
                self._count_hold(now)
                self._review()
                self._publish()
                self._consider()
                await self._keep()
        return reading.file

    def _take(self, reading: Reading) -> bool:
        """Take the file of ``reading`` as the one that the robot chooses from, and say
        whether it did: a read that failed changes nothing, nor does one of a channel that
        the robot left, or one that began before the read taken last."""
        file = reading.file
        if file is None or file.channel != self.channel or reading.number < self._taken:
            return False
        self.file, self._taken = file, reading.number
        return True

    async def _read_announced(self, version: str) -> None:
        """Read the channel's file after a notice of ``version``, and once more when the
        copy read goes stale, if the robot has not heard of that version by then: a cache
        may have held an older copy (Reading the file). Otherwise the next check reads it."""
        file = await self._read()
        if file is None or file.stale_in is None:
            return
        await asyncio.sleep(file.stale_in)
        if file.channel == self.channel and not self._lists(version):
            await self._read()

    def _lists(self, version: str) -> bool:
        """Whether the file read last lists ``version``."""
        return self.file is not None and any(r.version == version for r in self.file.releases)

    async def _read_doubted(self, release: Release) -> None:
        """Read the channel's file again, since the address of ``release`` gave another
        bundle than the file says, and once more when the copy read goes stale, or at the
        next check at the latest, if that copy still names the same bundle: a cache may have
        held the copy from before its publisher signed it again. The install goes on then,
        with the bundle that the file names, or fails if the file cannot be read."""
        file = await self._read()
        if file is not None and file.stale_in is not None and self._names(release):
            await asyncio.sleep(min(file.stale_in, self.check_period))
            file = await self._read()
        async with self._lock:
            self._doubted.discard(release.bundle)
            if file is None and self.release is not None and self.release.bundle == release.bundle:
                self._set_failed(release.version, InstallError.DOWNLOAD_FAILED)
                self._publish()
                await self._keep()
            else:
                self._consider()

    def _names(self, release: Release) -> bool:
        """Whether the file read last names the bundle of ``release``."""
        return self.file is not None and any(r.bundle == release.bundle for r in self.file.releases)

    async def _fetch(self, channel: str) -> Reading:
        self._begun += 1
        number = self._begun
        file, unread = None, False
        try:
            file = await self.files.read(channel)
        except FileUnread as error:
            self.log.warning("cannot read the %s channel's file: %s", channel, error)
            unread = True
        except Exception:
            self.log.exception("cannot read the %s channel's file", channel)
        if channel != self.channel:
            pass  # the robot left it meanwhile: the new one's reads say whether to read again
        elif number == self._begun:  # the last to begin says it
            if unread:
                if not self._unread.is_set():
                    self._unread_again.set()
                self._unread.set()
            else:
                self._unread.clear()
        elif not unread:
            self._unread_again.set()  # if the last to begin failed, it did before this one
        return Reading(number, file)

    async def _now(self) -> float | None:
        """The time, if the robot's clock is synchronized: ``None`` if it is not, or if
        the system cannot say."""
        try:
            return await self.clock.now()
        except Exception as error:
            self.log.warning("cannot tell whether the robot's clock is synchronized: %s", error)
            return None

    def _reader(self) -> Reader:
        return Reader(self.robot_id, self.channel, self.robot.kind, self.robot.model, self.software)

    def _offered(self) -> Release | None:
        """What the file read last offers the robot, whatever its phase: ``available``."""
        return None if self.file is None else choose(self.file, self._reader(), phased=False)

    def _listed(self, version: str) -> Release | None:
        """The release of ``version``, as written, in the file read last, if it passes,
        whatever its phase: an install that its owner asked for keeps it."""
        if self.file is not None:
            reader = self._reader()
            for release in self.file.releases:
                if release.version == version and passes(release, reader):
                    return release
        return None

    # ---- what the robot installs ----

    def _review(self) -> None:
        """Choose again, from the file read last, what the robot installs: an install
        that waits stays only if its release still passes, and the robot queues one that
        it chooses by itself, or that the cloud requires."""
        if self.file is None:
            return
        install, origin = self.kept.install, self.kept.origin
        if install is not None and install.state is InstallState.WAITING:
            match origin:
                case Origin.OWNER:
                    release = self._listed(install.version)
                case Origin.OWN:
                    release = self._own() if self.automatic else None
                case _:
                    release = self._required() or self.release
            if release is None:
                self._drop()
            elif release.version != install.version:
                self._queue(release, origin)
            else:
                self.release = release
        install = self.kept.install
        free = install is None or install.state is InstallState.FAILED
        required = self._required() if self.required else None
        if required is not None:
            waiting = install is not None and install.state is InstallState.WAITING
            if free or (waiting and install.version != required.version):
                self._queue(required, Origin.REQUIRED)
            elif waiting and self.kept.origin is Origin.OWN:
                self.kept = dataclasses.replace(self.kept, origin=Origin.REQUIRED)
        elif free and self.automatic and not self._holding():
            choice = self._own()
            if choice is not None:
                self._queue(choice, Origin.OWN)

    def _holding(self) -> bool:
        """Whether the robot holds back what it would install by itself: while it holds a
        choice only as its default, from its first start or the loss of its data, until it
        reads a cloud's hello or the hold's bound passes (A device that lost its data,
        Before a cloud's hello)."""
        return self.kept.holding and (self.kept.channel is None or self.kept.automatic is None)

    def _count_hold(self, now: float | None) -> None:
        """Count the hold, at a check that read the channel's file at ``now``: from the
        first check that held back a release, and only on a synchronized clock, until
        ``defaults_hold`` has passed (ADR-0029, decision 8)."""
        install = self.kept.install
        free = install is None or install.state is InstallState.FAILED
        if now is None or not (self._holding() and free and self.automatic):
            return
        if self._own() is None:
            return  # nothing that it would install by itself waits on the hold
        since = self.kept.holding_since
        if since is None or since > now:  # the first it holds back; or a clock set ahead
            self.kept = dataclasses.replace(self.kept, holding_since=now)
        elif now - since >= self.defaults_hold:
            self.log.info("no cloud's hello within %g s: the robot updates by itself", now - since)
            self._end_hold()

    def _end_hold(self) -> None:
        """The hold ends, for good: it comes back only with another loss of data."""
        self.kept = dataclasses.replace(self.kept, holding=False, holding_since=None)

    def _own(self) -> Release | None:
        """What the robot installs by itself: of what passes and whose phase takes it in,
        the highest, above a version whose install its owner cancelled, and above one
        whose install failed, but at a later check for a failure that may pass."""
        assert self.file is not None
        above = _highest(self.kept.skipped, self._failed())
        return choose(self.file, self._reader(), phased=True, above=above)

    def _required(self) -> Release | None:
        """What the robot installs when the cloud requires an update: what the file
        offers, whatever its phase and a cancel, above a version whose install failed,
        but at a later check for a failure that may pass."""
        if self.file is None:
            return None
        return choose(self.file, self._reader(), phased=False, above=self._failed())

    def _failed(self) -> str | None:
        """The version of the install that failed, until the robot may try it again by
        itself: never after a failure that the same release would meet again; at the
        next check after one that may pass, such as a download cut."""
        install = self.kept.install
        if install is None or install.state is not InstallState.FAILED:
            return None
        if install.error in LASTING or self._checks == self._failed_at:
            return install.version
        return None

    def _queue(self, release: Release, origin: Origin) -> None:
        self.release = release
        install = Install(release.version, InstallState.WAITING)
        self.kept = dataclasses.replace(self.kept, install=install, origin=origin)

    def _drop(self) -> None:
        self.release = None
        self.kept = dataclasses.replace(self.kept, install=None, origin=None)

    def _known(self) -> bool:
        """Whether the robot knows its channel's file, which passed the install that
        waits, or needs not: one that the cloud requires goes on. While it reads the file
        again for a bundle in doubt, it does not know that install's."""
        if self.release is not None and self.release.bundle in self._doubted:
            return False
        return self.file is not None or self.kept.origin is Origin.REQUIRED

    def _waiting_for(self) -> WaitingFor | None:
        """What an install that waits needs and lacks: the first of being idle and, but
        for one that its owner asked for, being on its charger (ADR-0014, decision 7). A
        robot that resets itself is not idle."""
        if not self.idle or self._resetting:
            return WaitingFor.IDLE
        if self.kept.origin is not Origin.OWNER and not self.charging:
            return WaitingFor.CHARGER
        return None

    def _consider(self) -> bool:
        """Start the install that waits, if the robot is in a state to: whether it did."""
        install = self.kept.install
        if (
            self._stopping
            or install is None
            or install.state is not InstallState.WAITING
            or self.release is None
            or not self._known()
            or self._waiting_for() is not None
            or (self._installing is not None and not self._installing.done())
        ):
            return False
        self._installing = start_task(
            self._install(self.release, self.kept.origin), "installing an update", self.log
        )
        return True

    async def _install(self, release: Release, origin: Origin | None) -> None:
        try:
            state = await self._begin(release, origin)
            if state is None:
                return
            if state is InstallState.DOWNLOADING and not await self._downloaded(release):
                return
            progress = functools.partial(self._progress, InstallState.INSTALLING)
            try:
                await self.updater.write(release, progress)
            except InstallFailed as error:
                await self._fail(release.version, error.error)
                return
            except Exception:
                self.log.exception("the updater failed to write version %s", release.version)
                await self._fail(release.version, InstallError.INSTALL_FAILED)
                return
            await self._restart(release.version)
        finally:
            await self._done()

    async def _begin(self, release: Release, origin: Origin | None) -> InstallState | None:
        """Start the install of ``release``, after reading the file again, but for one
        that the cloud requires (Reading the file): with its download, from what the robot
        holds of it, or straight with its write, if the robot holds it whole. The state
        that it started in; ``None`` if it did not start."""
        reading = None if origin is Origin.REQUIRED else await self._fetch(self.channel)
        held = await self._held(release)
        async with self._lock:
            if reading is not None and self._take(reading):
                self._review()
            install = self.kept.install
            started = (
                install is not None
                and install.state is InstallState.WAITING
                and install.version == release.version
                and self.release == release
                and self._known()
                and self._waiting_for() is None
            )
            state = None
            if started:
                if held == WHOLE:
                    state, begun = InstallState.INSTALLING, 0
                else:
                    state, begun = InstallState.DOWNLOADING, held
                self.kept = dataclasses.replace(
                    self.kept, install=Install(release.version, state, begun)
                )
            self._publish()
            await self._keep()
            return state

    async def _held(self, release: Release) -> int:
        """How much of ``release``'s bundle the robot holds, in whole percent: none if the
        updater cannot say."""
        try:
            held = await self.updater.held(release)
        except Exception:
            self.log.exception("cannot tell how much of version %s it holds", release.version)
            return 0
        if not whole_percent(held):
            self.log.error("the updater says no whole percent of version %s", release.version)
            return 0
        return held

    async def _downloaded(self, release: Release) -> bool:
        """Download ``release`` whole, then go on to its write: whether it did. A pause
        cancels it."""
        progress = functools.partial(self._progress, InstallState.DOWNLOADING)
        try:
            await self.updater.download(release, progress)
        except InstallFailed as error:
            await self._fail(release.version, error.error)
            return False
        except WrongBundle:
            # Before anything is awaited: the next install to start sees the doubt.
            self._doubted.add(release.bundle)
            self._read_soon(self._read_doubted(release))
            await self._doubt(release)
            return False
        except Exception:
            self.log.exception("the updater failed to download version %s", release.version)
            await self._fail(release.version, InstallError.DOWNLOAD_FAILED)
            return False
        async with self._lock:
            install = self.kept.install
            whole = (
                install is not None
                and install.state is InstallState.DOWNLOADING
                and install.version == release.version
            )
            if whole:
                writes = Install(release.version, InstallState.INSTALLING, 0)
                self.kept = dataclasses.replace(self.kept, install=writes)
                self._publish()
                await self._keep()
            return whole

    async def _doubt(self, release: Release) -> None:
        """The address of ``release`` gave another bundle: its install waits until the
        channel's file is read again (``_read_doubted``)."""
        async with self._lock:
            waits = Install(release.version, InstallState.WAITING)
            self.kept = dataclasses.replace(self.kept, install=waits)
            self._publish()
            await self._keep()

    async def _written(self, version: str) -> None:
        """Settle the write of ``version`` that began before the robot started (ADR-0029,
        decision 5): written, the robot restarts into it; stopped by a cut, it writes it
        again in its next safe state, once."""
        try:
            progress = functools.partial(self._progress, InstallState.INSTALLING)
            try:
                written = await self.updater.written(version, progress)
            except InstallFailed as error:
                await self._fail(version, error.error)
                return
            except Exception:
                self.log.exception("cannot tell how the write of version %s ended", version)
                await self._fail(version, InstallError.INSTALL_FAILED)
                return
            if written:
                await self._restart(version)
            else:
                await self._cut(version)
        finally:
            await self._done()

    async def _cut(self, version: str) -> None:
        """A cut stopped the write of ``version``: the install waits again, which writes it
        again from what the robot holds, but fails once a cut stopped it before (Updates,
        A pause)."""
        if self.kept.cut == version:
            self.log.warning("a cut stopped the write of version %s once more", version)
            await self._fail(version, InstallError.INSTALL_FAILED)
            return
        async with self._lock:
            self.log.warning("a cut stopped the write of version %s: it writes it again", version)
            waits = Install(version, InstallState.WAITING)
            self.kept = dataclasses.replace(self.kept, install=waits, cut=version)
            # Its release, from the file read last: a read while the write went on, as the
            # start's, chose none for an install under way.
            self._review()
            self._publish()
            await self._keep()

    async def _restart(self, version: str) -> None:
        """``version`` is written: the robot restarts into it, on trial. A restart that the
        system refuses fails the install: left restarting, it would count as rolled back at
        the next start, and that version would never be tried again."""
        async with self._lock:
            restarts = Install(version, InstallState.RESTARTING)
            self.kept = dataclasses.replace(self.kept, install=restarts)
            self._publish()
            await self._keep()
        try:
            await self.updater.restart()
        except InstallFailed as error:
            await self._fail(version, error.error)
        except Exception:
            self.log.exception("the updater failed to restart into version %s", version)
            await self._fail(version, InstallError.INSTALL_FAILED)

    async def _done(self) -> None:
        """The install's task ends: another may start."""
        async with self._lock:
            self._installing = None
            self._consider()

    def _progress(self, state: InstallState, percent: int) -> None:
        """How far the install is in ``state``, while it is there: told only as it rises,
        so at most 101 times each time the install enters a state, whatever the updater
        says (Updates, ``progress``). What is no whole percent is left out, since raising
        would go into the updater's own code, as a signal's handler."""
        install = self.kept.install
        if install is None or install.state is not state:
            return
        if not whole_percent(percent):
            self.log.error("the updater tells no whole percent of how far it is")
            return
        if install.progress is None or percent > install.progress:
            self.kept = dataclasses.replace(
                self.kept, install=dataclasses.replace(install, progress=percent)
            )
            self._publish()

    def _pause(self) -> None:
        """Pause a download once the robot is no longer in the state that it judges safe:
        the updater keeps what it holds, and the install waits again, to go on from there
        (ADR-0029, decision 3; Updates, A pause)."""
        install = self.kept.install
        if (
            install is None
            or install.state is not InstallState.DOWNLOADING
            or self._waiting_for() is None
        ):
            return
        if self._installing is not None:
            self._installing.cancel()
        self.log.info("the download of version %s pauses", install.version)
        self.kept = dataclasses.replace(
            self.kept, install=Install(install.version, InstallState.WAITING)
        )

    async def _fail(self, version: str, error: InstallError) -> None:
        async with self._lock:
            self._set_failed(version, error)
            self._publish()
            await self._keep()

    def _set_failed(self, version: str, error: InstallError) -> None:
        """The install of ``version`` failed: the robot chooses again."""
        # Its progress counted a state that it has left (Updates, ``progress``).
        failed = Install(version, InstallState.FAILED, error=error)
        self.release = None
        self.kept = dataclasses.replace(self.kept, install=failed, origin=None)
        self._failed_at = self._checks
        self.log.warning("version %s did not install: %s", version, error)
        self._review()

    # ---- what the robot hears ----

    async def _on_request(self, message: UpdateRequested) -> None:
        request = message.request
        async with self._lock:
            refused = self._apply(request)
            if refused is None:
                self._review()
            self._publish(answers=request.id, refused=refused)
            self._consider()
            await self._keep()

    def _apply(self, request: UpdateRequest) -> Refusal | None:
        """Do what ``request`` asks (platform/protocols/cloud/README.md, Update
        requests), or say why not."""
        install, origin = self.kept.install, self.kept.origin
        mine = install is not None and install.version == request.version
        match request.action:
            case UpdateAction.INSTALL:
                if mine and install.state is not InstallState.FAILED:
                    if origin is Origin.OWN:  # it waits: now its owner asks for it
                        self.kept = dataclasses.replace(self.kept, origin=Origin.OWNER)
                    return None
                if install is not None and install.state in UNDER_WAY:
                    return Refusal.UPDATE_IN_PROGRESS
                release = self._offered()
                if release is None or release.version != request.version:
                    return Refusal.UPDATE_UNAVAILABLE
                self._queue(release, Origin.OWNER)
                self.kept = dataclasses.replace(self.kept, skipped=None)
            case UpdateAction.CANCEL:
                if not mine:
                    return None
                if install.state in UNDER_WAY:
                    return Refusal.UPDATE_IN_PROGRESS
                if install.state is InstallState.WAITING and origin is not Origin.REQUIRED:
                    self._drop()
                    self.kept = dataclasses.replace(self.kept, skipped=request.version)
            case UpdateAction.CONFIGURE:
                if request.channel is not None and request.channel not in self.files.channels:
                    return Refusal.UNKNOWN_CHANNEL
                self._configure(request.channel, request.automatic)
            case UpdateAction.TAKE_BACK:
                # Of what the cloud's hello gives, each choice that the robot still holds
                # only as its default; a channel that it cannot follow leaves its own, still
                # a default (A device that lost its data). The hello ends the hold.
                channel = request.channel
                if self.kept.channel is not None or channel not in self.files.channels:
                    channel = None
                automatic = request.automatic if self.kept.automatic is None else None
                self._configure(channel, automatic)
                self._end_hold()
        return None

    def _configure(self, channel: str | None, automatic: bool | None) -> None:
        """Take the owner's ``channel`` and ``automatic`` switch, each if given, as
        ``update.configure`` sets them (Update requests)."""
        install, origin = self.kept.install, self.kept.origin
        if automatic is not None:
            self.kept = dataclasses.replace(self.kept, automatic=automatic)
            waiting = install is not None and install.state is InstallState.WAITING
            if not automatic and waiting and origin is Origin.OWN:
                self._drop()
        if channel is not None:
            moved = channel != self.channel
            self.kept = dataclasses.replace(self.kept, channel=channel)
            if moved:
                self._moved()

    async def _on_notice(self, message: UpdateNoticed) -> None:
        notice = message.notice
        if notice.channel != self.channel or not newer(notice.version, self.software):
            return
        if self._lists(notice.version):
            return  # it knows that version already
        self._read_soon(self._read_announced(notice.version))

    async def _on_status(self, message: CloudStatus) -> None:
        async with self._lock:
            if message.online and self.kept.holding:
                self._end_hold()  # the robot has read a cloud's hello
            required, self.required = self.required, message.update_required
            if self.required and not required:
                self.kept = dataclasses.replace(self.kept, skipped=None)
                self._read_soon(self._read())  # look for the update at once
            install = self.kept.install
            if (
                message.online
                and not self.required
                and self.kept.origin is Origin.REQUIRED
                and install is not None
                and install.state is InstallState.WAITING
            ):
                # The cloud takes the robot's software again: what waits is the robot's
                # own choice now, which its switch and a cancel govern.
                self.kept = dataclasses.replace(self.kept, origin=Origin.OWN)
            self._review()
            self._publish()
            self._show()
            self._consider()
            await self._keep()

    async def _on_interaction(self, message: InteractionChanged) -> None:
        async with self._lock:
            self.idle = message.state is InteractionState.IDLE
            self._changed()
            await self._keep()

    async def _on_battery(self, message: BatteryReport) -> None:
        async with self._lock:
            self.charging = message.status.charging is True
            self._changed()
            await self._keep()

    def _changed(self) -> None:
        """The robot's state changed: a download pauses outside the state that the robot
        judges safe, and the install that waits starts in it. One that starts says nothing
        until it has read the file again, and then how it starts, as the cloud link's
        examples number its reports (platform/protocols/cloud/examples/update.json)."""
        self._pause()
        if not self._consider():
            self._publish()

    async def _on_binding(self, message: BindingChanged) -> None:
        async with self._lock:
            self.robot_id = message.robot or ""  # none: whole phases only
            if not message.bound:
                self._forget()
            self._review()
            self._publish()
            self._consider()
            await self._keep()

    async def _on_reset(self, _: Resetting) -> None:
        async with self._lock:
            self._resetting = True
            self._changed()

    def _forget(self) -> None:
        """The robot is no longer bound to its owner: their choices go with their
        registration (platform/protocols/cloud/README.md, Update requests)."""
        old = self.channel
        install = self.kept.install
        if self.kept.origin is Origin.OWNER and install and install.state is InstallState.WAITING:
            self._drop()
        self.kept = dataclasses.replace(self.kept, channel=None, automatic=None, skipped=None)
        if self.channel != old:
            self._moved()

    def _moved(self) -> None:
        """The robot follows another channel now: what the old one offered is not
        available, and an install that waits starts only once the new one's file passes
        its release, but one that the cloud requires (Update requests, ``channel``). Nor do
        the old one's failed reads count: the waits before the new one's start again."""
        self.file = None
        self._unread.clear()
        self._read_soon(self._read())

    # ---- what the robot says ----

    def _publish(self, *, answers: str | None = None, refused: Refusal | None = None) -> None:
        """Tell the cloud the robot's updates, if they changed, or to answer a request."""
        update = self._state()
        if update == self.update and answers is None:
            return
        changed = update != self.update
        self.update = update
        self.bus.publish(UpdatesChanged(update, answers, refused))
        if changed:
            self._show()

    def _state(self) -> UpdateState:
        """The robot's updates, as the cloud sees them."""
        install = self.kept.install
        if install is not None and install.state is InstallState.WAITING:
            install = dataclasses.replace(install, waiting_for=self._waiting_for())
        offer = self._offered()
        return UpdateState(
            self.channel,
            self.automatic,
            None if offer is None else offer.version,
            install,
            self.files.channels,
            tuple(name for name in CHOICES if getattr(self.kept, name) is None),
        )

    async def _keep(self) -> None:
        """Keep what the robot keeps of its updates, across restarts, if it changed. Then
        let go of a download that no install wants."""
        cut, install = self.kept.cut, self.kept.install
        if cut is not None and (
            install is None
            or install.version != cut
            or install.state in (InstallState.FAILED, InstallState.RESTARTING)
        ):
            self.kept = dataclasses.replace(self.kept, cut=None)  # that install has ended
        if self._to_keep() != self._saved:
            await self._saves.run(self._save)
        wanted = self._wanted()
        if self._download is not None and wanted != self._download:
            await self._discard()
        self._download = wanted

    def _to_keep(self) -> Kept:
        """What the record is to hold: all but an install's progress, which only the cloud
        needs."""
        if self.kept.install is None:
            return self.kept
        install = dataclasses.replace(self.kept.install, progress=None)
        return dataclasses.replace(self.kept, install=install)

    async def _save(self) -> None:
        kept = self._to_keep()
        try:
            await self.record.save(kept)
        except OSError as error:
            self.log.error("cannot keep what the robot keeps of its updates: %s", error)
        else:
            self._saved = kept

    def _wanted(self) -> str | None:
        """The version whose download the robot keeps (ADR-0029, decision 4): that of the
        install that waits or is under way; or of one that failed in a way that the next
        check may try again, while the robot may install it by itself and the file read
        last still offers it."""
        install = self.kept.install
        if install is None:
            return None
        if install.state is not InstallState.FAILED:
            return install.version
        if install.error in LASTING or not (self.automatic or self.required):
            return None
        if self.file is not None and self._listed(install.version) is None:
            return None
        return install.version

    async def _discard(self) -> None:
        try:
            await self.updater.discard()
        except Exception:
            self.log.exception("cannot delete the download that no install wants")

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
            text = _install_text(install, known=self._known())
        return f"Update required. {text}" if self.required else text


def _highest(*versions: str | None) -> str | None:
    """The highest of ``versions`` that are given, by SemVer's precedence."""
    best = None
    for version in versions:
        if version is not None and (best is None or newer(version, best)):
            best = version
    return best


def _install_text(install: Install, *, known: bool) -> str:
    version = install.version
    progress = "" if install.progress is None else f": {install.progress}%"
    match install.state:
        case InstallState.WAITING:
            when = "now" if known else UNKNOWN
            if install.waiting_for is not None:
                when = WAITS[install.waiting_for]
            return f"Version {version} will install {when}"
        case InstallState.DOWNLOADING:
            return f"Downloading version {version}{progress}"
        case InstallState.INSTALLING:
            return f"Installing version {version}{progress}"
        case InstallState.RESTARTING:
            return f"Restarting into version {version}"
    assert install.error is not None
    return f"Version {version} did not install: {FAILURES[install.error]}"
