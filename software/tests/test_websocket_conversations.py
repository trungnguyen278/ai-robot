# SPDX-License-Identifier: MIT
"""Conversations over the link (platform/protocols/cloud/README.md, Conversations), as
the control channel carries them: asked for, started, refused and ended. Each room is a
fake that the test plays; tests/test_conversation_room.py runs the real one."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
import waiting
from fake_cloud import TIMEOUT, CloudSide, FakeCloud
from test_websocket_cloud import (
    DEVICE,
    LAMP,
    OTHER_SESSION,
    SESSION,
    SETTINGS,
    reconnection,
    robot_and_cloud,
)
from waiting import within

from ai_robot.adapters.websocket.cloud import TERMS, WebSocketCloud
from ai_robot.ports import (
    AudioFormat,
    CloudPart,
    ConversationAudio,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DeviceInfo,
    Interrupted,
    MediaClosed,
    SafetyClass,
    Speech,
    Trigger,
    TurnStart,
)

AUDIO = ConversationAudio(AudioFormat(16000, 1), AudioFormat(16000, 1))
MINE = "01a18086-9160-765a-a90f-9dd0604d45f2"  # a conversation the robot asks for
THEIRS = "01a18086-9160-765a-a90f-9dd0604d45f3"  # one the cloud opens
ANOTHER = "01a18086-9160-765a-a90f-9dd0604d45f4"  # one the robot asks for next
MEDIA = {"livekit": {"url": "ws://127.0.0.1:7880", "token": "room-token"}}
LISTENING = DeviceInfo(
    "robot",
    "concept-v0",
    ("vi",),
    "Asia/Ho_Chi_Minh",
    {SafetyClass.INFORMATIONAL, SafetyClass.PRIVACY},
)


class FakeRoom:
    """A conversation's room, which the test plays: what the robot hears in it, and how
    it ends."""

    def __init__(self, **settings: Any) -> None:
        self.settings = settings
        self.heard = bytearray(settings["kept"])
        self.interruptions: list[str] = []
        self.left = False
        self.announcements = 0  # how many times it was told a Drop In's chime played
        self.lingers = False  # holds on once the robot has left it, until the test ends it
        self._ended: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()

    async def run(self) -> str | None:
        return await self._ended

    async def hear(self, pcm: bytes) -> None:
        self.heard.extend(pcm)

    async def interrupted(self, response: str) -> None:
        self.interruptions.append(response)

    async def announced(self) -> None:
        self.announcements += 1

    async def leave(self) -> None:
        self.left = True
        if not self.lingers:
            self.end()

    def say(self, part: CloudPart) -> None:
        """An agent says ``part``."""
        self.settings["heard"](part)

    def lose(self, reason: str) -> None:
        self._ended.set_result(reason)

    def close(self) -> None:
        """The cloud closes the room (The room, A room that the cloud closed)."""
        self.say(MediaClosed(self.settings["conversation"]))
        self.end()

    def end(self) -> None:
        if not self._ended.done():
            self._ended.set_result(None)


def rooms_of(link: WebSocketCloud) -> list[FakeRoom]:
    """The rooms the link makes, from now on."""
    rooms: list[FakeRoom] = []

    def make(**settings: Any) -> FakeRoom:
        rooms.append(FakeRoom(**settings))
        return rooms[-1]

    link.room_factory = make
    return rooms


async def talking(
    link: WebSocketCloud, cloud: FakeCloud, device: DeviceInfo = DEVICE, **hello: Any
) -> tuple[CloudSide, dict[str, Any]]:
    """A session with conversations; returns the cloud's side, and the robot's hello."""
    await link.describe(device)
    await link.offer([LAMP], [], conversation=AUDIO)
    side = await cloud.connection()
    said = await side.next("hello")
    await side.hello(conversations=True, **hello)
    await waiting.until(lambda: link.connection is not None, TIMEOUT)
    return side, said


async def told(link: WebSocketCloud) -> CloudPart:
    """What the link tells the robot next."""
    return await within(link.conversation(), TIMEOUT)


async def asked(link: WebSocketCloud, side: CloudSide) -> dict[str, Any]:
    """The robot asks for a conversation; returns the request the cloud received."""
    await link.converse(ConversationRequest(MINE, Trigger.WAKE_WORD, {"battery": 50.0}))
    return await side.next("conversation.request")


async def started(link: WebSocketCloud, side: CloudSide, rooms: list[FakeRoom]) -> FakeRoom:
    """The robot's conversation, which the cloud starts: number 1 each way."""
    request = await asked(link, side)
    start = {"conversation": MINE, "listen": True, "media": MEDIA}
    await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
    assert await told(link) == ConversationStart(MINE, listen=True)
    await waiting.until(lambda: rooms, TIMEOUT)
    return rooms[0]


