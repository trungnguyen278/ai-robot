# SPDX-License-Identifier: MIT
"""The cloud link's examples of what a conversation does to the robot, replayed whole
(platform/protocols/cloud/examples/turns.json and room-closed.json): the robot's link, its
room and its voice module, with a test playing the cloud, the agent and what the room
carries, and what the robot hears."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import waiting
from fake_cloud import TIMEOUT, CloudSide
from livekit import rtc
from test_voice import REAL_LIMITS, SILENCE, VOICE, WAKE, Robot, chunks, running
from test_websocket_cloud import EXAMPLE_AUDIO, EXAMPLE_DEVICE, Example, request, robot_and_cloud
from waiting import within

from ai_robot.adapters.websocket.cloud import WebSocketCloud
from ai_robot.adapters.websocket.room import ConversationRoom
from ai_robot.messages import ConversationFromCloud, InteractionState
from ai_robot.modules import voice
from ai_robot.ports import Capability, ConversationRequest, SafetyClass, ToolCall

DEVICE = dataclasses.replace(
    EXAMPLE_DEVICE, allowed_classes={SafetyClass.INFORMATIONAL, SafetyClass.PRIVACY}
)
EXPRESSION = Capability(
    "screen.show_expression",
    "Show an expression",
    {"type": "object", "properties": {"expression": {"type": "string"}}},
    SafetyClass.INFORMATIONAL,
)


class PlayedRoom(ConversationRoom):
    """The robot's own room, which no server carries: the test says what agents say in it,
    and closes it."""

    def __init__(self, **settings: Any) -> None:
        super().__init__(**settings)
        self.streamed = bytearray()

    async def run(self) -> str | None:
        return await self._ended

    async def hear(self, pcm: bytes) -> None:
        self.streamed.extend(pcm)

    def say(self, example: Example, *indexes: int) -> None:
        """The agent says these messages of the ``example``."""
        for index in indexes:
            part = self._part(json.dumps(example.message(index, "agent")))
            assert part is not None
            self.heard(part)

    def close(self) -> None:
        self._on_disconnected(rtc.DisconnectReason.ROOM_DELETED)


class Talk:
    """An example's robot in its conversation, which its first four messages open."""

    def __init__(
        self, robot: Robot, link: WebSocketCloud, side: CloudSide, room: PlayedRoom
    ) -> None:
        self.robot = robot
        self.link = link
        self.side = side
        self.room = room

    async def shows(self, *states: InteractionState) -> None:
        """The face shows ``states`` next, one after the other."""
        for state in states:
            assert (await within(self.robot.states.get(), TIMEOUT)).state is state


@contextlib.asynccontextmanager
async def talk(example: Example, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Talk]:
    rooms: list[PlayedRoom] = []

    def make(**settings: Any) -> PlayedRoom:
        rooms.append(PlayedRoom(**settings))
        return rooms[-1]

    asked = example.message(2, "device")
    monkeypatch.setattr(voice, "uuid7", lambda: asked["conversation"])
    async with robot_and_cloud() as (link, cloud), running(Robot(**REAL_LIMITS)) as robot:

        async def from_cloud() -> None:
            while True:
                robot.bus.publish(ConversationFromCloud(await link.conversation()))

        async def to_cloud() -> None:
            while True:
                part = (await robot.to_cloud.get()).part
                if isinstance(part, ConversationRequest):  # the cloud module's part of it
                    part = dataclasses.replace(part, context=asked["context"])
                await link.converse(part)

        link.room_factory = make
        await link.describe(DEVICE)
        await link.offer([EXPRESSION], [], conversation=EXAMPLE_AUDIO)
        side = await cloud.connection()
        await example.robot(side, 0)
        await example.cloud(side, 1)
        await waiting.until(lambda: link.connection is not None, TIMEOUT)
        await robot.online()
        carrying = [asyncio.create_task(from_cloud()), asyncio.create_task(to_cloud())]
        try:
            await robot.microphones.heard(WAKE)
            await example.robot(side, 2)
            await example.cloud(side, 3)
            await waiting.until(lambda: rooms, TIMEOUT)
            going = Talk(robot, link, side, rooms[0])
            await going.shows(
                InteractionState.IDLE, InteractionState.TRIGGERED, InteractionState.ATTENTIVE
            )
            yield going
            assert robot.expressions.pending == 0  # the person was told of no trouble
            assert side.pending() == []  # nothing but what the example has
        finally:
            for task in carrying:
                task.cancel()
            await asyncio.gather(*carrying, return_exceptions=True)


def test_the_turns_example_runs_as_it_says(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its notes too: a cough and an unfinished question count as silence, and neither ends
    the conversation, nor does a slow answer, one with no voice at last."""

    async def main() -> None:
        example = Example("turns.json")
        async with talk(example, monkeypatch) as going:
            microphones, room = going.robot.microphones, going.room
            room.say(example, 6)
            await going.shows(InteractionState.LISTENING)
            await microphones.heard(*chunks(1.0, SILENCE))
            room.say(example, 7)
            await going.shows(InteractionState.ATTENTIVE)
            await microphones.heard(*chunks(6.0, SILENCE))  # past nothing_heard
            room.say(example, 9, 10)
            await going.shows(InteractionState.LISTENING, InteractionState.PROCESSING)
            await example.cloud(going.side, 11)
            call = await request(going.link)
            assert isinstance(call, ToolCall)
            assert (call.name, call.arguments) == (EXPRESSION.name, {"expression": "happy"})
            await microphones.heard(*chunks(12.0, SILENCE))  # a slow call
            await going.link.reply(call, data={"showing": "happy"})
            answered, expected = await going.side.next("mcp"), example.message(12, "device")
            answered["payload"]["result"].pop("_meta")  # the server it is, which each one names
            assert answered == expected
            room.say(example, 13, 14)
            await going.shows(InteractionState.SPEAKING, InteractionState.ATTENTIVE)
            room.say(example, 16)
            await going.shows(InteractionState.LISTENING)
            await microphones.heard(*chunks(9.0, SILENCE))
            room.say(example, 17)
            await going.shows(InteractionState.ATTENTIVE)
            await microphones.heard(*chunks(0.9, SILENCE))  # not yet idle since the answer
            room.say(example, 19, 20)
            await going.shows(InteractionState.LISTENING, InteractionState.PROCESSING)
            await example.cloud(going.side, 21)
            await going.shows(InteractionState.IDLE)
            await waiting.until(lambda: going.link.conversations.current is None, TIMEOUT)

    asyncio.run(main())


def test_the_room_closed_example_runs_as_it_says(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        example = Example("room-closed.json")
        async with talk(example, monkeypatch) as going:
            microphones, room = going.robot.microphones, going.room
            await microphones.heard(*chunks(0.1, VOICE))
            await waiting.until(lambda: len(room.streamed) == 5 * len(VOICE), TIMEOUT)
            room.say(example, 6, 7)
            await going.shows(InteractionState.LISTENING, InteractionState.ATTENTIVE)
            room.close()
            await going.shows(InteractionState.IDLE)
            await microphones.heard(*chunks(0.1, VOICE))
            assert going.robot.expressions.pending == 0
            assert going.robot.module.conversation is not None  # until its end comes
            await example.cloud(going.side, 9)
            await waiting.until(lambda: going.robot.module.conversation is None, TIMEOUT)
            assert len(room.streamed) == 5 * len(VOICE)  # nothing more once it closed

    asyncio.run(main())
