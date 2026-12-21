# SPDX-License-Identifier: MIT
"""Updates: the robot reads its channel's file, installs what it offers as its owner
allows, and tells the cloud and its owner how its updates go."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from ai_robot import software_version
from ai_robot.core.bus import Message, Subscription
from ai_robot.core.checks import positive
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.releases import ChannelFile, Reader, Release, choose, passes
from ai_robot.core.settings import SettingsHost
from ai_robot.core.tasks import start_task
from ai_robot.core.versions import newer
from ai_robot.messages import (
    BatteryReport,
    BindingChanged,
    CloudStatus,
    InteractionChanged,
    InteractionState,
    Setting,
    SettingKind,
    SettingSection,
    UpdateNoticed,
    UpdateRequested,
    UpdatesChanged,
)
from ai_robot.ports.updates import (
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

# Under way: an install in these states can no longer be cancelled or replaced.
UNDER_WAY = frozenset({InstallState.DOWNLOADING, InstallState.INSTALLING, InstallState.RESTARTING})

# Failures that the same release would meet again: its bundle is not valid, or it did not
# start. The robot takes only a newer version by itself after them (ADR-0014).
LASTING = frozenset({InstallError.INVALID_UPDATE, InstallError.ROLLED_BACK})

M = TypeVar("M", bound=Message)


class UpdatesModule(Module):
    """The robot's updates (docs/decisions/0014-updates.md), as the cloud link has them
    (platform/protocols/cloud/README.md, Updates, Update notices, Update requests and
    Update required) and the update channels (platform/protocols/updates/README.md):

    - **It reads the file** of the channel that it follows every ``check_period``, at
      once when the cloud announces a version that it does not know, when its owner
      moves it to another channel, when the cloud requires an update, and before an
      install starts, but one that the cloud requires. What the file offers, whatever
      its phase, it reports as ``available``.
    - **It installs by itself,** if its owner allows it (``automatic``), the highest
      release that passes and whose phase takes it in, above a version whose install
      its owner cancelled or that failed, when it is idle on its charger
      (ADR-0014, decision 7). An install that its owner asks for waits only for it to be
      idle; one that the cloud requires installs by itself, whatever the switch, the
      phase or a cancel, idle on its charger.
    - **It answers its owner's requests** at once (``UpdateRequested``), with its
      ``update`` as the request leaves it, or a refusal (``UpdatesChanged``).
    - **It keeps** its owner's choices, an install that waits and the last failed one
      across its restarts (``update_record``), and forgets its owner's choices once the
      robot is no longer bound to them.

    The settings' About section shows how the robot's updates go.
    """

    owns = ("update_channels", "updater", "update_record")

    def __init__(
        self, ctx: ModuleContext, *, channel: str, automatic: bool, check_period: float
    ) -> None:
        super().__init__(ctx)
        self.files = self.port("update_channels", UpdateChannels)
        self.updater = self.port("updater", Updater)
        self.record = self.port("update_record", UpdateRecord)
        if channel not in self.files.channels:
            raise ValueError(f"channel: not one of the channels ({', '.join(self.files.channels)})")
        if not isinstance(automatic, bool):
            raise ValueError("automatic must be true or false")
        self.default_channel = channel
        self.default_automatic = automatic
        self.check_period = positive("check_period", check_period)
        self.software = software_version()
        self.kept = Kept()  # the owner's choices and the install, as last kept
        self.file: ChannelFile | None = None  # the followed channel's, as last read
        self.release: Release | None = None  # of the install that waits or is under way
        self.robot_id = ""  # once the cloud module says it: phases need it
        self.idle = True  # in no conversation (InteractionChanged)
        self.charging = False  # on its charger (BatteryReport)
        self.required = False  # the cloud requires an update
        self.update: UpdateState | None = None  # as the cloud sees it, once said
        self._saved: Kept | None = None  # what the record holds
        self._checks = 0  # the periodic reads of the channel's file so far
        self._failed_at = 0  # the periodic reads before the last install failed
        self._stopping = False
        self._lock = asyncio.Lock()  # one change at a time
        self._installing: asyncio.Task[None] | None = None
        self._reads: set[asyncio.Task[Any]] = set()
        self._subscriptions: list[Subscription[Any]] = []
        self._requests = self._subscribe(UpdateRequested)
        self._notices = self._subscribe(UpdateNoticed)
        self._statuses = self._subscribe(CloudStatus)
        self._interactions = self._subscribe(InteractionChanged)
        self._batteries = self._subscribe(BatteryReport)
        self._bindings = self._subscribe(BindingChanged)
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
        self._saved = await self.record.load()
        self.kept = self._settle(self._saved)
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
        if install is None or newer(install.version, self.software):
            if install is not None and install.state in UNDER_WAY:
                # The robot stopped while it installed, or started again on its old version.
                error = (
                    InstallError.ROLLED_BACK
                    if install.state is InstallState.RESTARTING
                    else InstallError.INSTALL_FAILED
                )
                failed = Install(install.version, InstallState.FAILED, install.progress, error)
                kept = dataclasses.replace(kept, install=failed, origin=None)
            return kept
        # The robot runs that version, or a newer one: installed by this install, by hand,
        # or by an install whose start the record could not keep.
        return dataclasses.replace(kept, install=None, origin=None)

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._check())
            tasks.create_task(self._follow(self._requests, self._on_request))
            tasks.create_task(self._follow(self._notices, self._on_notice))
            tasks.create_task(self._follow(self._statuses, self._on_status))
            tasks.create_task(self._follow(self._interactions, self._on_interaction))
            tasks.create_task(self._follow(self._batteries, self._on_battery))
            tasks.create_task(self._follow(self._bindings, self._on_binding))
            tasks.create_task(self.settings.serve())

    async def stop(self) -> None:
        self._stopping = True
        for task in [self._installing, *self._reads]:
            if task is not None:
                task.cancel()
        for subscription in self._subscriptions:
            subscription.close()
        self.settings.close()

    @staticmethod
    async def _follow(
        subscription: Subscription[M], handle: Callable[[M], Awaitable[None]]
    ) -> None:
        async for message in subscription:
            await handle(message)

    # ---- reading the channel's file ----

    async def _check(self) -> None:
        while True:
            self._checks += 1
            await self._read()
            await asyncio.sleep(self.check_period)

    def _read_soon(self, announced: str | None = None) -> None:
        """Read the channel's file now, without holding up what asked for it: after a
        notice of the version ``announced``, if any."""
        reading = self._read() if announced is None else self._read_announced(announced)
        task = start_task(reading, "reading the update channel", self.log)
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)

    async def _read(self) -> ChannelFile | None:
        """Read the channel's file, and choose again from it: the file, once taken."""
        channel = self.channel
        file = await self._fetch(channel)
        async with self._lock:
            if file is None or channel != self.channel:
                return None  # a read that fails changes nothing; nor does another channel's
            self.file = file
            self._review()
            self._publish()
            self._consider()
            await self._keep()
        return file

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

    async def _fetch(self, channel: str) -> ChannelFile | None:
        try:
            return await self.files.read(channel)
        except Exception:
            self.log.exception("cannot read the %s channel's file", channel)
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
        elif free and self.automatic:
            choice = self._own()
            if choice is not None:
                self._queue(choice, Origin.OWN)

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
        waits, or needs not: one that the cloud requires goes on."""
        return self.file is not None or self.kept.origin is Origin.REQUIRED

    def _waiting_for(self) -> WaitingFor | None:
        """What an install that waits needs and lacks: the first of being idle and, but
        for one that its owner asked for, being on its charger (ADR-0014, decision 7)."""
        if not self.idle:
            return WaitingFor.IDLE
        if self.kept.origin is not Origin.OWNER and not self.charging:
            return WaitingFor.CHARGER
        return None

    def _consider(self) -> None:
        """Start the install that waits, if the robot is in a state to."""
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
            return
        self._installing = start_task(
            self._install(self.release, self.kept.origin), "installing an update", self.log
        )

    async def _install(self, release: Release, origin: Origin | None) -> None:
        try:
            if not await self._begin(release, origin):
                return
            try:
                await self.updater.install(release, self._progress)
            except InstallFailed as error:
                await self._fail(release, error.error)
                return
            except Exception:
                self.log.exception("the updater failed to install version %s", release.version)
                await self._fail(release, InstallError.INSTALL_FAILED)
                return
            async with self._lock:
                self.kept = dataclasses.replace(
                    self.kept, install=Install(release.version, InstallState.RESTARTING)
                )
                self._publish()
                await self._keep()
            await self.updater.restart()
        finally:
            async with self._lock:
                self._installing = None
                self._consider()

    async def _begin(self, release: Release, origin: Origin | None) -> bool:
        """Start the install of ``release``, after reading the file again, but for one
        that the cloud requires (Reading the file): whether it started."""
        file = None if origin is Origin.REQUIRED else await self._fetch(self.channel)
        async with self._lock:
            if file is not None and file.channel == self.channel:
                self.file = file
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
            if started:
                installing = Install(release.version, InstallState.INSTALLING, 0)
                self.kept = dataclasses.replace(self.kept, install=installing)
            self._publish()
            await self._keep()
            return started

    def _progress(self, percent: int) -> None:
        install = self.kept.install
        if install is None or install.state is not InstallState.INSTALLING:
            return
        if install.progress != percent:
            self.kept = dataclasses.replace(
                self.kept, install=dataclasses.replace(install, progress=percent)
            )
            self._publish()

    async def _fail(self, release: Release, error: InstallError) -> None:
        async with self._lock:
            install = self.kept.install
            progress = None if install is None else install.progress
            failed = Install(release.version, InstallState.FAILED, progress, error)
            self.release = None
            self.kept = dataclasses.replace(self.kept, install=failed, origin=None)
            self._failed_at = self._checks
            self.log.warning("version %s did not install: %s", release.version, error)
            self._review()
            self._publish()
            await self._keep()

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
                channel = request.channel
                if channel is not None and channel not in self.files.channels:
                    return Refusal.UNKNOWN_CHANNEL
                if request.automatic is not None:
                    self.kept = dataclasses.replace(self.kept, automatic=request.automatic)
                    waiting = install is not None and install.state is InstallState.WAITING
                    if not request.automatic and waiting and origin is Origin.OWN:
                        self._drop()
                if channel is not None:
                    moved = channel != self.channel
                    self.kept = dataclasses.replace(self.kept, channel=channel)
                    if moved:
                        self._moved()
        return None

    async def _on_notice(self, message: UpdateNoticed) -> None:
        notice = message.notice
        if notice.channel != self.channel or not newer(notice.version, self.software):
            return
        if self._lists(notice.version):
            return  # it knows that version already
        self._read_soon(announced=notice.version)

    async def _on_status(self, message: CloudStatus) -> None:
        async with self._lock:
            required, self.required = self.required, message.update_required
            if self.required and not required:
                self.kept = dataclasses.replace(self.kept, skipped=None)
                self._read_soon()  # look for the update at once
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
            self._publish()
            self._consider()

    async def _on_battery(self, message: BatteryReport) -> None:
        async with self._lock:
            self.charging = message.status.charging is True
            self._publish()
            self._consider()

    async def _on_binding(self, message: BindingChanged) -> None:
        async with self._lock:
            self.robot_id = message.robot or ""  # none: whole phases only
            if not message.bound:
                self._forget()
            self._review()
            self._publish()
            self._consider()
            await self._keep()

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
        its release, but one that the cloud requires (Update requests, ``channel``)."""
        self.file = None
        self._read_soon()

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
        )

    async def _keep(self) -> None:
        """Keep what the robot keeps of its updates, across restarts, if it changed: but
        an install's progress, which only the cloud needs."""
        kept, install = self.kept, self.kept.install
        if install is not None and install.state is not InstallState.FAILED:
            kept = dataclasses.replace(kept, install=dataclasses.replace(install, progress=None))
        if kept == self._saved:
            return
        try:
            await self.record.save(kept)
        except OSError as error:
            self.log.error("cannot keep what the robot keeps of its updates: %s", error)
        else:
            self._saved = kept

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


def _highest(*versions: str | None) -> str | None:
    """The highest of ``versions`` that are given, by SemVer's precedence."""
    best = None
    for version in versions:
        if version is not None and (best is None or newer(version, best)):
            best = version
    return best


def _install_text(install: Install) -> str:
    version = install.version
    progress = "" if install.progress is None else f": {install.progress}%"
    match install.state:
        case InstallState.WAITING:
            when = "now" if install.waiting_for is None else WAITS[install.waiting_for]
            return f"Version {version} will install {when}"
        case InstallState.DOWNLOADING:
            return f"Downloading version {version}{progress}"
        case InstallState.INSTALLING:
            return f"Installing version {version}{progress}"
        case InstallState.RESTARTING:
            return f"Restarting into version {version}"
    assert install.error is not None
    return f"Version {version} did not install: {FAILURES[install.error]}"