async def offline(cloud: FakeCloud, side: CloudSide) -> None:
    """Lose ``side``'s connection, and keep the robot from connecting again until the
    test sets ``cloud.refuse`` back to None."""
    cloud.refuse = 503
    await side.close()
    await waiting.until(lambda: cloud.refusals > 0, TIMEOUT)


def run(main: Callable[[], Any]) -> None:
    asyncio.run(main())


def test_a_robot_that_holds_conversations_says_so() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            _, said = await talking(link, cloud)
            assert (said["conversations"], said["media"]) == (True, ["livekit"])
            assert link.session is not None and link.session.conversations

    run(main)


def test_a_resuming_hello_repeats_the_terms_that_opened_the_session() -> None:
    """A resume keeps the terms that the session's first hello set, and one that changed
    them would get a new session (hello, since 3.7): conversations offered since wait for
    the robot's next session."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([LAMP], [])
            side = await cloud.connection()
            first = await side.next("hello")
            await side.hello()
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            await link.offer([LAMP], [], conversation=AUDIO)
            side, again = await reconnection(cloud, side)
            assert again["resume"] == {"session": SESSION, "received": 0}
            assert {name: again[name] for name in TERMS} == {name: first[name] for name in TERMS}
            assert (again["conversations"], again["media"]) == (False, [])
            await side.hello(resumed=True, received=0)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            await side.send({"type": "bye", "reason": "replaced"})  # the session ends
            side = await cloud.connection()
            new = await side.next("hello")
            assert "resume" not in new
            assert (new["conversations"], new["media"]) == (True, ["livekit"])

    run(main)


def test_the_robots_conversation_starts_in_a_room() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            assert request["conversation"] == MINE and request["trigger"] == "wake_word"
            assert request["context"] == {"battery": 50.0}
            await link.converse(Speech(MINE, b"ab"))  # kept until an agent listens
            start = {"conversation": MINE, "listen": True, "media": MEDIA}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            assert await told(link) == ConversationStart(MINE, listen=True)
            await waiting.until(lambda: rooms, TIMEOUT)
            (room,) = rooms
            settings = room.settings
            assert (settings["url"], settings["token"]) == ("ws://127.0.0.1:7880", "room-token")
            assert settings["listen"] is True and settings["conversation"] == MINE
            await link.converse(Speech(MINE, b"cd"))
            assert bytes(room.heard) == b"abcd"
            room.say(TurnStart(MINE, "t1"))
            assert await told(link) == TurnStart(MINE, "t1")
            await link.converse(Interrupted(MINE, "a1"))
            assert room.interruptions == ["a1"]
            await link.converse(ConversationEnd(MINE, "idle"))
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, "idle")
            assert room.left
            room.say(TurnStart(MINE, "t2"))  # crossed the end: it does not reach the robot
            with pytest.raises(TimeoutError):
                await within(link.conversation(), 0.2)
            await link.converse(Speech(MINE, b"ef"))
            assert bytes(room.heard) == b"abcd"

    run(main)


@pytest.mark.parametrize("code", ["limit_reached", "unavailable"])
def test_a_request_the_cloud_refuses_ends_with_its_error(code: str) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            error = {"code": code, "message": "not now", "retry_after": 60}
            await side.send({"type": "error", "reply_to": request["seq"], **error})
            assert await told(link) == ConversationEnd(MINE, code)
            assert side.pending() == []  # the cloud knows: no end to send

    run(main)


def test_a_request_the_cloud_does_not_answer_ends() -> None:
    async def main() -> None:
        async with robot_and_cloud(start_timeout=0.2) as (link, cloud):
            side, _ = await talking(link, cloud)
            await asked(link, side)
            assert await told(link) == ConversationEnd(MINE, "no_answer")
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, "no_answer")

    run(main)


def test_without_a_session_a_request_ends_at_once() -> None:
    async def main() -> None:
        async with robot_and_cloud(known=False) as (link, _):
            await link.describe(DEVICE)
            await link.offer([], [], conversation=AUDIO)
            await link.converse(ConversationRequest(MINE, Trigger.WAKE_WORD))
            assert await told(link) == ConversationEnd(MINE, "offline")

    run(main)


def test_what_the_robot_heard_before_the_agent_is_bounded() -> None:
    async def main() -> None:
        async with robot_and_cloud(start_timeout=0.05, agent_timeout=0.05) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            heard = bytes(range(256)) * 20  # 5120 bytes; 0.1 s holds 3200
            await link.converse(Speech(MINE, heard))
            start = {"conversation": MINE, "listen": True, "media": MEDIA}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            await waiting.until(lambda: rooms, TIMEOUT)
            assert bytes(rooms[0].heard) == heard[-3200:]  # the latest, in whole frames

    run(main)


@pytest.mark.parametrize("listen", [True, False])
def test_the_cloud_opens_a_conversation(listen: bool) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud, LISTENING)
            await side.send(
                {
                    "type": "conversation.start",
                    "conversation": THEIRS,
                    "listen": listen,
                    "media": MEDIA,
                }
            )
            assert await told(link) == ConversationStart(THEIRS, listen)
            await waiting.until(lambda: rooms, TIMEOUT)
            assert rooms[0].settings["listen"] is listen
            await side.send({"type": "conversation.end", "conversation": THEIRS, "reason": "done"})
            assert await told(link) == ConversationEnd(THEIRS, "done")
            await waiting.until(lambda: rooms[0].left, TIMEOUT)
            assert side.pending() == []  # nothing to say back

    run(main)


@pytest.mark.parametrize(
    ("device", "microphones", "busy", "code"),
    [
        (DEVICE, True, False, "not_allowed"),  # the owner does not allow the privacy class
        (LISTENING, False, False, "not_allowed"),  # the microphones are off
        (LISTENING, True, True, "busy"),
    ],
)
def test_the_robot_refuses_a_conversation_it_may_not_hold(
    device: DeviceInfo, microphones: bool, busy: bool, code: str
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms_of(link)
            side, _ = await talking(link, cloud, device)
            await link.listening(microphones)
            if busy:
                await asked(link, side)
            start = {"conversation": THEIRS, "listen": True, "media": MEDIA}
            sent = await side.send({"type": "conversation.start", **start})
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], code)

    run(main)


@pytest.mark.parametrize("reason", ["no_agent", "media_lost"])
def test_a_conversation_whose_room_is_lost_ends(reason: str) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.lose(reason)
            assert await told(link) == ConversationEnd(MINE, reason)
            end = await side.next("conversation.end")
            assert end["reason"] == reason

    run(main)


def test_a_room_that_is_not_secure_is_not_joined() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            media = {"livekit": {"url": "ws://media.example", "token": "t"}}  # SEC-1
            start = {"conversation": MINE, "listen": True, "media": media}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            assert await told(link) == ConversationStart(MINE, listen=True)
            assert await told(link) == ConversationEnd(MINE, "error")
            assert (await side.next("conversation.end"))["reason"] == "error"
            assert rooms == []

    run(main)


def test_an_end_the_robot_does_not_know_is_refused_and_a_crossing_one_ignored() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms_of(link)
            side, _ = await talking(link, cloud)
            sent = await side.send(
                {"type": "conversation.end", "conversation": THEIRS, "reason": "done"}
            )
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], "unknown_conversation")
            request = await asked(link, side)
            await link.converse(ConversationEnd(MINE, "idle"))
            await side.next("conversation.end")
            start = {"conversation": MINE, "listen": True, "media": MEDIA}  # crossed the end
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # neither got an answer

    run(main)


def test_a_conversation_outlives_the_control_channel() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            start = {"conversation": MINE, "listen": True, "media": MEDIA}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            await told(link)
            await waiting.until(lambda: rooms, TIMEOUT)
            side, hello = await reconnection(cloud, side)
            assert hello["conversation"] == MINE  # the next hello names it
            assert not rooms[0].left
            await side.hello(SESSION, resumed=True, received=1, sent=1, conversations=True)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)  # exchange over
            await link.converse(ConversationEnd(MINE, "idle"))
            assert (await side.next("conversation.end"))["reason"] == "idle"

    run(main)


@pytest.mark.parametrize("protocol", ["3.9", "3.10"])
@pytest.mark.parametrize("loss", ["carrying", "greeting"])
def test_a_conversation_that_ends_while_the_connection_is_down_ends_on_the_robot(
    loss: str, protocol: str
) -> None:
    """In a session of 3.10 or later, the robot sends no conversation.end while it knows
    that its connection is down, lost as it carried the session or before the cloud
    answered its hello: its next hello names no conversation, which ends the cloud's. A
    cloud of 3.9 would hold it, so it gets the end then (Resuming a session, While the
    connection is down)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud, protocol=protocol)
            room = await started(link, side, rooms)
            if loss == "greeting":  # the hello that names the conversation gets no answer
                side, hello = await reconnection(cloud, side)
                assert hello["conversation"] == MINE
            await offline(cloud, side)
            await link.converse(ConversationEnd(MINE, "idle"))
            await waiting.until(lambda: room.left, TIMEOUT)  # at once (PRIV-1)
            cloud.refuse = None
            side = await cloud.connection()
            hello = await side.next("hello")
            assert hello["resume"]["session"] == SESSION and "conversation" not in hello
            await side.hello(
                SESSION, resumed=True, received=1, sent=1, conversations=True, protocol=protocol
            )
            if protocol == "3.9":
                end = await side.next("conversation.end")
                assert (end["seq"], end["conversation"], end["reason"]) == (2, MINE, "idle")
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # and nothing before it

    run(main)


