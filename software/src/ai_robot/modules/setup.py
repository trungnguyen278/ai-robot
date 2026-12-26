# SPDX-License-Identifier: MIT
"""Set-up: the owner sets the robot up from the app, over Bluetooth LE
(platform/protocols/setup/README.md; docs/decisions/0015-set-up.md)."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from collections.abc import Awaitable
from enum import Enum
from typing import Any, TypeVar

from ai_robot import software_version
from ai_robot.core.checks import positive
from ai_robot.core.config import platform_dir
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.saves import Saves
from ai_robot.core.settings import SettingsHost
from ai_robot.core.setup_session import (
    ATTEMPTS_MOST,
    CODE_DIGITS,
    DISCRIMINATOR_DIGITS,
    JOIN_MOST,
    SSID_BYTES,
    Ended,
    Messages,
    Refusal,
    Secret,
    Session,
    SetupSchema,
    Stage,
    draw_discriminator,
    new_secret,
    setup_string,
    ssid_bytes,
    ssid_fields,
)
from ai_robot.core.tasks import start_task
from ai_robot.messages import (
    BindingChanged,
    LocaleApplied,
    LocaleChanged,
    LocaleRequested,
    RegistrationRequested,
    RegistrationSigned,
    Resetting,
    SceneRequest,
    ScreenPriority,
    ScreenTouched,
    Setting,
    SettingKind,
    SettingSection,
    SettingsOpened,
    SetupChanged,
    SetupOpenRequested,
    SetupRequested,
)
from ai_robot.ports.cloud import SetupRequest
from ai_robot.ports.network import (
    JoinError,
    Network,
    NetworkState,
    NetworkStatus,
    Security,
    shown_name,
)
from ai_robot.ports.setup import Connected, Received, SetupKept, SetupLink, SetupRecord

SCENE = "setup"  # the screen's set-up scene (protocol/screen/vocabulary.json)
LINK_LENGTH = 256  # characters the scene's link may have, as in the vocabulary
MAX_NETWORKS = 50  # fixed by the protocol: the networks an answer lists, at most
LINK_PLACEHOLDER = "{setup}"  # where the setting link takes the set-up string
T = TypeVar("T")

_NOTHING_YET = object()  # what the screen was asked to show before anything


class Opened(Enum):
    """Why set-up is open, as long as nobody has asked for it since."""

    ASKED = "asked"  # someone asked: on the robot, from the app, or with a tap
    UNBOUND = "unbound"  # by itself, since the robot is not bound: from its start, or since
    LOST = "lost"  # by itself, since a robot already bound lost its network (set-up 2.3)


def _load_schema() -> SetupSchema:
    path = platform_dir() / "setup" / "schema.json"
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read the set-up protocol's schema: {error}") from None
    return SetupSchema(schema)


def _hidden(name: bytes) -> bool:
    """Whether a scan found ``name`` for a hidden network: no bytes, NUL bytes alone, as
    hostapd's ``ignore_broadcast_ssid=2`` sends, or a single space, as NetworkManager
    reads them all (``_nm_utils_is_empty_ssid_arr``, ``src/libnm-glib-aux/nm-shared-utils.c``
    on its ``main``, read 2026-11-13)."""
    return not name.strip(b"\0") or name == b" "


def _network_fields(status: NetworkStatus) -> dict[str, Any]:
    """How the protocol gives the network the robot is on."""
    if status.state is not NetworkState.CONNECTED:
        return {"state": status.state.value}
    if status.ssid is None or status.address is None:  # not quite connected yet
        return {"state": NetworkState.CONNECTING.value}
    return {
        "state": status.state.value,
        **ssid_fields(status.ssid),
        "address": status.address,
        "internet": status.internet,
    }


class SetupModule(Module):
    """Opens set-up, shows the code, and serves the app's session
    (platform/protocols/setup/README.md).

    - **When.** Set-up opens when the robot is unbound, as ``cloud`` says
      (``BindingChanged``): at start, or when the server stops accepting it, but for one
      that its home holds (platform/protocols/cloud/README.md, Held for its home): the
      screen says so once set-up has ended, after ``bind_timeout`` past a registration,
      within which a person of the home relays it. ``cloud`` keeps the hold across
      restarts, so a robot held opens no set-up at its start; one that opened set-up by
      itself before it learnt that it is held closes it then, unless a session runs or
      someone asked since, as a robot bound does (docs/decisions/0038). It also opens when
      someone asks: from the settings (``setup.start``), on two presses of the power
      button (``SetupRequested``, docs/decisions/0033-set-up-from-the-power-button.md), or
      from the app through the cloud (``SetupOpenRequested``); and, while the robot is
      unbound, held or not, on a tap on the screen. It closes after ``window`` seconds without a
      session, when the app finishes, or after ``attempts`` failed attempts. One set-up,
      however it opened: a request while it is open keeps its code, and ``cloud`` hears
      whether it is open (``SetupChanged``), which the app shows.
    - **A lost network** (set-up 2.3, When set-up is open; ai-platform's ADR-0029). A robot
      already bound opens set-up by itself once it has been on none of its Wi-Fi networks
      for ``network_lost`` seconds, from its start or from the loss, as ``network`` tells
      (``Network.changed``). While the loss lasts, ``window`` does not close set-up,
      however it opened. Once the robot is on a network again, set-up closes, unless a
      request's window still runs, or once the session that runs ends. The failed
      attempts in the windows it opened by itself count together, kept across restarts
      (``setup_record``): after ``attempts`` of them, it opens no more by itself until
      someone asks or a session finishes, which count from zero again
      (docs/decisions/0035-set-up-on-a-lost-network.md).
    - **Settings** (docs/decisions/0016): the action that opens set-up, and the network
      the robot is on, read again each time the settings open.
    - **The code.** Each opening draws a discriminator and a code; each attempt with
      the code, successful or not, draws a new code. The screen's ``setup`` scene shows
      them, and ``link`` wraps the set-up string for the QR code.
    - **The session.** One app at a time: the first whose ``hello`` comes. Another app's
      ``hello`` gets the error ``busy``, which reaches that app only, and the robot drops
      it; an app that connects once set-up has closed is dropped with no message. An app
      that sends no whole message for ``idle`` seconds is dropped. Each answer comes within
      ``join_timeout`` seconds of reading its request, 60 at most (set-up 2.4, Limits): a
      join gets the time left, within which the network undoes what a failed join did;
      the network's other answers stop at the same deadline, and the waits for ``cloud``
      and ``system`` are no longer. Set-up closes after ``attempts`` failed attempts, 20
      at most (2.5).
    - **The registration.** ``cloud``, which owns the robot's key, signs it
      (``RegistrationRequested``, ``RegistrationSigned``). Once the app finishes, the
      screen shows that the robot is connecting, until the server accepts it, or for
      ``bind_timeout`` seconds.
    - **The first settings.** ``system`` takes the languages and the time zone the app
      offers (``LocaleRequested``, ``LocaleApplied``), and tells them (``LocaleChanged``)
      for ``info``.
    - **A factory reset** (``Resetting``) ends set-up and its session, and keeps it
      closed, its count no longer kept: the robot starts again as a new one once erased
      (docs/decisions/0023-factory-reset.md).
    - **No identity.** A robot whose identity did not open, as ``cloud`` says, cannot
      sign its registration: set-up does not open, and a robot that is not set up says
      why on its screen, out of service until its identity opens
      (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7). One that is set up
      says it for ``note`` seconds when its owner asks for set-up in the settings.
    """

    owns = ("setup_link", "network", "setup_record")

    def __init__(
        self,
        ctx: ModuleContext,
        *,
        window: float,
        attempts: int,
        network_lost: float,
        idle: float,
        join_timeout: float,
        bind_timeout: float,
        note: float,
        link: str,
        registration_timeout: float,
        configure_timeout: float,
    ) -> None:
        super().__init__(ctx)
        self.window = positive("window", window)
        if not 1 <= attempts <= ATTEMPTS_MOST:
            raise ValueError(f"attempts must be from 1 to {ATTEMPTS_MOST}, got {attempts}")
        self.attempts = attempts
        self.network_lost = positive("network_lost", network_lost)
        self.idle = positive("idle", idle)
        self.join_timeout = positive("join_timeout", join_timeout)
        if join_timeout > JOIN_MOST:
            raise ValueError(f"join_timeout must be at most {JOIN_MOST} s, got {join_timeout}")
        self.bind_timeout = positive("bind_timeout", bind_timeout)
        self.note = positive("note", note)
        self.registration_timeout = positive("registration_timeout", registration_timeout)
        self.configure_timeout = positive("configure_timeout", configure_timeout)
        for name, seconds in (
            ("registration_timeout", registration_timeout),
            ("configure_timeout", configure_timeout),
        ):
            if seconds > join_timeout:  # their answers come within join_timeout too
                raise ValueError(f"{name} must be at most join_timeout, got {seconds}")
        if LINK_PLACEHOLDER not in link:
            raise ValueError(f"link must contain {LINK_PLACEHOLDER}, got {link!r}")
        longest = link.replace(
            LINK_PLACEHOLDER, setup_string("F" * DISCRIMINATOR_DIGITS, "0" * CODE_DIGITS)
        )
        if len(longest) > LINK_LENGTH:
            raise ValueError(
                f"link gives the QR code {len(longest)} characters; the screen takes {LINK_LENGTH}"
            )
        self.link_template = link
        self.link = self.port("setup_link", SetupLink)
        self.network = self.port("network", Network)
        self.record = self.port("setup_record", SetupRecord)
        self._bindings = self.bus.subscribe(BindingChanged)
        self._touches = self.bus.subscribe(ScreenTouched)
        self._settings_opened = self.bus.subscribe(SettingsOpened)
        self._resets = self.bus.subscribe(Resetting)
        self._asks = self.bus.subscribe(SetupRequested)
        self._app_asks = self.bus.subscribe(SetupOpenRequested)
        self.resetting = False  # a factory reset began: set-up stays closed
        self.settings = SettingsHost(self)
        self.settings.add(
            Setting(
                "setup.start",
                SettingKind.ACTION,
                SettingSection.NETWORK,
                "Set up with the app",
                help="For a new Wi-Fi network or a new phone: shows a code to scan",
                closes=True,
            ),
            self._asked,
        )
        self._signatures = self.bus.subscribe(RegistrationSigned)
        self._locales = self.bus.subscribe(LocaleChanged)
        self._applied = self.bus.subscribe(LocaleApplied)
        self.locale: LocaleChanged | None = None  # the robot's languages and time zone
        self._schema: SetupSchema | None = None
        self.robot_id: str | None = None
        self.bound: bool | None = None  # None until cloud says
        self.held_for_home = False  # its home holds it, as cloud says (Held for its home)
        self.unidentified = False  # cloud said that the robot has no identity
        self.is_open = False
        self._deadline = 0.0  # when set-up closes, if no session runs
        self._connecting_until: float | None = None  # after a registration, while unbound
        self._note_until: float | None = None  # while it says that it cannot be set up
        self._registered = False  # a registration was signed during this opening
        self.failures = 0  # in this window
        # In the windows that set-up opened by itself, since someone asked or a session
        # finished: kept across restarts.
        self.lost_failures = 0
        self._saves = Saves(self, "set-up's count of failed attempts")  # in order
        self.on_network: bool | None = None  # None until the network says
        # Since when the robot has been on none of its networks, or since set-up closed on
        # a session's end while it was: None while it is on one.
        self._lost_since: float | None = None
        self._why: Opened | None = None  # why set-up is open, while it is
        self.discriminator = ""
        self._secret: Secret | None = None
        self.peer: str | None = None  # the app whose session runs
        self._session: Session | None = None
        # The messages of each app connected now, whole, then None once it has left.
        self._inboxes: dict[str, asyncio.Queue[bytes | None]] = {}
        self._apps: set[asyncio.Task[None]] = set()  # each serves one app connected
        self._pending: dict[str, asyncio.Future[RegistrationSigned]] = {}
        self._configuring: dict[str, asyncio.Future[LocaleApplied]] = {}
        self._numbers = itertools.count(1)
        self._changed = asyncio.Event()  # wakes the timer
        self._opening = asyncio.Lock()  # one opening or closing at a time
        self._shown: object = _NOTHING_YET  # what the screen was last asked to show

    async def start(self) -> None:
        self._saves.begin()
        self._schema = await asyncio.to_thread(_load_schema)
        self.lost_failures = (await self.record.load()).failures
        await self._read_network()
        self.bus.publish(SetupChanged(False))
        self.settings.add(
            Setting(
                "setup.network",
                SettingKind.INFO,
                SettingSection.NETWORK,
                "Wi-Fi",
                await self._network_text(),
            )
        )
        self.settings.offer()

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._watch_binding())
            tasks.create_task(self._watch_settings())
            tasks.create_task(self._watch_touches())
            tasks.create_task(self.settings.serve())
            tasks.create_task(self._watch_signatures())
            tasks.create_task(self._watch_locale())
            tasks.create_task(self._watch_link())
            tasks.create_task(self._watch_time())
            tasks.create_task(self._watch_resets())
            tasks.create_task(self._watch_asks())
            tasks.create_task(self._watch_app_asks())
            tasks.create_task(self._watch_network())
            tasks.create_task(self._saves.serve())

    async def stop(self) -> None:
        self.settings.close()
        for app in list(self._apps):
            app.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app
        if self.is_open:
            await self._link("stop the set-up service", self.link.stop())
        await self._saves.close()  # the count's last change lands, as an ask's from the app

    async def _link(self, what: str, call: Awaitable[None]) -> bool:
        """Ask the link for something. A failure, such as Bluetooth turned off, is logged:
        set-up goes on without it, and the rest of the robot with it."""
        try:
            await call
        except (ConnectionError, OSError) as error:
            self.log.error("set-up cannot %s: %s", what, error)
            return False
        return True

    async def _network(self, call: Awaitable[T], deadline: float) -> T:
        """Ask the network for something, answered by ``deadline``; the app hears of a
        failure."""
        try:
            async with asyncio.timeout_at(deadline):
                return await call
        except TimeoutError:  # an OSError too: first
            self.log.error("set-up's network service did not answer in time")
            raise Refusal("network", "the robot's network service did not answer in time") from None
        except (ConnectionError, OSError) as error:
            self.log.error("set-up cannot reach the robot's network service: %s", error)
            raise Refusal("network", "the robot's network service failed") from None

    # ---- opening and closing ----

    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    async def _open(self, *, why: Opened = Opened.ASKED, answers: str | None = None) -> None:
        """Open set-up with a new code, or keep it open with its code, for the reason
        ``why``. Someone's asking starts its ``window`` again, as the robot's unbinding
        does; set-up that opens on a lost network has none. ``answers`` names the app's
        request that this answers, however it ends."""
        # cloud has not said who the robot is, or it has no identity; or a reset began
        if self.robot_id is None or self._resetting():
            self._tell(answers)
            return
        async with self._opening:
            if not self.is_open:
                self.discriminator = draw_discriminator()
                self._secret = await new_secret()
                self.failures = 0
                self._registered = False
                self._connecting_until = None
                offered = self.link.start(self.robot.display_name)
                if not await self._link("offer the set-up service", offered):
                    self._secret = None
                    self._show()
                    self._tell(answers)
                    return
                self.is_open = True
                self._why = why
                self.log.info("set-up is open")
                self._show()
                self.bus.publish(SetupChanged(True, answers))
                answers = None  # answered
            elif why is Opened.LOST:  # someone opened it first: their window runs on
                return
            elif why is Opened.ASKED or self._why is Opened.LOST:
                self._why = why
            self._deadline = self._now() + (0.0 if why is Opened.LOST else self.window)
            self._changed.set()
        self._tell(answers)

    def _tell(self, answers: str | None) -> None:
        """Answer the app's request ``answers``, if any, with whether set-up is open."""
        if answers is not None:
            self.bus.publish(SetupChanged(self.is_open, answers))

    async def _close(self, *, only: Opened | None = None) -> None:
        """Close set-up; ``only`` if it opened for that reason, and nobody asked since."""
        async with self._opening:
            if not self.is_open or only not in (None, self._why):
                return
            self.is_open = False
            self._why = None
            self._secret = None
            if self._registered and not self.bound:
                self._connecting_until = self._now() + self.bind_timeout
            await self._link("stop the set-up service", self.link.stop())
            self.log.info("set-up is closed")
            self._show()
            self.bus.publish(SetupChanged(False))
            self._changed.set()

    def _held(self) -> bool:
        """Whether a lost network holds set-up open: ``window`` does not close it while a
        robot already bound is on none of its networks."""
        return self.bound is True and self.on_network is False

    def _opens_at(self) -> float | None:
        """When set-up opens by itself on a lost network, if it is to."""
        if (
            self.is_open
            or self.bound is not True
            or self.robot_id is None
            or self._resetting()
            or self.on_network is not False
            or self._lost_since is None
            or self.lost_failures >= self.attempts
        ):
            return None
        return self._lost_since + self.network_lost

    async def _open_by_itself(self) -> None:
        self.log.warning(
            "the robot has been on none of its networks for %g s: set-up opens by itself",
            self.network_lost,
        )
        await self._open(why=Opened.LOST)
        if not self.is_open and self.on_network is False:
            self._lost_since = self._now()  # the link failed: it tries again after as long

    async def _count(self, failures: int) -> None:
        """Count ``failures`` in the windows that set-up opened by itself, and keep it."""
        if failures == self.lost_failures:
            return
        self.lost_failures = failures
        # Saves run one at a time, in the order they were asked, each of the count as it is
        # once its turn comes, so that the last to land is the count in memory; one whose
        # caller is cancelled, as at a stop, runs all the same. None begins once a factory
        # reset began (Saves).
        await self._saves.run(self._save_count)

    async def _save_count(self) -> None:
        try:
            await self.record.save(SetupKept(self.lost_failures))
        except OSError as error:
            self.log.error("set-up cannot keep its count of failed attempts: %s", error)

    def _show(self) -> None:
        """What the screen shows of set-up (PROV-3: an unbound robot says so)."""
        data: dict[str, Any] | None
        if self._resetting():
            data = None
        elif self.unidentified and (self.bound is False or self._note_until is not None):
            data = {"state": "unavailable"}  # no set-up without an identity
        elif self.is_open and self._session is not None and self._session.stage is Stage.OPEN:
            data = {"state": "connected"}
        elif self.is_open and self._secret is not None:
            text = setup_string(self.discriminator, self._secret.code)
            data = {
                "state": "code",
                "code": self._secret.code,
                "discriminator": self.discriminator,
                "link": self.link_template.replace(LINK_PLACEHOLDER, text),
            }
        elif self.bound is False and self._connecting_until is not None:
            data = {"state": "connecting"}
        elif self.bound is False and self.held_for_home:
            data = {"state": "held"}  # once set-up has ended (Held for its home)
        elif self.bound is False:
            data = {"state": "closed"}
        else:
            data = None
        if data == self._shown:
            return
        self._shown = data
        if data is None:
            self.bus.publish(SceneRequest(self.name, None))
        else:
            # Set-up going on keeps the robot awake; the scene of a robot not set up does not.
            awake = data["state"] not in ("closed", "held", "unavailable")
            self.bus.publish(
                SceneRequest(
                    self.name, SCENE, data, priority=ScreenPriority.ALERT, keep_awake=awake
                )
            )

    # ---- what changes it ----

    async def _watch_binding(self) -> None:
        while True:
            change = await self._bindings.get()
            # Unbound since before: set-up opened then, if the robot had its identity.
            # A robot that its home held was in a home: removed from it, it opens set-up.
            unbound = self.bound is False and not self.held_for_home and not self.unidentified
            within = change.asks_again_within
            if self.bound is None and within is not None and self.bind_timeout <= within:
                # cloud's first word: the screen says ``connecting`` after a registration
                # for longer than a robot held waits to ask again, or it could say "held"
                # to a person of its home before the server has their set-up
                # (docs/decisions/0037, decision 7).
                self.log.error(
                    "bind_timeout must be longer than the cloud link's reconnect_max, "
                    "the longest a robot held waits to ask its server again"
                )
            self.robot_id, self.bound = change.robot, change.bound
            self.held_for_home = change.held
            self.unidentified = change.robot is None
            if change.bound:
                self._connecting_until = None
                if self.is_open and self._session is None:
                    await self._close()
            elif change.held:
                # A robot that its home holds says so instead, and opens set-up when asked,
                # or on a tap. Set-up that it opened by itself, before it learnt it, closes
                # as on a binding (docs/decisions/0038).
                if self._session is None:
                    await self._close(only=Opened.UNBOUND)
            elif not unbound:
                # Unbound now, or with its identity now: set-up opens by itself.
                await self._open(why=Opened.UNBOUND)
            self._show()
            self._changed.set()  # bound: set-up may open by itself on a lost network

    def _resetting(self) -> bool:
        """Whether a factory reset began. At start, its news may still wait to be read."""
        return self.resetting or self._resets.pending > 0

    async def _watch_resets(self) -> None:
        """A factory reset began: end the session, if one runs, close set-up and keep it
        closed, so that no app sets up the robot as it is erased."""
        await self._resets.get()
        self._resets.close()
        self.resetting = True
        apps = list(self._apps)
        for app in apps:
            app.cancel()
        await asyncio.gather(*apps, return_exceptions=True)  # each ends its session
        await self._close()
        self._show()

    async def _watch_settings(self) -> None:
        """Each time the settings open, read the network again for them."""
        while True:
            await self._settings_opened.get()
            self.settings.update("setup.network", await self._network_text())

    async def _watch_asks(self) -> None:
        """The owner asked on the robot other than on its panel: with two presses of its
        power button."""
        async for _ in self._asks:
            await self._asked(None)

    async def _asked(self, _: None) -> None:
        """The owner asked on the robot to open set-up, as the panel's action does."""
        if self.unidentified:
            self._note_until = self._now() + self.note
            self._show()
            self._changed.set()
        else:
            await self._count(0)
            await self._open()

    async def _watch_app_asks(self) -> None:
        async for asked in self._app_asks:
            await self._app_asked(asked.request)

    async def _app_asked(self, request: SetupRequest) -> None:
        """A person of the robot's home asked from the app: set-up opens as when someone
        asks on the robot, with a new code and its own window. Already open, however it
        opened, it keeps its code and its window, and answers the same (the cloud link
        3.16; ai-platform's ADR-0029, decision 2)."""
        self.log.info("set-up is asked for from the app")
        await self._count(0)
        if self.is_open:
            self._tell(request.id)
        else:
            await self._open(answers=request.id)

    async def _watch_network(self) -> None:
        while True:
            await self.network.changed()
            await self._read_network()

    async def _read_network(self) -> None:
        """Whether the robot is on one of its networks now; the loss counts from when it
        is on none, once it has been on one or from the start. A network service that does
        not answer changes nothing: the next change reads it again. A change too short to
        be read changes nothing either, as no rule waits for one."""
        try:
            status = await self.network.status()
        except (ConnectionError, OSError) as error:
            self.log.error("set-up cannot reach the robot's network service: %s", error)
            return
        on = status.state is NetworkState.CONNECTED
        if on == self.on_network:
            return
        self.on_network = on
        self._lost_since = None if on else self._now()
        self.log.info("the robot is %s", "on a network" if on else "on none of its networks")
        self._changed.set()

    async def _network_text(self) -> str:
        """The network the robot is on, as the settings show it."""
        try:
            status = await self.network.status()
        except (ConnectionError, OSError) as error:
            self.log.error("set-up cannot reach the robot's network service: %s", error)
            return "Unknown"
        if status.state is NetworkState.CONNECTING:
            return "Connecting"
        if status.state is not NetworkState.CONNECTED or status.ssid is None:
            return "Not connected"
        name = shown_name(status.ssid)
        if status.internet is False:
            return f"{name}, no Internet" if name else "No Internet"
        return f"{name}, connected" if name else "Connected"

    async def _watch_touches(self) -> None:
        while True:
            await self._touches.get()
            if self.bound is False and not self.is_open and self._connecting_until is None:
                await self._open()

    async def _watch_signatures(self) -> None:
        while True:
            signed = await self._signatures.get()
            future = self._pending.get(signed.request)
            if future is not None and not future.done():
                future.set_result(signed)

    async def _watch_locale(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._keep_locale())
            tasks.create_task(self._watch_applied())

    async def _keep_locale(self) -> None:
        while True:
            self.locale = await self._locales.get()

    async def _watch_applied(self) -> None:
        while True:
            applied = await self._applied.get()
            future = self._configuring.get(applied.request)
            if future is not None and not future.done():
                future.set_result(applied)

    async def _watch_time(self) -> None:
        """Closes set-up when its time is up, opens it by itself on a lost network, and
        ends the wait for the server, and the note that the robot cannot be set up."""
        while True:
            self._changed.clear()
            now = self._now()
            timeout: float | None = None
            if self.is_open and self._session is None and not self._held():
                if now >= self._deadline:
                    await self._close()
                    continue
                timeout = self._deadline - now
            elif not self.is_open and self._connecting_until is not None:
                if now >= self._connecting_until:
                    self._connecting_until = None
                    self.log.warning("the robot's server has not accepted it since set-up")
                    self._show()
                    continue
                timeout = self._connecting_until - now
            elif (opens := self._opens_at()) is not None:
                if now >= opens:
                    await self._open_by_itself()
                    continue
                timeout = opens - now
            elif self._note_until is not None:
                if now >= self._note_until:
                    self._note_until = None
                    self._show()
                    continue
                timeout = self._note_until - now
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(timeout):
                    await self._changed.wait()

    async def _watch_link(self) -> None:
        while True:
            event = await self.link.event()
            if isinstance(event, Connected):
                if not self.is_open:
                    # No message: busy would send the person to wait, where the robot
                    # needs opening again (the protocol's When set-up is open).
                    await self._link("drop an app", self.link.drop(event.peer))
                    continue
                inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
                self._inboxes[event.peer] = inbox
                app = start_task(self._greet(event.peer, inbox), "serving a set-up app", self.log)
                self._apps.add(app)
                app.add_done_callback(self._apps.discard)
            elif isinstance(event, Received):
                if event.peer in self._inboxes:
                    self._inboxes[event.peer].put_nowait(event.message)
            elif (left := self._inboxes.pop(event.peer, None)) is not None:
                left.put_nowait(None)

    async def _greet(self, peer: str, inbox: asyncio.Queue[bytes | None]) -> None:
        """Serve an app that connected, from its first whole message, its ``hello``: the
        session, if none runs; otherwise ``busy``, to this app only, and the robot drops
        it, while the session goes on (the protocol's Errors)."""
        try:
            async with asyncio.timeout(self.idle):
                first = await inbox.get()
        except TimeoutError:
            self.log.info("an app sent nothing to set-up, and was dropped")
            await self._link("drop an app", self.link.drop(peer))
            return
        if first is None:  # it left
            return
        if not self.is_open:  # it connected as set-up closed, and stayed
            await self._link("drop an app", self.link.drop(peer))
        elif self.peer is None and self._secret is not None:
            self.peer = peer
            await self._link("stop advertising", self.link.advertise(False))
            await self._serve(peer, self._secret, inbox, first)
        else:
            await self._refuse(peer, first)

    async def _refuse(self, peer: str, first: bytes) -> None:
        """Answer the first message of an app that finds set-up busy, then drop it."""
        assert self._schema is not None
        messages = Messages(self._schema)
        try:
            hello = messages.read(first)
            if hello["type"] != "hello":
                raise Refusal("protocol", f"expected hello, got {hello['type']}")
            refusal = Refusal("busy", "another set-up session runs")
        except Refusal as refused:
            refusal = refused
        await self._link("answer an app", self.link.send(peer, messages.error(refusal)))
        await self._link("drop an app", self.link.drop(peer))

    # ---- one session ----

    async def _serve(
        self, peer: str, secret: Secret, inbox: asyncio.Queue[bytes | None], first: bytes
    ) -> None:
        assert self._schema is not None
        session = Session(secret, self.discriminator, self._schema)
        self._session = session
        finished = False
        try:
            finished = await self._converse(peer, session, inbox, first)
        except Exception:  # set-up must outlive a failing session
            self.log.exception("a set-up session failed")
        finally:
            await self._after(peer, session, finished)

    async def _converse(
        self, peer: str, session: Session, inbox: asyncio.Queue[bytes | None], first: bytes
    ) -> bool:
        """Serve the session, from the app's ``first`` message, until it ends. Returns
        whether the app finished. Only whole messages keep it from being idle."""
        data: bytes | None = first
        while True:
            if data is None:  # the app left, or Bluetooth went
                self.log.info("a set-up session ended: the app left")
                return False
            try:
                reply, request = session.receive(data)
                if reply is not None:
                    await self.link.send(peer, reply)
                elif request is None:  # the exchange is done
                    self.log.info("an app opened a set-up session")
                    self._show()
                if request is not None:  # answered within join_timeout of reading it
                    deadline = self._now() + self.join_timeout
                    answer = await self._answer(session, request, deadline)
                    await self.link.send(peer, session.pack(answer))
                    if request["type"] == "finish":
                        return True
            except Ended as ended:
                self.log.info("%s", ended)
                return False
            except Refusal as refusal:
                await self.link.send(peer, session.error(refusal))
                if refusal.fatal:
                    self.log.info("a set-up session ended: %s", refusal.message)
                    return False
            try:
                async with asyncio.timeout(self.idle):
                    data = await inbox.get()
            except TimeoutError:
                self.log.info("a set-up session was idle, and ended")
                return False

    async def _after(self, peer: str, session: Session, finished: bool) -> None:
        """Once a session ends: count a failed attempt, draw a new code, close set-up or
        advertise again; or close it if its time is up, as ``_watch_time`` sees."""
        self._session = None
        failed = session.attempted and session.stage is not Stage.OPEN
        if failed:
            self.failures += 1
            if self._why is Opened.LOST:
                await self._count(self.lost_failures + 1)
            self.log.warning("a set-up attempt failed (%d so far)", self.failures)
        if finished:
            await self._count(0)
        await self._link("drop an app", self.link.drop(peer))
        if self.is_open and session.attempted and not finished:
            self._secret = await new_secret()  # each code serves one attempt
        self.peer = None
        spent = self.failures >= self.attempts or (
            self._why is Opened.LOST and self.lost_failures >= self.attempts
        )
        if finished or spent:
            if spent and not finished:
                self.log.warning("set-up closes: %d failed attempts", self.attempts)
            if self.on_network is False:  # network_lost counts again from now
                self._lost_since = self._now()
            await self._close()
        elif self.is_open:
            await self._link("advertise", self.link.advertise(True))
            self._show()
        self._changed.set()

    async def _answer(
        self, session: Session, request: dict[str, Any], deadline: float
    ) -> dict[str, Any]:
        kind, reply_to = request["type"], request["seq"]
        if kind == "info":
            if self.locale is None:
                raise Refusal("protocol", "the robot's languages and time zone are not known yet")
            return session.message(
                "info",
                reply_to,
                device={
                    "id": self.robot_id,
                    "name": self.robot.display_name,
                    "kind": self.robot.kind,
                    "model": self.robot.model,
                    "software": software_version(),
                    "languages": list(self.locale.languages),
                    "time_zone": self.locale.time_zone,
                },
                bound=self.bound is True,
                network=_network_fields(await self._network(self.network.status(), deadline)),
            )
        if kind == "networks":
            networks = await self._networks(deadline)
            return session.message("networks", reply_to, networks=networks)
        if kind == "join":
            joined = await self._join(request, deadline)
            return session.message("joined", reply_to, network=joined)
        if kind == "configure":
            applied = await self._configure(request)
            return session.message(
                "configured",
                reply_to,
                languages=list(applied.languages),
                time_zone=applied.time_zone,
            )
        if kind == "register":
            registration = await self._register(request)
            return session.message("registration", reply_to, registration=registration)
        if kind == "finish":
            return session.message("finished", reply_to)
        if kind in ("hello", "share", "confirm"):
            raise Refusal("protocol", f"{kind} after the exchange", fatal=True)
        raise Refusal("unknown", f"the robot does not know the request {kind}")

    async def _networks(self, deadline: float) -> list[dict[str, Any]]:
        found = []
        for network in await self._network(self.network.scan(), deadline):
            if _hidden(network.ssid) or len(network.ssid) > SSID_BYTES:
                continue
            fields = {"security": network.security.value, "signal": network.signal}
            found.append({**ssid_fields(network.ssid), **fields, "saved": network.saved})
            if len(found) == MAX_NETWORKS:
                break
        return found

    async def _join(self, request: dict[str, Any], deadline: float) -> dict[str, Any]:
        name = ssid_bytes(request)
        security = Security(request["security"]) if "security" in request else None
        joining = self.network.join(
            name,
            request.get("password"),
            hidden=request.get("hidden", False),
            security=security,
            timeout=deadline - self._now(),  # the network undoes a failed join within it
        )
        try:
            status = await self._network(joining, deadline)
        except JoinError as error:
            raise Refusal(error.failure.value, str(error)) from None
        self.log.info("the robot joined a network")  # never its name or its password
        return _network_fields(status)

    async def _configure(self, request: dict[str, Any]) -> LocaleApplied:
        number = f"setup-{next(self._numbers)}"
        future: asyncio.Future[LocaleApplied] = asyncio.get_running_loop().create_future()
        self._configuring[number] = future
        try:
            languages = request.get("languages")
            self.bus.publish(
                LocaleRequested(
                    number,
                    None if languages is None else tuple(languages),
                    request.get("time_zone"),
                )
            )
            try:
                async with asyncio.timeout(self.configure_timeout):
                    applied = await future
            except TimeoutError:
                raise Refusal("time_zone", "the robot did not take its settings in time") from None
        finally:
            del self._configuring[number]
        if applied.error is not None:
            raise Refusal(applied.error, applied.detail or "the robot could not take its settings")
        return applied

    async def _register(self, request: dict[str, Any]) -> str:
        if self.bound:
            raise Refusal("bound", "the robot is bound: a new owner needs a reset")
        number = f"setup-{next(self._numbers)}"
        future: asyncio.Future[RegistrationSigned] = asyncio.get_running_loop().create_future()
        self._pending[number] = future
        try:
            self.bus.publish(RegistrationRequested(number, request["challenge"], request["server"]))
            try:
                async with asyncio.timeout(self.registration_timeout):
                    signed = await future
            except TimeoutError:
                raise Refusal("identity", "the robot did not sign in time") from None
        finally:
            del self._pending[number]
        if signed.registration is None:
            raise Refusal(signed.error or "identity", signed.detail or "the robot could not sign")
        self._registered = True
        return signed.registration
