# SPDX-License-Identifier: MIT
"""The link to ai-cloud: a WebSocket for the session, and a LiveKit room for each
conversation (platform/protocols/cloud/README.md).

Before each connection, the robot gets an access token (``tokens.py``). On the
connection (``connection.py``) it holds a session (``session.py``), which outlives a
lost connection: the robot connects again and resumes it. The cloud calls the robot's
capabilities over MCP (``mcp.py``), and the robot sends the events the cloud subscribed
to, and what its owner changes. Conversations are asked for and ended on the session
(``conversations.py``), and held in a room of their own (``room.py``). Before its
factory reset, the robot leaves its home (``leave``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import json
import logging
import math
import random
import time
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import aiohttp

from ai_robot import software_version
from ai_robot.adapters.websocket.connection import (
    DROP_IN_SINCE,
    LEAVE_SINCE,
    LOST_DATA_SINCE,
    NEWER_VERSION,
    NOT_IN_TIME,
    PER_STATE_SINCE,
    PROTOCOL,
    REPLACED,
    REQUESTS_SINCE,
    SETUP_SINCE,
    UPDATE_SINCE,
    Connection,
    Ending,
    version,
)
from ai_robot.adapters.websocket.conversations import Conversations
from ai_robot.adapters.websocket.retry import retry_after
from ai_robot.adapters.websocket.room import ConversationRoom
from ai_robot.adapters.websocket.session import MAX_MESSAGE, Session, instant
from ai_robot.adapters.websocket.tokens import (
    ASSERTION_MOST,
    Held,
    NoToken,
    NotSetUp,
    access_token,
)
from ai_robot.core.checks import count, finite, positive
from ai_robot.core.config import platform_dir
from ai_robot.core.data import Schema, plain
from ai_robot.core.tasks import start_task
from ai_robot.ports.cloud import (
    Answer,
    Answered,
    CallCancelled,
    Capability,
    Cloud,
    CloudPart,
    ConversationAudio,
    DeviceInfo,
    DropIn,
    DropInRequest,
    EventKind,
    LinkStatus,
    Request,
    RobotPart,
    SafetyClass,
    SetupRequest,
    SetupState,
    ToolCall,
    check_url,
)
from ai_robot.ports.identity import Identity
from ai_robot.ports.updates import (
    InstallState,
    Refusal,
    UpdateAction,
    UpdateNotice,
    UpdateRequest,
    UpdateState,
)

log = logging.getLogger(__name__)

# Fixed by the protocol (platform/protocols/cloud/README.md, Connecting and The session).
LINK_PATH = "/device/v3/link"
MEDIA = "livekit"  # where conversations' audio goes
# The terms of a session, which the hello that opens it sets and a resuming hello repeats:
# one that changed them would get a new session (hello, since 3.7).
TERMS = ("protocol", "device", "conversations", "media")
# The fields of update and of its install that the cloud of each version before 3.9 does
# not know: a device.changed carries them only in a session of 3.9 or later (Updates).
SINCE_REQUESTS = ("channels",)
INSTALL_SINCE_REQUESTS = ("waiting_for",)
# The field of update that the cloud of each version before 3.12 does not know (Updates).
SINCE_LOST_DATA = ("defaults",)
# The field of install that a session before 3.13 does not get from the robot: there, a
# device that downloads first sends no progress (Updates, progress).
INSTALL_SINCE_PER_STATE = ("progress",)
# The fields of install that the robot's hello leaves out. The hello comes before the
# session's version is agreed, and a cloud reads it by its own version, if lower: so it
# carries each field as every cloud of 3.x reads it. 3.13 changed what progress counts,
# and a hello carries it only from a device that installs as it downloads, whose progress
# means the same in both; the robot downloads first (ADR-0029), so it reports its progress
# once it has read the cloud's hello, in a session of 3.13 or later (hello, Before the
# session's version is agreed; Updates, progress; since 3.14).
INSTALL_NOT_IN_HELLO = ("progress",)
# Why the robot refuses an owner's update request, in the error's message: for people
# who read the cloud's logs (Update requests).
REFUSALS = {
    Refusal.UPDATE_UNAVAILABLE: "the robot's channel does not offer that version",
    Refusal.UPDATE_IN_PROGRESS: "an install has started, and cannot be stopped",
    Refusal.UNKNOWN_CHANNEL: "the robot cannot follow that channel",
    Refusal.NOT_SUPPORTED: "the robot does not update itself",
    Refusal.INTERNAL: "the robot could not answer",
}


# Why the robot refuses a drop_in.configure, in the error's message (Drop In).
DROP_IN_REFUSALS = {
    Refusal.NOT_SUPPORTED: "the robot takes no Drop In",
    Refusal.INTERNAL: "the robot could not answer",
}
# Why the robot refuses a setup.open, in the error's message (Opening set-up).
SETUP_REFUSALS = {
    Refusal.NOT_SUPPORTED: "the robot does not open set-up on request",
    Refusal.INTERNAL: "the robot could not answer",
}
# The calls that the robot refuses while a Drop In lasts, and why, in the tool error:
# nothing moves for a Drop In, and no image leaves during one (Capabilities, Drop In;
# since 3.15); nor does anything cover its sign, so neither does a call whose
# capability ``covers_screen`` (docs/decisions/0031), refused with the same error.
REFUSED_IN_DROP_IN = frozenset({SafetyClass.PHYSICAL, SafetyClass.PRIVACY})
DROP_IN_CALL = "the robot takes no such call during a Drop In"


class Refused(Exception):
    """The cloud refused the WebSocket's handshake with ``status``, and may have said
    how long to wait before the next attempt (``retry_after``, in seconds)."""

    def __init__(self, status: int, retry_after: float | None) -> None:
        super().__init__(f"the cloud refused the connection ({status})")
        self.status = status
        self.retry_after = retry_after


class WebSocketCloud(Cloud):
    """The link to ai-cloud over a WebSocket (platform/protocols/cloud/README.md).

    ``server`` is the ai-cloud the robot connects to (``https://``, or ``http://`` to this
    computer), until set-up names the one it was registered with (``serve``). The robot
    proves its identity (``identify``) to get its access tokens.

    The other settings, in seconds unless they say, are explained in
    ``config/base.toml`` (``[ports.cloud.websocket]``).
    """

    def __init__(
        self,
        *,
        server: str,
        connect_timeout: float,
        hello_timeout: float,
        reconnect_first: float,
        reconnect_max: float,
        replay: int,
        rate: float,
        burst: int,
        backlog: int,
        catalogue_ttl: float,
        waiting_events: int,
        start_timeout: float,
        end_timeout: float,
        agent_timeout: float,
        leave_timeout: float,
        assertion_lifetime: int,
        drop_report: float,
        most_warned: int,
        permissions_again: float,
        ended_kept: int,
        voice_frame_ms: int,
    ) -> None:
        self.server = check_url("server", server, ("https", "http"))
        self.connect_timeout = positive("connect_timeout", connect_timeout)
        self.hello_timeout = positive("hello_timeout", hello_timeout)
        self.reconnect_first = positive("reconnect_first", reconnect_first)
        self.reconnect_max = positive("reconnect_max", reconnect_max)
        if self.reconnect_max < self.reconnect_first:
            raise ValueError("reconnect_max must not be below reconnect_first")
        # How often the wait doubles before it is the longest. Doubling on would change
        # nothing, and after some 1,000 failures no float would hold the wait.
        self._doublings = math.ceil(math.log2(self.reconnect_max / self.reconnect_first))
        self.replay = count("replay", replay)
        self.rate = positive("rate", rate)
        self.burst = count("burst", burst)
        self.backlog = count("backlog", backlog)
        self.catalogue_ttl = finite("catalogue_ttl", catalogue_ttl)
        if self.catalogue_ttl < 0:
            raise ValueError(f"catalogue_ttl must not be negative, got {catalogue_ttl}")
        self.start_timeout = positive("start_timeout", start_timeout)
        self.end_timeout = positive("end_timeout", end_timeout)
        self.agent_timeout = positive("agent_timeout", agent_timeout)
        self.leave_timeout = positive("leave_timeout", leave_timeout)
        self.assertion_lifetime = count("assertion_lifetime", assertion_lifetime)
        if self.assertion_lifetime > ASSERTION_MOST:
            raise ValueError(
                f"assertion_lifetime must not exceed the protocol's {ASSERTION_MOST} seconds"
            )
        self.drop_report = positive("drop_report", drop_report)
        self.most_warned = count("most_warned", most_warned)
        self.permissions_again = positive("permissions_again", permissions_again)
        self.ended_kept = count("ended_kept", ended_kept)
        self.voice_frame_ms = count("voice_frame_ms", voice_frame_ms)
        self.capabilities: dict[str, Capability] = {}
        self.event_kinds: list[EventKind] = []
        self.audio: ConversationAudio | None = None  # offered for conversations, if any
        self.device: DeviceInfo | None = None
        self.may_listen = True  # whether the robot's microphones are on
        self.identity: Identity | None = None
        self.bound: bool | None = None  # what the server last said of the robot
        self.held = False  # whether its home holds it (Held for its home)
        self.registration: str | None = None  # what its assertions name, if anything
        self.update_required = False
        self.session: Session | None = None  # the session, open or to resume
        self.connection: Connection | None = None  # the connection that carries it
        self.schema: Schema | None = None
        self.agent_schema: Schema | None = None  # what agents say in a room
        self._token_schema: Schema | None = None
        self.conversations = Conversations(self)
        self.room_factory: Any = ConversationRoom  # tests replace it
        self._http: aiohttp.ClientSession | None = None
        self._numbers = itertools.count(1)
        self._identified = asyncio.Event()
        self._described = asyncio.Event()
        self._offered = asyncio.Event()
        # Events that happened while no connection carried a session: (name, data, when).
        self._waiting: deque[tuple[str, Mapping[str, Any], float]] = deque(
            maxlen=count("waiting_events", waiting_events)
        )
        self._requests: asyncio.Queue[Request] = asyncio.Queue()
        self._statuses: asyncio.Queue[LinkStatus] = asyncio.Queue()
        self._heard: asyncio.Queue[CloudPart] = asyncio.Queue()
        self._reported: LinkStatus | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._waits = 0  # waits in a row, since the last completed hello exchange
        self._outage = False  # whether this outage was logged
        self._leaving: asyncio.Future[bool] | None = None  # once asked: the leave's outcome
        self._leave_refusals = 0  # leaves the cloud failed, for the backoff before the next
        self._asking: asyncio.TimerHandle | None = None  # the next leave, after a refusal
        self._hurry = asyncio.Event()  # the next attempt to connect skips the backoff
        self._take_backs = itertools.count(1)
        # While the robot takes back the choices that the cloud's hello gave: each
        # request's answer, by its id, once its module gives it (_take_back).
        self._taking: dict[str, asyncio.Future[UpdateState | DropIn | Refusal]] = {}

    async def open(self) -> None:
        self.schema, self.agent_schema, self._token_schema = await asyncio.to_thread(
            _load_schemas, platform_dir() / "cloud" / "schema.json"
        )
        traces = aiohttp.TraceConfig()
        traces.on_request_redirect.append(_refuse_redirect)
        self._http = aiohttp.ClientSession(trace_configs=[traces])
        self._task = start_task(self._run(), "the cloud link", log)

    async def close(self) -> None:
        self._closing = True
        if self._asking is not None:
            self._asking.cancel()
        session, connection = self.session, self.connection
        if session is not None and connection is not None:
            with contextlib.suppress(Exception):
                session.mcp.end()
                await connection.finish(self._stops())
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self.conversations.close()
        if self.session is not None:
            await self.session.close()
        if self._http is not None:
            await self._http.close()

    # ---- the port ----

    async def identify(self, identity: Identity) -> None:
        self.identity = identity
        self._identified.set()

    async def serve(self, server: str, registration: str | None) -> None:
        self.server = check_url("server", server, ("https", "http"))
        self.registration = registration

    def _stops(self) -> str:
        """Why the robot stops, as its bye says it: to restart into an update that it
        wrote, which its ``update`` said first; otherwise it stops (The session, bye)."""
        update = None if self.device is None else self.device.update
        install = None if update is None else update.install
        restarts = install is not None and install.state is InstallState.RESTARTING
        return "updating" if restarts else "stopping"

    async def describe(self, device: DeviceInfo) -> None:
        self.device = device
        self._described.set()
        if self.session is not None and self.connection is not None:
            self._correct(self.session)
        # Otherwise the next hello says it.
        if self.conversations.dropping_in and not device.takes_drop_in:
            log.info("the Drop In ends: the robot no longer takes one")
            await self.conversations.end("not_allowed")

    async def listening(self, allowed: bool) -> None:
        self.may_listen = allowed

    async def offer(
        self,
        capabilities: Sequence[Capability],
        events: Sequence[EventKind],
        *,
        conversation: ConversationAudio | None = None,
    ) -> None:
        offered = {capability.name: capability for capability in capabilities}
        changed = offered != self.capabilities
        self.capabilities = offered
        self.event_kinds = list(events)
        self.audio = conversation
        self._offered.set()
        if changed and self.session is not None:
            self.session.mcp.catalogue_changed()

    async def request(self) -> Request:
        return await self._requests.get()

    async def answer(self, request: Answered, answer: Answer) -> None:
        if _taken_back(request):
            taken = self._taking.get(request.id)
            if taken is not None and not taken.done():
                taken.set_result(answer)
            return  # the hello exchange says it (_greet); a late answer, any change
        session = self.session
        seq = None if session is None else session.asked.pop(request.id, None)
        if session is None or seq is None:
            log.info("a request's answer comes after its session: dropped")
            return
        if isinstance(answer, Refusal):
            session.error(seq, str(answer), _refusals(request)[answer])
        elif isinstance(answer, DropIn):
            session.changed({"drop_in": _drop_in(answer)}, reply_to=seq)
        elif isinstance(answer, SetupState):
            session.changed({"setup": _setup(answer)}, reply_to=seq)
        else:
            changed = {"update": _within(session.protocol, _update(answer))}
            session.changed(changed, reply_to=seq)

    async def reply(
        self,
        call: ToolCall,
        *,
        data: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        if self.session is not None:
            self.session.mcp.reply(call, data, error)

    async def emit(self, name: str, data: Mapping[str, Any]) -> None:
        when = time.time()
        if self.session is not None and self.connection is not None:
            self.session.emit(name, data, when)
        else:
            self._waiting.append((name, data, when))  # the oldest go first (REL-3)

    async def status(self) -> LinkStatus:
        return await self._statuses.get()

    async def converse(self, part: RobotPart) -> None:
        await self.conversations.converse(part)

    async def conversation(self) -> CloudPart:
        return await self._heard.get()

    async def leave(self) -> bool:
        try:
            async with asyncio.timeout(self.leave_timeout):
                if self._leaving is None:
                    self._leaving = asyncio.get_running_loop().create_future()
                    log.info("the robot leaves its home")
                    await self.conversations.end("user")
                    if self.bound is False:
                        self._left()  # its server no longer knows it
                    else:
                        self._ask_to_leave()
                        if self.connection is None:
                            self._hurry.set()
                return await asyncio.shield(self._leaving)
        except TimeoutError:
            log.warning("the robot could not leave its home within %g s", self.leave_timeout)
            return False

    @property
    def leaving(self) -> bool:
        """Whether the robot asked to leave its home: it holds no conversation from then."""
        return self._leaving is not None

    # ---- what the session tells the link ----

    def called(self, call: ToolCall) -> None:
        capability = self.capabilities.get(call.name)
        refused = capability is not None and (
            capability.safety in REFUSED_IN_DROP_IN or capability.covers_screen
        )
        if refused and self.conversations.dropping_in and self.session is not None:
            log.info("refusing a call of %s during a Drop In", call.name)
            self.session.mcp.reply(call, None, DROP_IN_CALL)
            return
        self._requests.put_nowait(call)

    def cancelled(self, call: str) -> None:
        self._requests.put_nowait(CallCancelled(call))

    def asked(self, request: Answered) -> None:
        self._requests.put_nowait(request)

    def noticed(self, notice: UpdateNotice) -> None:
        self._requests.put_nowait(notice)

    def heard(self, part: CloudPart) -> None:
        self._heard.put_nowait(part)

    def refused_leave(self, session: Session, code: str) -> None:
        """The cloud failed to remove the robot from its home: ask again after the
        backoff, on the session then carried."""
        session.leave = None
        delay = self._backoff(self._leave_refusals)
        self._leave_refusals += 1
        log.warning(
            "the cloud could not remove the robot (%s): asking again in %.1f s", code, delay
        )
        self._asking = asyncio.get_running_loop().call_later(delay, self._ask_to_leave)

    # ---- leaving ----

    def _ask_to_leave(self) -> None:
        """Send ``leave`` on the session carried now, unless it holds one already, if the
        cloud takes it (platform/protocols/cloud/README.md, leave)."""
        self._asking = None
        leaving, session = self._leaving, self.session
        if leaving is None or leaving.done() or session is None or self.connection is None:
            return
        if session.leave is not None:
            return  # sent, and kept until the cloud receives it, across connections
        if session.protocol < LEAVE_SINCE:
            log.warning("the cloud speaks the link %d.%d, which has no leave", *session.protocol)
            leaving.set_result(False)
            return
        session.leave = session.send({"type": "leave"})

    def _left(self) -> None:
        """The robot is out of its home: the outcome of its leave, if it asked."""
        leaving = self._leaving
        if leaving is not None and not leaving.done():
            log.info("the robot left its home")
            leaving.set_result(True)
            self._hurry.clear()

    # ---- statuses ----

    def _report(self) -> None:
        """Tell the robot the link's status, if it changed."""
        session = self.session
        if session is None or self.connection is None:
            status = LinkStatus(
                False, bound=self.bound, held=self.held, update_required=self.update_required
            )
        else:
            status = LinkStatus(
                True,
                session.id,
                session.events,
                conversations=session.conversations,
                bound=self.bound,
                held=self.held,
                update_required=self.update_required,
            )
        if status != self._reported:
            self._reported = status
            self._statuses.put_nowait(status)

    def _known(self, bound: bool) -> None:
        """The server said whether it knows the robot."""
        if not bound:
            self._left()  # a refused token too ends a leave (leave)
        if (bound, False) != (self.bound, self.held):
            self.bound, self.held = bound, False
            self._report()

    def _hold_for_home(self) -> None:
        """The robot's home holds it: not bound, until a person of that home sets it up
        again or confirms it. Still in its home, so a leave goes on (Held for its home)."""
        if (self.bound, self.held) != (False, True):
            self.bound, self.held = False, True
            self._report()

    def _needs_update(self, why: str) -> None:
        if not self.update_required:
            log.error("the robot needs an update: %s", why)
            self.update_required = True
            self._report()

    # ---- connecting, again and again ----

    async def _run(self) -> None:
        """Connect, hold the session, and connect again after a loss, until ``close``: no
        error ends it, since nothing else would connect the robot again."""
        await self._identified.wait()  # it may come late, or never (Module.optional)
        await self._described.wait()
        await self._offered.wait()
        while not self._closing:
            try:
                await self._turn()
            except Exception:  # in what follows a connection, or in the wait itself
                log.exception("the cloud link failed between two connections")
                await self._pause(0.0, self._long_wait())  # a leave cuts it short

    async def _turn(self) -> None:
        """One connection, then the wait before the next."""
        ending: Ending | None = None
        wait = 0.0  # the least the robot waits before the next attempt
        try:
            ending = await self._connect()
        except NotSetUp as error:
            self._known(False)
            self._out_of_reach(error)
        except Held:
            self._hold_for_home()
        except Refused as refused:
            if refused.status == 410:
                self._needs_update("the cloud no longer speaks this version of the link")
            self._out_of_reach(refused)
            wait = refused.retry_after or 0.0
        except NoToken as error:
            self._out_of_reach(error)
            wait = error.retry_after or 0.0
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            self._out_of_reach(error)
        except Exception:  # try again soon, as after any other failure to connect
            log.exception("the cloud link failed")
        if ending is not None:
            wait = max(wait, await self._after(ending))
        if ending is not None and ending.greeted:
            self._waits, self._outage = 0, False
        # Asking sooner cannot lift an update's need or a hold: each waits in the band.
        banded = self.update_required or self.held
        backoff = self._long_wait() if banded else self._backoff(self._waits)
        self._waits += 1
        await self._pause(wait, backoff)

    def _out_of_reach(self, error: BaseException) -> None:
        """Log a failure to connect, once for each outage."""
        if not self._outage:
            log.warning("cannot reach the cloud: %s", error or type(error).__name__)
        self._outage = True

    async def _pause(self, least: float, backoff: float) -> None:
        """Wait before the next attempt: ``backoff``, or only ``least``, the Retry-After
        the robot was given, once it hurries to leave its home (leave)."""
        loop = asyncio.get_running_loop()
        since = loop.time()
        if not self._hurry.is_set():
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(least, backoff)):
                    await self._hurry.wait()
        if self._hurry.is_set():
            self._hurry.clear()
            await asyncio.sleep(max(0.0, since + least - loop.time()))

    def _backoff(self, waits: int, longest: float | None = None) -> float:
        """A random wait before the next attempt, up to ``longest`` where it is given:
        exponential backoff with full jitter, whose first wait is up to reconnect_first and
        each later one up to twice as long, by the ``waits`` in a row before it (Staying
        connected)."""
        if longest is None:
            longest = min(
                self.reconnect_max, self.reconnect_first * 2 ** min(waits, self._doublings)
            )
        return random.uniform(0, longest)

    @property
    def asks_again_within(self) -> float:
        return self.reconnect_max  # the top of _long_wait's band, which a robot held waits

    def _long_wait(self) -> float:
        """The wait before each attempt of a robot that the cloud refused, until its
        software changes: drawn anew each time between half of ``reconnect_max`` and
        ``reconnect_max``, never near zero, since trying sooner cannot succeed (Update
        required: AWS's "equal jitter"). So too for a robot that its home holds, until a
        person of that home acts (Held for its home). Also the wait after an error that the
        link does not expect, which every robot of a release may meet at once."""
        return random.uniform(self.reconnect_max / 2, self.reconnect_max)

    async def _connect(self) -> Ending:
        """One connection: get a token, open the WebSocket, and hold the session on it."""
        assert self._http is not None and self._token_schema is not None
        assert self.schema is not None and self.identity is not None
        token = await access_token(
            self._http,
            self.server,
            self.identity,
            self._token_schema,
            self.connect_timeout,
            self.assertion_lifetime,
            self.registration,
        )
        self._known(True)
        try:
            async with asyncio.timeout(self.connect_timeout):
                ws = await self._http.ws_connect(
                    _link_url(self.server),
                    headers={"Authorization": f"Bearer {token}"},
                    # aiohttp refuses an uncompressed message of max_msg_size bytes and
                    # more; the robot offers no compression, as aiohttp's client does not.
                    max_msg_size=MAX_MESSAGE + 1,
                    timeout=aiohttp.ClientWSTimeout(ws_close=self.connect_timeout),
                )
        except aiohttp.WSServerHandshakeError as error:
            raise Refused(error.status, retry_after(error.headers)) from None
        connection = Connection(ws, self.schema, self.connect_timeout)
        try:
            return await self._hold(connection)
        finally:
            await connection.give_up()  # closed already, unless something failed

    async def _hold(self, connection: Connection) -> Ending:
        """Say hello on ``connection``, then carry the session on it until it ends."""
        assert self.device is not None
        if self.session is not None and self.session.failed:
            await self._forget()  # it failed while no connection carried it: a new one
        hello = self._hello(self.device, self.session)
        # The conversation that the hello names ends, until the exchange is complete, on
        # the session that the exchange brings (Resuming a session, While the connection
        # is down).
        self.conversations.saying(hello.get("conversation"))
        greeted: tuple[Session, float] | Ending = Ending(greeted=False)
        try:
            greeted = await self._greet(connection, hello)
        finally:
            self.conversations.said(greeted[0] if isinstance(greeted, tuple) else None)
        if isinstance(greeted, Ending):
            return greeted
        session, interval = greeted
        self._report()
        self._ask_to_leave()
        try:
            return await connection.carry(session, interval)
        finally:
            session.connection = self.connection = None
            self.conversations.lost()
            if session.leave is not None and self._leaving is not None:
                self._hurry.set()  # the leave's answer may be lost with the connection
            self._report()

    async def _greet(
        self, connection: Connection, hello: dict[str, Any]
    ) -> tuple[Session, float] | Ending:
        """The hello exchange on ``connection``: the session that it carries then, and
        the seconds between its pings; or how the connection ends."""
        assert self.schema is not None
        resuming = self.session
        declared = {kind.name for kind in self.event_kinds}
        offered = self.audio is not None
        await connection.say(hello)
        try:
            async with asyncio.timeout(self.hello_timeout):
                answer = await connection.first()
        except TimeoutError:
            log.warning("the cloud did not answer the hello within %g s", self.hello_timeout)
            answer = Ending(greeted=False, reason="no_hello", message=NOT_IN_TIME)
        if isinstance(answer, Ending):
            return await connection.end(answer)
        if answer["resumed"]:
            if resuming is None or answer["session"] != resuming.id:
                log.warning("the cloud's hello resumes a session the robot did not name")
                return await connection.end(Ending(greeted=False, reason="no_hello"))
            if version(answer["protocol"]) != resuming.protocol:
                # A resumed session keeps its version; a cloud that no longer speaks it
                # opens a new one (Resuming a session, A changed term).
                log.warning("the cloud's hello resumes the session in another version")
                return await connection.end(Ending(greeted=False, reason="no_hello"))
        received = answer["received"] if answer["resumed"] else 0
        if answer["resumed"]:
            assert resuming is not None
            session = resuming
            if session.unreceived(received) is None:
                return await self._unresumable(session, connection)
            log.info("cloud session %s resumed", session.id)
        else:
            await self._forget()
            session = Session(self, answer["session"], next(self._numbers), self.schema)
            session.terms = {name: hello[name] for name in TERMS}
            session.protocol = version(answer["protocol"])
            self.session = session
            log.info("cloud session %s open (protocol %s)", session.id, answer["protocol"])
        took = await self._take_back(session, answer)  # before the robot sends anything else
        # What the cloud has not received, with what the session numbered meanwhile, such
        # as an answer or a tool's result: kept, and sent only here (SES-6).
        unreceived = session.unreceived(received)
        if unreceived is None:
            return await self._unresumable(session, connection)
        for text in unreceived:
            connection.write(text)
        session.events = frozenset(answer["events"]) & declared
        session.conversations = offered and answer["conversations"]
        session.connection = self.connection = connection
        session.greeted(hello, received)
        # What changed since the hello, and what it left out, after what was sent again.
        self._correct(session, report=took)
        while self._waiting:
            session.emit(*self._waiting.popleft())
        if self.update_required:
            log.info("the cloud accepts the robot's software again")
            self.update_required = False
        return session, answer["ping_interval"]

    async def _unresumable(self, session: Session, connection: Connection) -> Ending:
        """End the connection of ``session``, which no longer holds all that the cloud has
        not received: the next connection opens a new session (Resuming a session)."""
        log.warning("cannot resume the cloud session %s: too much was lost", session.id)
        await connection.finish("resume_failed")
        return Ending(greeted=True, reason="resume_failed")

    def _correct(self, session: Session, *, report: bool = False) -> None:
        """Tell the cloud each field of the robot that differs from what it holds; and,
        to ``report`` the choices that the robot took back, its update, changed or not
        (A device that lost its data)."""
        assert self.device is not None
        now = _changeable(self.device)
        changes = _changes(session.holds(), now, session.protocol)
        if report and "update" in now:
            changes["update"] = _within(session.protocol, now["update"])
        if changes:
            session.changed(changes)

    async def _take_back(self, session: Session, answer: Mapping[str, Any]) -> bool:
        """Have the robot take back the owner's choices that the cloud's ``answer`` gives,
        as a hello of 3.12 or later does to a robot that names its defaults, its update
        choices, and one of 3.15 or later its Drop In setting (A device that lost its
        data, Drop In): whether it gave any. The robot goes on after ``hello_timeout``
        without those not taken yet; their modules still take them, and they then come
        as any change."""
        choices = answer.get("choices", {})
        requests: list[UpdateRequest | DropInRequest] = []
        update = choices.get("update")
        if session.protocol >= LOST_DATA_SINCE and update:
            requests.append(
                UpdateRequest(
                    f"choices:{next(self._take_backs)}",
                    UpdateAction.TAKE_BACK,
                    automatic=update.get("automatic"),
                    channel=update.get("channel"),
                )
            )
        drop_in = choices.get("drop_in")
        if session.protocol >= DROP_IN_SINCE and drop_in is not None:
            number = next(self._take_backs)
            requests.append(DropInRequest(f"choices:{number}", drop_in["on"], take_back=True))
        if not requests:
            return False
        loop = asyncio.get_running_loop()
        taking = self._taking = {request.id: loop.create_future() for request in requests}
        for request in requests:
            self._requests.put_nowait(request)
        try:
            async with asyncio.timeout(self.hello_timeout):
                for taken in taking.values():
                    await asyncio.shield(taken)  # a timeout must not cancel what is not taken
        except TimeoutError:
            log.warning(
                "the robot took back %s of its owner's choices within %g s",
                "some" if any(taken.done() for taken in taking.values()) else "none",
                self.hello_timeout,
            )
        finally:
            self._taking = {}
        for taken in taking.values():
            state = taken.result() if taken.done() else None
            if self.device is None or isinstance(state, Refusal | None):
                continue
            if isinstance(state, UpdateState):
                self.device = dataclasses.replace(self.device, update=state)
            else:
                self.device = dataclasses.replace(self.device, drop_in=state)
        return True

    def _hello(self, device: DeviceInfo, resuming: Session | None) -> dict[str, Any]:
        """The robot's ``hello``: what it is, what its owner chose, what it can say, and
        how its updates go."""
        changeable = _changeable(device)
        if "update" in changeable:
            changeable["update"] = _greeting(changeable["update"])
        hello: dict[str, Any] = {
            "type": "hello",
            "protocol": PROTOCOL,
            "device": {"kind": device.kind, "model": device.model, "software": software_version()},
            "time": instant(time.time()),
            **changeable,
            "conversations": self.audio is not None,
            "media": [MEDIA] if self.audio is not None else [],
            "events": [
                {"name": kind.name, "description": kind.description, "schema": plain(kind.schema)}
                for kind in self.event_kinds
            ],
        }
        if resuming is not None:
            hello.update(resuming.terms)  # what the robot offers since waits for a new session
            hello["resume"] = {"session": resuming.id, "received": resuming.received}
        conversation = self.conversations.named()
        if conversation is not None:
            hello["conversation"] = conversation
        return hello

    async def _after(self, ending: Ending) -> float:
        """Act on how a connection ended. Returns the least wait before the next one."""
        if ending.reason is None:
            return 0.0  # lost: the next connection resumes the session
        await self._forget()
        if not ending.by_cloud:
            return 0.0
        if ending.reason == NEWER_VERSION:  # nothing went wrong: a session of its version follows
            log.info("the cloud ended an older session: the robot opens one of %s", PROTOCOL)
            return 0.0
        log.warning("the cloud ended the session: %s", ending.reason)
        if ending.reason in ("revoked", "left"):
            self._known(False)
        elif ending.reason == "update_required":
            self._needs_update("the cloud asks for it")
        elif ending.reason == REPLACED:
            return self._backoff(0, self.reconnect_max)  # keep to the newer connection
        return 0.0

    async def _forget(self) -> None:
        """The session is over: its calls in progress are cancelled."""
        session, self.session = self.session, None
        if session is None:
            return
        await session.close()
        for call in session.mcp.abandon():
            self._requests.put_nowait(CallCancelled(call))
        self._report()