@pytest.mark.parametrize("resumed", [True, False])
def test_a_conversation_that_ends_within_the_hello_exchange_gets_its_end_after_it(
    resumed: bool,
) -> None:
    """The hello named the conversation, so the cloud still holds it: its end goes once
    the exchange is complete, in whichever session the cloud answers with (Resuming a
    session, While the connection is down)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            side, hello = await reconnection(cloud, side)
            assert hello["conversation"] == MINE
            await link.converse(ConversationEnd(MINE, "idle"))
            await waiting.until(lambda: room.left, TIMEOUT)
            if resumed:
                await side.hello(SESSION, resumed=True, received=1, sent=1, conversations=True)
            else:
                await side.hello(OTHER_SESSION, conversations=True)
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, "idle")
            assert end["seq"] == (2 if resumed else 1)

    run(main)


@pytest.mark.parametrize("protocol", ["3.9", "3.10"])
def test_an_end_held_for_a_hello_exchange_that_fails_waits_as_while_down(protocol: str) -> None:
    """The robot knows its connection down again: in a session of 3.10 or later, the
    next hello, which names no conversation, ends it; a cloud of 3.9 gets the end once
    the session resumes (Resuming a session, While the connection is down)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud, protocol=protocol)
            room = await started(link, side, rooms)
            side, hello = await reconnection(cloud, side)
            assert hello["conversation"] == MINE
            await link.converse(ConversationEnd(MINE, "idle"))
            await waiting.until(lambda: room.left, TIMEOUT)
            side, hello = await reconnection(cloud, side)  # no hello from the cloud
            assert "conversation" not in hello
            await side.hello(
                SESSION, resumed=True, received=1, sent=1, conversations=True, protocol=protocol
            )
            if protocol == "3.9":
                end = await side.next("conversation.end")
                assert (end["seq"], end["conversation"], end["reason"]) == (2, MINE, "idle")
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"

    run(main)


