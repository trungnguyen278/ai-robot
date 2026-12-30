# SPDX-License-Identifier: MIT
"""Conversations over the cloud link (platform/protocols/cloud/README.md,
Conversations): asked for and ended on the control channel, held in a LiveKit room of
their own (``room.py``). The robot holds one at a time."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from ai_robot.adapters.websocket.connection import DROP_IN_SINCE, ENDS_UNNAMED_SINCE
from ai_robot.core.tasks import start_task
from ai_robot.ports.cloud import (
    CloudPart,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DropInAnnounced,
    Interrupted,
    MediaClosed,
    RobotPart,
    SafetyClass,
    Speech,
    check_url,
)

if TYPE_CHECKING:
    from ai_robot.adapters.websocket.cloud import WebSocketCloud
    from ai_robot.adapters.websocket.session import Session

log = logging.getLogger(__name__)

# Why the robot refuses a Drop In that its privacy class, its setting or its mute does
# not allow, in the error's message: the same for each, so that the person learns no
# more than that it takes none now (Drop In, Opening one; ADR-0027, decision 5.2).
NO_DROP_IN_NOW = "the device takes no Drop In now"
NO_DROP_IN = "the robot takes no Drop In"  # for a device that takes none


class Room(Protocol):
    """A conversation's media: what ``room.py`` makes, and what tests replace."""

    async def run(self) -> str | None:
        """Join, and hold the room until it is left, or the cloud closed it, which a
        ``MediaClosed`` said: ``None``; or why it was lost."""

    async def hear(self, pcm: bytes) -> None:
        """What the robot hears."""

    async def interrupted(self, response: str) -> None:
        """The user spoke over ``response``."""

    async def leave(self) -> None:
        """Leave the room."""

    async def announced(self) -> None:
        """A Drop In's chime played, and its sign shows: the robot may publish its
        microphone."""


@dataclass
class Conversation:
    """A conversation in progress: the robot's, from its request, or the cloud's."""

    id: str
    listen: bool = True
    started: bool = False
    request: int | None = None  # the number of the robot's conversation.request
    kept: bytearray = field(default_factory=bytearray)  # heard before it has a room
    room: Room | None = None
    task: asyncio.Task[None] | None = None  # holds the room
    closed: bool = False  # the cloud closed its room: its end is on its way
    timer: asyncio.TimerHandle | None = None  # start_timeout; once closed, end_timeout
    # In a Drop In, the identity in the room of the person who drops in (Drop In).
    person: str | None = field(default=None, repr=False)