async def _refuse_redirect(
    session: aiohttp.ClientSession, context: Any, params: aiohttp.TraceRequestRedirectParams
) -> None:
    """A redirect would carry the robot's token where it never chose to send it: the
    robot follows none (SEC-1), and takes one as a refusal."""
    raise Refused(params.response.status, None)


def _load_schemas(path: Path) -> tuple[Schema, Schema, Schema]:
    """From the protocol's schema.json: the schemas of the cloud's messages on the
    control channel, of the agents' in a room, and of the token endpoint's answer."""
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read the cloud link's schema: {error}") from None
    name = "platform/protocols/cloud/schema.json"
    return (
        Schema(name, {**schema, "$ref": "#/$defs/from_cloud"}),
        Schema(name, {**schema, "$ref": "#/$defs/from_agent"}),
        Schema(name, {**schema, "$ref": "#/$defs/token_response"}),
    )


def _link_url(server: str) -> str:
    """The control channel's address on ``server``: ``wss://``, or ``ws://`` for an
    ``http://`` server."""
    scheme, rest = server.rstrip("/").split("://", 1)
    return f"{'wss' if scheme == 'https' else 'ws'}://{rest}{LINK_PATH}"


def _changeable(device: DeviceInfo) -> dict[str, Any]:
    """The fields of the robot that ``device.changed`` changes, as the hello has them."""
    fields: dict[str, Any] = {
        "time_zone": device.time_zone,
        "languages": list(device.languages),
        "allowed_classes": sorted(str(safety) for safety in device.allowed_classes),
    }
    if device.update is not None:
        fields["update"] = _update(device.update)
    if device.drop_in is not None:
        fields["drop_in"] = _drop_in(device.drop_in)
    if device.setup is not None:
        fields["setup"] = _setup(device.setup)
    return fields