def test_a_resuming_hello_names_no_conversation_the_cloud_has_not_started() -> None:
    """A request that the cloud has not answered is no conversation that the robot holds
    yet: the resuming hello names only one it holds (hello, The conversation)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud)
            await asked(link, side)
            side, hello = await reconnection(cloud, side)
            assert hello["resume"]["session"] == SESSION and "conversation" not in hello

    run(main)


def test_a_late_start_for_a_request_given_up_while_down_gets_no_answer() -> None:
    """The robot gave the request up while its connection was down, and said nothing:
    the cloud's late conversation.start gets conversation.end no_answer then, so that
    the cloud does not hold the conversation (Opening one, since 3.10)."""

    async def main() -> None:
        async with robot_and_cloud(start_timeout=0.5) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            request = await asked(link, side)
            await offline(cloud, side)
            assert await told(link) == ConversationEnd(MINE, "no_answer")  # the robot's cue
            cloud.refuse = None
            side = await cloud.connection()
            hello = await side.next("hello")
            assert "conversation" not in hello
            await side.hello(SESSION, resumed=True, received=1, conversations=True)
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # no end yet
            start = {"conversation": MINE, "listen": True, "media": MEDIA}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, "no_answer")
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # once only
            assert rooms == []

    run(main)


def test_the_clouds_end_sent_again_ends_the_conversation() -> None:
    """The cloud ended the conversation while the connection was down, and sends its end
    again on the resumed session, with no lost: the robot ends the conversation there
    (hello, The conversation)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            side, hello = await reconnection(cloud, side)
            assert hello["conversation"] == MINE
            await side.hello(SESSION, resumed=True, received=1, sent=1, conversations=True)
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            assert await told(link) == ConversationEnd(MINE, "done")
            await waiting.until(lambda: room.left, TIMEOUT)
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # no end, nor error, of the robot

    run(main)


