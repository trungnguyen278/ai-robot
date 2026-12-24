# SPDX-License-Identifier: MIT
"""A session of the control channel (platform/protocols/cloud/README.md, Resuming a
session).

A session runs from the cloud's ``hello`` that opens it to a ``bye``, across as many
connections as it needs. It numbers what the robot sends, and keeps it until the cloud
has received it, so that the next connection can send it again. It takes the cloud's
messages once each and in order, at the rate the robot allows, and answers them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from ai_robot.adapters.websocket.connection import DROP_IN_SINCE, REQUESTS_SINCE, SETUP_SINCE
from ai_robot.adapters.websocket.mcp import McpServer
from ai_robot.core.data import Schema, write_json
from ai_robot.core.tasks import start_task
from ai_robot.ports.cloud import DropInRequest, SetupRequest
from ai_robot.ports.updates import UpdateAction, UpdateNotice, UpdateRequest

if TYPE_CHECKING:
    from ai_robot.adapters.websocket.cloud import WebSocketCloud

log = logging.getLogger(__name__)

# Fixed by the protocol (platform/protocols/cloud/README.md and schema.json).
MAX_MESSAGE = 1 << 20  # bytes in a message
MAX_ERROR = 1024  # characters in an error's message
# The fields of the hello that device.changed changes (device.changed).
CHANGEABLE = ("time_zone", "languages", "allowed_classes", "update", "drop_in", "setup")
# The owner's update requests, by the type of the cloud's message (Update requests).
UPDATE_ACTIONS = {
    "update.install": UpdateAction.INSTALL,
    "update.cancel": UpdateAction.CANCEL,
    "update.configure": UpdateAction.CONFIGURE,
}
# The cloud's messages that came with a later minor than the link's first, by the version
# that added each (Messages). A session of an earlier version does not know them.
SINCE = {
    "update.notice": REQUESTS_SINCE,
    "update.install": REQUESTS_SINCE,
    "update.cancel": REQUESTS_SINCE,
    "update.configure": REQUESTS_SINCE,
    "drop_in.configure": DROP_IN_SINCE,
    "setup.open": SETUP_SINCE,
}

# How this implementation works, which nobody needs to tune.
DROP_REPORT = 10.0  # seconds between two reports of dropped messages
# What a log names once that the robot ignores (kinds of message, senders), at most: the
# other side chooses them, and remembering each would hold memory without end.
MAX_WARNED = 32


class Carrier(Protocol):
    """The connection that carries a session."""

    def write(self, text: str) -> None:
        """Send ``text`` after what was written before it."""


class Bucket:
    """A token bucket: ``rate`` messages a second, in bursts of up to ``burst``."""

    def __init__(self, rate: float, burst: int) -> None:
        self.rate = rate
        self.burst = burst
        self._tokens = float(burst)
        self._at = time.monotonic()

    async def take(self) -> None:
        """Wait for a token, then use it."""
        while True:
            now = time.monotonic()
            self._tokens = min(self.burst, self._tokens + (now - self._at) * self.rate)
            self._at = now
            if self._tokens >= 1:
                self._tokens -= 1
                return
            await asyncio.sleep((1 - self._tokens) / self.rate)


class Session:
    """A session with the cloud, which ``link`` holds.

    ``id`` is the cloud's identifier of the session; ``number`` tells its calls from those
    of the link's other sessions; ``schema`` checks the cloud's messages. ``connection``
    is the connection that carries the session now, if any: what the session sends goes
    out on it at once, and is kept for the next connection otherwise.
    """

    def __init__(self, link: WebSocketCloud, session_id: str, number: int, schema: Schema) -> None:
        self.link = link
        self.id = session_id
        self.number = number
        self.schema = schema
        self.events: frozenset[str] = frozenset()  # the events the cloud subscribed to
        self.conversations = False  # whether both sides hold conversations
        self.protocol = (0, 0)  # the version of the link the cloud speaks, from its hello
        self.terms: dict[str, Any] = {}  # what the robot's hello that opened it set
        self.leave: int | None = None  # the number of the robot's leave, while one is asked
        self.sent = 0  # the number of the last message the robot sent
        self.received = 0  # the number of the last message received from the cloud
        self.kept: deque[tuple[int, str]] = deque()  # sent, and not yet received
        # What the cloud holds of each changeable field, once it has every message the
        # robot sent: the field's value, and the number of the last message that set it (0
        # for the hello).
        self.told: dict[str, tuple[int, Any]] = {}
        # The owner's update requests that the robot has not answered yet: their number,
        # by the id the link gave them.
        self.asked: dict[str, int] = {}
        self.connection: Carrier | None = None
        self.mcp = McpServer(
            number=number,
            catalogue=lambda: link.capabilities,
            catalogue_ttl=link.catalogue_ttl,
            send=self._send_mcp,
            called=link.called,
            cancelled=link.cancelled,
        )
        self._inbox: asyncio.Queue[tuple[int, Mapping[str, Any]]] = asyncio.Queue(
            maxsize=link.backlog
        )
        self._bucket = Bucket(link.rate, link.burst)
        self._dropped = 0  # messages dropped since the last report
        self._reported = -DROP_REPORT  # when dropped messages were last reported
        self._warned: set[str] = set()
        self._closed = False  # set by ``close``, the only end of handling that is not a failure
        # Handles the cloud's messages until the session closes, and ends before only if
        # it fails, which ``start_task`` and ``_ended`` log: the session cannot go on then.
        self.handling = start_task(self._handle_all(), f"the cloud session {session_id}", log)
        self.handling.add_done_callback(self._ended)

    @property
    def failed(self) -> bool:
        """Whether handling the cloud's messages ended though the session did not close:
        the session cannot go on, and the link ends it, as a conversation ends when its room
        fails. A cancellation that ``close`` did not make is a failure too."""
        return self.handling.done() and not self._closed

    def _ended(self, task: asyncio.Task[None]) -> None:
        if task.cancelled() and not self._closed:  # ``start_task`` logs the other failures
            log.error("%s failed: it was cancelled, though nothing closed it", task.get_name())

    async def close(self) -> None:
        """The session is over: stop handling the cloud's messages."""
        self._closed = True
        self.handling.cancel()
        await asyncio.gather(self.handling, return_exceptions=True)

    # ---- sending ----

    def send(self, message: dict[str, Any]) -> int | None:
        """Number ``message``, keep it until the cloud has received it, and send it now
        if a connection carries the session. Returns its number, or ``None`` if the cloud
        cannot take it, which is logged, and not sent: it is not JSON that every side can
        hold (ai-platform's ADR-0014), or it is larger than the protocol allows."""
        number = self.sent + 1
        try:
            text = write_json({"type": message["type"], "seq": number, **message})
        except ValueError as error:
            log.error(
                "a %s message is not JSON that every side can hold (%s): not sent",
                message["type"],
                error,
            )
            return None
        if len(text) > MAX_MESSAGE:  # write_json() writes ASCII only: a byte a character
            log.error("a %s message is larger than the protocol allows: not sent", message["type"])
            return None
        self.sent = number
        self.kept.append((number, text))
        if len(self.kept) > self.link.replay:
            self.kept.popleft()  # the session can no longer resume before it
        if self.connection is not None:
            self.connection.write(text)
        return number

    def _send_mcp(self, payload: dict[str, Any], reply_to: int | None) -> bool:
        message: dict[str, Any] = {"type": "mcp"}
        if reply_to is not None:
            message["reply_to"] = reply_to
        message["payload"] = payload
        return self.send(message) is not None

    def error(self, reply_to: int, code: str, text: str) -> None:
        """Answer the cloud's message ``reply_to`` with an error."""
        message = {"type": "error", "reply_to": reply_to, "code": code, "message": text[:MAX_ERROR]}
        self.send(message)

    def emit(self, name: str, data: Mapping[str, Any], when: float) -> None:
        """Send the event ``name``, which happened ``when``, if the cloud subscribed to
        it."""
        if name in self.events:
            self.send({"type": "event", "name": name, "time": instant(when), "data": data})

    def changed(self, fields: Mapping[str, Any], reply_to: int | None = None) -> None:
        """Tell the cloud what changed: ``device.changed``, which answers the cloud's
        message ``reply_to``, if any."""
        message: dict[str, Any] = {"type": "device.changed"}
        if reply_to is not None:
            message["reply_to"] = reply_to
        number = self.send({**message, **fields})
        if number is not None:
            for name, value in fields.items():
                self.told[name] = number, value

    def greeted(self, hello: Mapping[str, Any], received: int) -> None:
        """The cloud applies the robot's ``hello``, then each message sent after
        ``received``, which the robot sends again: a field that one of those sets holds
        the last such value, and the others the hello's (Resuming a session, What changed
        while the connection was lost)."""
        for name in CHANGEABLE:
            if name in hello and self.told.get(name, (0, None))[0] <= received:
                self.told[name] = 0, hello[name]

    def holds(self) -> dict[str, Any]:
        """What the cloud holds of the changeable fields, once it has every message the
        robot sent."""
        return {name: value for name, (_, value) in self.told.items()}

    def acknowledge(self, received: int) -> None:
        """The cloud has received every message up to ``received``: forget them."""
        while self.kept and self.kept[0][0] <= received:
            self.kept.popleft()

    def unreceived(self, received: int) -> list[str] | None:
        """What the cloud has not received, when it has received up to ``received``: to
        send again, in order. ``None`` if the session no longer holds all of it."""
        if received > self.sent:
            return None  # the cloud speaks of messages the robot never sent
        self.acknowledge(received)
        if len(self.kept) < self.sent - received:
            return None
        return [text for _, text in self.kept]

    # ---- receiving ----

    def receive(self, seq: int, message: Mapping[str, Any]) -> bool:
        """The cloud's message number ``seq``, in the order it came. Returns ``False``
        if it skipped a number: the session must end."""
        if seq <= self.received:
            return True  # sent again on a new connection, and taken already (SES-6)
        if seq != self.received + 1:
            return False
        self.received = seq
        try:
            self._inbox.put_nowait((seq, message))
        except asyncio.QueueFull:
            self._drop(seq)
        return True

    def _drop(self, seq: int) -> None:
        """Drop the message ``seq``: too many wait their turn. Say so now and then."""
        self._dropped += 1
        now = time.monotonic()
        if now - self._reported >= DROP_REPORT:
            self._reported = now
            what = "too many messages; some were dropped"
            log.warning("dropping messages from the cloud: %s (%d)", what, self._dropped)
            self._dropped = 0
            self.error(seq, "rate_limited", what)

    async def _handle_all(self) -> None:
        while True:
            seq, message = await self._inbox.get()
            await self._bucket.take()
            try:
                await self._handle(seq, message)
            except Exception:  # a failure must not end the session
                log.exception("handling the cloud's message %d failed", seq)
                self.error(seq, "internal", "the robot failed to handle the message")

    async def _handle(self, seq: int, message: Mapping[str, Any]) -> None:
        problem = self.schema.problem(message)
        if problem is not None:
            log.warning("the cloud's message %d is not valid: %s", seq, problem)
            self.error(seq, "invalid_message", problem)
            return
        kind = message["type"]
        conversations = self.link.conversations
        if self.protocol < SINCE.get(kind, self.protocol):  # a type not listed: known
            # The session's version does not know it, whatever the robot's does: ignored,
            # as each side ignores the message types it does not know (Messages, Unknown
            # content). A cloud sends none such (Update notices, Update requests, Drop In,
            # Opening set-up).
            self._ignore(kind)
        elif kind == "mcp":
            self.mcp.handle(message["payload"], seq)
        elif kind == "conversation.start":
            await conversations.on_start(seq, message)
        elif kind == "conversation.end":
            await conversations.on_end(seq, message)
        elif kind in UPDATE_ACTIONS:
            request = UpdateRequest(
                f"{self.number}:{seq}",
                UPDATE_ACTIONS[kind],
                message.get("version"),
                message.get("automatic"),
                message.get("channel"),
            )
            self.asked[request.id] = seq
            self.link.asked(request)
        elif kind == "drop_in.configure":
            device = self.link.device
            if device is None or device.drop_in is None:
                self.error(seq, "not_supported", "the robot takes no Drop In")
                return
            drop_in = DropInRequest(f"{self.number}:{seq}", message["on"])
            self.asked[drop_in.id] = seq
            self.link.asked(drop_in)
        elif kind == "setup.open":
            device = self.link.device
            if device is None or device.setup is None:
                self.error(seq, "not_supported", "the robot does not open set-up on request")
                return
            setup = SetupRequest(f"{self.number}:{seq}")
            self.asked[setup.id] = seq
            self.link.asked(setup)
        elif kind == "update.notice":
            self.link.noticed(UpdateNotice(message["channel"], message["version"]))
        elif kind == "error":
            if self.leave is not None and message["reply_to"] == self.leave:
                self.link.refused_leave(self, message["code"])
            elif not await conversations.on_error(message):
                # The cloud's text, quoted: a line break in it must not start a log line.
                log.warning(
                    "the cloud reports %s about message %d: %r",
                    message["code"],
                    message["reply_to"],
                    message["message"],
                )
        else:
            self._ignore(kind)

    def _ignore(self, kind: str) -> None:
        if kind not in self._warned and len(self._warned) < MAX_WARNED:
            self._warned.add(kind)
            log.info("ignoring %s messages from the cloud", kind)


def instant(when: float) -> str:
    """``when``, in seconds since the epoch, in RFC 3339 and UTC, to the millisecond."""
    moment = datetime.fromtimestamp(when, UTC).isoformat(timespec="milliseconds")
    return moment.replace("+00:00", "Z")