def _setup(state: SetupState) -> dict[str, Any]:
    """The robot's ``setup`` (Opening set-up): whether set-up is open on it."""
    return {"open": state.open}


def _refusals(request: Answered) -> Mapping[Refusal, str]:
    """Why the robot refuses ``request``, by its refusal, for the error's message."""
    if isinstance(request, DropInRequest):
        return DROP_IN_REFUSALS
    if isinstance(request, SetupRequest):
        return SETUP_REFUSALS
    return REFUSALS


def _drop_in(setting: DropIn) -> dict[str, Any]:
    """The robot's ``drop_in`` (Drop In): its setting, and whether it holds it only as
    its default."""
    return {"on": setting.on, "default": True} if setting.default else {"on": setting.on}


def _taken_back(request: Answered) -> bool:
    """Whether ``request`` takes back a choice that the cloud's hello gave."""
    if isinstance(request, SetupRequest):
        return False
    if isinstance(request, DropInRequest):
        return request.take_back
    return request.action is UpdateAction.TAKE_BACK


def _update(state: UpdateState) -> dict[str, Any]:
    """The robot's ``update`` (Updates), as 3.14 has it."""
    update: dict[str, Any] = {"channel": state.channel, "automatic": state.automatic}
    if state.channels:
        update["channels"] = list(state.channels)
    if state.defaults:
        update["defaults"] = list(state.defaults)
    if state.available is not None:
        update["available"] = state.available
    install = state.install
    if install is not None:
        update["install"] = {"version": install.version, "state": str(install.state)}
        if install.waiting_for is not None:
            update["install"]["waiting_for"] = str(install.waiting_for)
        if install.progress is not None:
            update["install"]["progress"] = install.progress
        if install.error is not None:
            update["install"]["error"] = str(install.error)
    return update