def test_the_robot_remembers_the_last_conversations_over_only() -> None:
    """A late conversation.start of one of the last ``ended_kept`` conversations over
    crosses its end; an older one is forgotten, so that what the robot holds is bounded,
    and is taken as a conversation that the cloud opens."""

    async def main() -> None:
        ended = [
            f"01a18086-9160-765a-a90f-{number:012x}" for number in range(SETTINGS["ended_kept"] + 1)
        ]
        async with robot_and_cloud() as (link, cloud):
            rooms_of(link)
            side, _ = await talking(link, cloud)
            requests = []
            for conversation in ended:
                await link.converse(ConversationRequest(conversation, Trigger.WAKE_WORD))
                requests.append(await side.next("conversation.request"))
                await link.converse(ConversationEnd(conversation, "user"))
                await side.next("conversation.end")
            for conversation, request in reversed(list(zip(ended, requests, strict=True))):
                start = {"conversation": conversation, "listen": False, "media": MEDIA}
                await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
                if conversation == ended[0]:
                    assert await told(link) == ConversationStart(conversation, listen=False)
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"

    run(main)


def test_a_session_that_closes_as_the_robot_leaves_a_room_does_not_stop_the_link() -> None:
    """Handling the cloud's end waits until the room has ended, and the session closes
    meanwhile."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.lingers = True
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            assert await told(link) == ConversationEnd(MINE, "done")
            await waiting.until(lambda: room.left, TIMEOUT)
            await side.send({"type": "bye", "reason": "error"})
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")
            room.end()

    run(main)


def test_a_link_that_stops_waits_until_its_room_has_ended() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.lingers = True
            stopping = asyncio.create_task(link.close())
            await waiting.until(lambda: room.left, TIMEOUT)
            await asyncio.wait({stopping}, timeout=0.2)
            assert not stopping.done()
            room.end()
            await within(stopping, TIMEOUT)

    run(main)


# ---- a room that the cloud closed ----


async def nothing_told(link: WebSocketCloud) -> None:
    with pytest.raises(TimeoutError):
        await within(link.conversation(), 0.2)


async def closing(link: WebSocketCloud, room: FakeRoom) -> asyncio.TimerHandle:
    """The cloud closes ``room``, and the robot learns of it; returns what ends the
    conversation once ``end_timeout`` has passed."""
    room.close()
    assert await told(link) == MediaClosed(MINE)
    conversation = link.conversations.current
    assert conversation is not None and conversation.timer is not None
    assert not conversation.timer.cancelled()
    return conversation.timer


def test_the_end_of_a_conversation_whose_room_closed_is_taken_as_any_other() -> None:
    """The robot learns of the closing at once, and says and hears nothing more in the room;
    the conversation's end comes after it, and ends the wait too."""

    async def main() -> None:
        async with robot_and_cloud(end_timeout=60.0) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            timer = await closing(link, room)
            await waiting.until(lambda: room.left, TIMEOUT)  # it holds nothing for the room
            await link.converse(Speech(MINE, b"ab"))
            assert bytes(room.heard) == b""
            room.say(TurnStart(MINE, "t1"))
            room.close()
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            assert await told(link) == ConversationEnd(MINE, "done")
            assert timer.cancelled()
            await nothing_told(link)
            assert side.pending() == []

    run(main)