class Conversations:
    """The conversations of ``link``: the robot's part comes through ``converse``, the
    cloud's through the session (``on_start``, ``on_end``, ``on_error``), and what the
    agents say through the room."""

    def __init__(self, link: WebSocketCloud) -> None:
        self.link = link
        self.current: Conversation | None = None
        # The conversations over, oldest first, and whether the cloud was told of each end.
        self._ended: dict[str, bool] = {}
        # Whether the robot knows that its connection is down, and has not said its next
        # hello: no conversation.end goes then (Resuming a session, While the connection
        # is down).
        self._down = False
        self._naming: str | None = None  # the conversation that the hello said names
        self._held: str | None = None  # the reason of its end, if it ended since

    def named(self) -> str | None:
        """The conversation in progress, which a hello names."""
        current = self.current
        return current.id if current is not None and current.started else None

    @property
    def dropping_in(self) -> bool:
        """Whether a Drop In is in progress, or its end is on its way: a call that comes
        before that end was sent during the Drop In."""
        return self.current is not None and self.current.person is not None

    # ---- the link's connections ----

    def lost(self) -> None:
        """The robot knows that its connection is down."""
        self._down = True

    def saying(self, conversation: str | None) -> None:
        """The robot says a hello that names ``conversation``, if any."""
        self._down = False
        self._naming, self._held = conversation, None

    def said(self, session: Session | None) -> None:
        """The hello exchange is over: complete, on ``session``; or failed, and the robot
        knows that its connection is down. The conversation that the hello named, if it
        ended meanwhile, gets its end on ``session``; after a failure, on the session to
        resume, if it is of 3.9, whose cloud would hold the conversation, while in one of
        3.10 or later the next hello, which names none, ends it."""
        conversation, reason = self._naming, self._held
        self._naming = self._held = None
        if session is None:
            self._down = True
            kept = self.link.session
            if kept is not None and kept.protocol < ENDS_UNNAMED_SINCE:
                session = kept
        if session is not None and conversation is not None and reason is not None:
            _send_end(session, conversation, reason)

    async def close(self) -> None:
        """The link stops: leave the room, if there is one."""
        current, self.current = self.current, None
        if current is not None:
            await self._leave(current)

    async def end(self, reason: str) -> None:
        """End the conversation in progress, if any, for ``reason``, telling the cloud
        and the robot."""
        if self.current is not None:
            await self._end(self.current, reason, tell_cloud=True, tell_robot=True)

    # ---- the robot's part ----

    async def converse(self, part: RobotPart) -> None:
        if isinstance(part, ConversationRequest):
            await self._request(part)
            return
        current = self.current
        if current is None or part.conversation != current.id:
            return  # it crossed the end of its conversation
        if isinstance(part, Speech):
            await self._hear(current, part.pcm)
        elif isinstance(part, Interrupted):
            if current.room is not None:
                await current.room.interrupted(part.response)
        elif isinstance(part, DropInAnnounced):
            if current.room is not None and current.person is not None:
                await current.room.announced()
        elif isinstance(part, ConversationEnd):
            await self._end(current, part.reason, tell_cloud=True, tell_robot=False)

    async def _request(self, part: ConversationRequest) -> None:
        current = self.current
        closed = current is not None and current.closed
        if self.dropping_in and not closed:  # none of its own during a Drop In (SES-8)
            self._tell(ConversationEnd(part.conversation, "unavailable"))
            return
        if current is not None:  # the robot ends one before it asks for another
            reason = "media_lost" if closed else "user"
            await self._end(current, reason, tell_cloud=True, tell_robot=False)
        if self.link.leaving:
            self._tell(ConversationEnd(part.conversation, "unavailable"))
            return
        session = self.link.session
        if session is None or self.link.connection is None:
            self._tell(ConversationEnd(part.conversation, "offline"))
            return
        if not session.conversations:
            self._tell(ConversationEnd(part.conversation, "unavailable"))
            return
        request = session.send(
            {
                "type": "conversation.request",
                "conversation": part.conversation,
                "trigger": str(part.trigger),
                "context": part.context,
            }
        )
        conversation = Conversation(part.conversation, request=request)
        loop = asyncio.get_running_loop()
        conversation.timer = loop.call_later(
            self.link.start_timeout, self._answer_late, conversation
        )
        self.current = conversation

    def _answer_late(self, conversation: Conversation) -> None:
        start_task(self._no_answer(conversation), "ending an unanswered conversation", log)

    async def _no_answer(self, conversation: Conversation) -> None:
        if self.current is conversation and not conversation.started:
            log.warning("the cloud did not answer the request for conversation %s", conversation.id)
            await self._end(conversation, "no_answer", tell_cloud=True, tell_robot=True)

    async def _hear(self, conversation: Conversation, pcm: bytes) -> None:
        if not conversation.listen or conversation.closed:
            return
        if conversation.room is not None:
            await conversation.room.hear(pcm)
            return
        conversation.kept.extend(pcm)
        excess = len(conversation.kept) - self._most_kept()
        if excess > 0:  # the oldest go: the conversation's limits end it long before
            frame = self._frame_bytes()
            del conversation.kept[: -(-excess // frame) * frame]

    # ---- the cloud's part, on the control channel ----

    async def on_start(self, seq: int, message: Mapping[str, Any]) -> None:
        conversation_id, listen = message["conversation"], message["listen"]
        current = self.current
        if current is not None and current.id == conversation_id and not current.started:
            current.started = True
            current.listen = listen
            if current.timer is not None:
                current.timer.cancel()
            self._tell(ConversationStart(conversation_id, listen))
            await self._join(current, message["media"])
            return
        if conversation_id in self._ended:
            session = self.link.session
            if not self._ended[conversation_id] and session is not None:
                # The robot gave the request up while it knew its connection was down, and
                # did not say so: it says so now, so that the cloud does not hold the
                # conversation (Opening one, since 3.10).
                self._ended[conversation_id] = True
                _send_end(session, conversation_id, "no_answer")
            return  # otherwise it crossed the end of one the robot ended
        # A field of 3.15, which a session of an earlier version does not know: it reads
        # the start as any other (Messages, Unknown content), as it does the choices.
        session = self.link.session
        known = session is not None and session.protocol >= DROP_IN_SINCE
        drop_in = message.get("drop_in") if known else None
        refusal = self._refusal(listen, drop_in=drop_in is not None)
        if refusal is not None:
            code, text = refusal
            log.info("refusing conversation %s: %s", conversation_id, text)
            if session is not None:
                session.error(seq, code, text)
            return
        if drop_in is not None:  # never its name in a log (PRIV-5)
            log.info("the cloud opens Drop In %s", conversation_id)
            conversation = Conversation(
                conversation_id, listen=listen, started=True, person=drop_in["identity"]
            )
            start = ConversationStart(conversation_id, listen, drop_in=drop_in["name"])
        else:
            log.info("the cloud opens conversation %s", conversation_id)
            conversation = Conversation(conversation_id, listen=listen, started=True)
            start = ConversationStart(conversation_id, listen)
        self.current = conversation
        self._tell(start)
        await self._join(conversation, message["media"])

    def _refusal(self, listen: bool, *, drop_in: bool) -> tuple[str, str] | None:
        """Why the robot refuses a conversation the cloud opens, if it does: a Drop In
        before another conversation, while its privacy class, its setting or its mute
        does not allow one, with one message for all (Drop In, Opening one)."""
        session, device = self.link.session, self.link.device
        if drop_in:
            if device is None or device.drop_in is None:
                return "not_supported", NO_DROP_IN
            held = not self.link.leaving and session is not None and session.conversations
            if not (device.takes_drop_in and held and self.link.may_listen):
                return "not_allowed", NO_DROP_IN_NOW
        if self.link.leaving:
            return "not_allowed", "the robot is leaving its home"
        if session is None or not session.conversations:
            return "not_allowed", "the robot holds no conversations in this session"
        if self.current is not None:
            return "busy", "the robot is in another conversation"
        if listen and (device is None or SafetyClass.PRIVACY not in device.allowed_classes):
            return "not_allowed", "the owner does not allow the cloud to listen"
        if listen and not self.link.may_listen:
            return "not_allowed", "the robot's microphones are off"
        return None

    async def on_end(self, seq: int, message: Mapping[str, Any]) -> None:
        conversation_id = message["conversation"]
        current = self.current
        if current is not None and current.id == conversation_id:
            log.info("the cloud ends conversation %s: %s", conversation_id, message["reason"])
            await self._end(current, message["reason"], tell_cloud=False, tell_robot=True)
        elif conversation_id not in self._ended:
            session = self.link.session
            if session is not None:
                text = f"conversation {conversation_id} is not active"
                session.error(seq, "unknown_conversation", text)

    async def on_error(self, message: Mapping[str, Any]) -> bool:
        """Whether the cloud's error answers the robot's request, which then fails."""
        current = self.current
        if current is None or current.started or message["reply_to"] != current.request:
            return False
        log.warning("the cloud refuses conversation %s: %s", current.id, message["code"])
        await self._end(current, message["code"], tell_cloud=False, tell_robot=True)
        return True

    # ---- the room ----

    async def _join(self, conversation: Conversation, media: Mapping[str, Any]) -> None:
        livekit = media.get("livekit")
        try:
            if not isinstance(livekit, Mapping):
                raise ValueError("the conversation's media is not LiveKit")
            url = check_url("the room's url", livekit["url"], ("wss", "ws"))
        except ValueError as error:
            log.warning("cannot join conversation %s: %s", conversation.id, error)
            await self._end(conversation, "error", tell_cloud=True, tell_robot=True)
            return
        link = self.link
        assert link.audio is not None and link.agent_schema is not None
        room = link.room_factory(
            conversation=conversation.id,
            url=url,
            token=livekit["token"],
            listen=conversation.listen,
            audio=link.audio,
            kept=bytes(conversation.kept),
            most_kept=self._most_kept(),
            schema=link.agent_schema,
            heard=lambda part: self._from_room(conversation, part),
            agent_timeout=link.agent_timeout,
            connect_timeout=link.connect_timeout,
            rate=link.rate,
            burst=link.burst,
            backlog=link.backlog,
            most_warned=link.most_warned,
            permissions_again=link.permissions_again,
            voice_frame_ms=link.voice_frame_ms,
            person=conversation.person,
        )
        conversation.kept = bytearray()
        conversation.room = room
        conversation.task = start_task(
            self._hold(conversation, room), f"the conversation {conversation.id}", log
        )

    async def _hold(self, conversation: Conversation, room: Room) -> None:
        try:
            reason = await room.run()
        except Exception:  # a failure of the room ends its conversation, not the robot
            log.exception("the room of conversation %s failed", conversation.id)
            reason = "error"
        if conversation.closed:
            await room.leave()  # what the robot held for the room goes, before the end comes
        elif reason is not None and self.current is conversation:
            await self._end(conversation, reason, tell_cloud=True, tell_robot=True)

    def _from_room(self, conversation: Conversation, part: CloudPart) -> None:
        if self.current is not conversation or conversation.closed:
            return
        if isinstance(part, MediaClosed):
            # Its end is on its way on the control channel. The robot holds the conversation
            # until then, and a hello names it (The room, A room that the cloud closed).
            conversation.closed = True
            loop = asyncio.get_running_loop()
            conversation.timer = loop.call_later(
                self.link.end_timeout, self._end_late, conversation
            )
        self._tell(part)

    def _end_late(self, conversation: Conversation) -> None:
        start_task(self._no_end(conversation), "ending a conversation with no room", log)

    async def _no_end(self, conversation: Conversation) -> None:
        if self.current is conversation:
            log.warning("no end came for conversation %s, whose room is closed", conversation.id)
            await self._end(conversation, "media_lost", tell_cloud=True, tell_robot=True)

    # ---- ending ----

    async def _end(
        self, conversation: Conversation, reason: str, *, tell_cloud: bool, tell_robot: bool
    ) -> None:
        """End ``conversation``, telling the cloud and the robot as asked."""
        if self.current is not conversation:
            return
        self.current = None
        if conversation.timer is not None:
            conversation.timer.cancel()
        told = True
        if tell_cloud:
            told = self._tell_cloud(conversation.id, reason)
        self._ended[conversation.id] = told
        if len(self._ended) > self.link.ended_kept:
            del self._ended[next(iter(self._ended))]
        if tell_robot:
            self._tell(ConversationEnd(conversation.id, reason))
        await self._leave(conversation)

    def _tell_cloud(self, conversation: str, reason: str) -> bool:
        """Tell the cloud that ``conversation`` ended for ``reason``, now or once the hello
        exchange that names it is complete; unless the robot knows that its connection is
        down, in a session of 3.10 or later, and its next hello, which names none, ends it
        (Resuming a session, While the connection is down). Returns whether the cloud
        learns of the end."""
        if conversation == self._naming:
            self._held = reason
            return True
        session = self.link.session
        if session is None:
            return True  # no session holds it
        if self._down and session.protocol >= ENDS_UNNAMED_SINCE:
            return False
        _send_end(session, conversation, reason)
        return True

    async def _leave(self, conversation: Conversation) -> None:
        if conversation.timer is not None:
            conversation.timer.cancel()
        if conversation.room is not None:
            await conversation.room.leave()
        task = conversation.task
        if task is not None and task is not asyncio.current_task():
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # ---- helpers ----

    def _tell(self, part: CloudPart) -> None:
        self.link.heard(part)

    def _most_kept(self) -> int:
        """The most the robot keeps before an agent listens: as much as it may wait for
        the cloud and its agent."""
        audio = self.link.audio
        assert audio is not None
        seconds = self.link.start_timeout + self.link.agent_timeout
        return round(seconds * audio.speech.bytes_per_second)

    def _frame_bytes(self) -> int:
        audio = self.link.audio
        assert audio is not None
        return audio.speech.frame_bytes


def _send_end(session: Session, conversation: str, reason: str) -> None:
    session.send({"type": "conversation.end", "conversation": conversation, "reason": reason})