def _greeting(update: Mapping[str, Any]) -> dict[str, Any]:
    """``update`` as the robot's hello carries it, before the session's version is agreed:
    with the fields that a cloud of an earlier minor drops as unknown, but without those
    whose meaning a later minor changed (``INSTALL_NOT_IN_HELLO``)."""
    greeting = dict(update)
    if "install" in greeting:
        greeting["install"] = {
            name: value
            for name, value in greeting["install"].items()
            if name not in INSTALL_NOT_IN_HELLO
        }
    return greeting


def _within(protocol: tuple[int, int], update: Mapping[str, Any]) -> dict[str, Any]:
    """``update`` as a session of ``protocol`` carries it: without the fields of 3.9
    before it, nor those of 3.12, nor before 3.13 the install's progress, which the robot
    cannot tell as 3.12 counts it, since it downloads first. The hello comes before the
    cloud says its version, and carries the fields that an older cloud drops as unknown
    (Updates), but not the install's progress (``_greeting``)."""
    late: tuple[str, ...] = SINCE_LOST_DATA if protocol < LOST_DATA_SINCE else ()
    if protocol < REQUESTS_SINCE:
        late += SINCE_REQUESTS
    within = {name: value for name, value in update.items() if name not in late}
    unsent: tuple[str, ...] = INSTALL_SINCE_PER_STATE if protocol < PER_STATE_SINCE else ()
    if protocol < REQUESTS_SINCE:
        unsent += INSTALL_SINCE_REQUESTS
    if unsent and "install" in within:
        within["install"] = {
            name: value for name, value in within["install"].items() if name not in unsent
        }
    return within


def _changes(
    held: Mapping[str, Any], now: Mapping[str, Any], protocol: tuple[int, int]
) -> dict[str, Any]:
    """What ``device.changed`` says: the fields of ``now`` that differ from what the cloud
    ``held``. It carries ``update`` only in a session of 3.8 or later, and the fields of
    3.9 in it only in one of 3.9 or later, which it compares without them; ``drop_in``
    only in one of 3.15 or later (Drop In); and ``setup`` only in one of 3.16 or later
    (Opening set-up)."""
    held, now = dict(held), dict(now)
    for fields in (held, now):
        if "update" in fields:
            fields["update"] = _within(protocol, fields["update"])
    changes = {name: value for name, value in now.items() if held.get(name) != value}
    if protocol < UPDATE_SINCE:
        changes.pop("update", None)
    if protocol < DROP_IN_SINCE:
        changes.pop("drop_in", None)
    if protocol < SETUP_SINCE:
        changes.pop("setup", None)
    return changes