def test_a_link_that_stops_waits_for_no_end_of_a_conversation_whose_room_closed() -> None:
    async def main() -> None:
        async with robot_and_cloud(end_timeout=60.0) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            timer = await closing(link, room)
            await within(link.close(), TIMEOUT)
            await side.next("bye")  # and nothing before it
            assert timer.cancelled()
            assert link.conversations.current is None

    run(main)


def test_a_room_closed_after_the_end_says_nothing_more() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            assert await told(link) == ConversationEnd(MINE, "done")
            room.close()
            await nothing_told(link)
            assert side.pending() == []

    run(main)


def test_a_closed_room_with_no_end_ends_as_a_loss_after_end_timeout() -> None:
    async def main() -> None:
        async with robot_and_cloud(end_timeout=0.4, start_timeout=60.0) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.close()
            assert await told(link) == MediaClosed(MINE)
            await nothing_told(link)
            assert side.pending() == []
            assert await told(link) == ConversationEnd(MINE, "media_lost")
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, "media_lost")
            assert link.conversations.current is None

    run(main)


def test_a_closed_room_with_no_end_ends_as_a_loss_while_the_connection_is_down() -> None:
    """The robot's next hello, which names no conversation, ends the cloud's (Resuming a
    session, While the connection is down)."""

    async def main() -> None:
        async with robot_and_cloud(end_timeout=0.2) as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            await offline(cloud, side)
            room.close()
            assert await told(link) == MediaClosed(MINE)
            assert await told(link) == ConversationEnd(MINE, "media_lost")
            cloud.refuse = None
            side = await cloud.connection()
            hello = await side.next("hello")
            assert hello["resume"]["session"] == SESSION and "conversation" not in hello
            await side.hello(SESSION, resumed=True, received=1, sent=1, conversations=True)
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # and nothing before it

    run(main)


@pytest.mark.parametrize(
    ("closed", "said_first", "reason"),
    [(True, True, "media_lost"), (True, False, "media_lost"), (False, False, "user")],
)
def test_a_conversation_asked_for_ends_the_one_before(
    closed: bool, said_first: bool, reason: str
) -> None:
    """At once: as the loss that it then is, if the cloud closed its room. The robot, which
    asks, needs no telling."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            if closed:
                room.close()
                assert await told(link) == MediaClosed(MINE)
            if said_first:
                await link.converse(ConversationEnd(MINE, "media_lost"))
            await link.converse(ConversationRequest(ANOTHER, Trigger.WAKE_WORD))
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (MINE, reason)
            request = await side.next("conversation.request")
            assert request["conversation"] == ANOTHER
            start = {"conversation": ANOTHER, "listen": True, "media": MEDIA}
            await side.send({"type": "conversation.start", "reply_to": request["seq"], **start})
            assert await told(link) == ConversationStart(ANOTHER, listen=True)
            await waiting.until(lambda: len(rooms) == 2, TIMEOUT)
            await link.converse(Speech(ANOTHER, b"ab"))
            assert bytes(rooms[1].heard) == b"ab"

    run(main)


def test_a_reset_ends_a_conversation_whose_room_closed() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.close()
            assert await told(link) == MediaClosed(MINE)
            leaving = asyncio.create_task(link.leave())
            end = await side.next()
            assert (end["type"], end["reason"]) == ("conversation.end", "user")
            assert await told(link) == ConversationEnd(MINE, "user")
            await side.next("leave")
            await side.send({"type": "bye", "reason": "left"})
            assert await within(leaving, TIMEOUT) is True

    run(main)


def test_a_hello_names_a_conversation_whose_room_closed() -> None:
    """The robot holds it until its end, which the cloud then answers with."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud)
            room = await started(link, side, rooms)
            room.close()
            assert await told(link) == MediaClosed(MINE)
            side, hello = await reconnection(cloud, side)
            assert hello["conversation"] == MINE
            await side.hello(SESSION, resumed=True, received=1, sent=1, conversations=True)
            await side.send({"type": "conversation.end", "conversation": MINE, "reason": "done"})
            assert await told(link) == ConversationEnd(MINE, "done")

    run(main)
