# SPDX-License-Identifier: MIT
"""Drop In over the link (platform/protocols/cloud/README.md, Drop In; ai-platform
ADR-0027): the setting the robot reports and the owner configures, the guards that
refuse one, the ends the link makes, and the calls it refuses while one lasts. Each
room is a fake that the test plays; tests/test_conversation_room.py runs the real one."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
import waiting
from fake_cloud import TIMEOUT, CloudSide, FakeCloud
from test_websocket_cloud import (
    DEVICE,
    EXAMPLE_AUDIO,
    EXAMPLE_DEVICE,
    LAMP,
    Example,
    reconnection,
    request,
    robot_and_cloud,
    status_where,
)
from test_websocket_conversations import (
    AUDIO,
    LISTENING,
    MEDIA,
    MINE,
    THEIRS,
    FakeRoom,
    asked,
    rooms_of,
    run,
    talking,
    told,
)
from waiting import within

from ai_robot.adapters.websocket import cloud as link_module
from ai_robot.adapters.websocket.cloud import DROP_IN_CALL, WebSocketCloud
from ai_robot.adapters.websocket.connection import DROP_IN_SINCE
from ai_robot.adapters.websocket.conversations import NO_DROP_IN, NO_DROP_IN_NOW
from ai_robot.modules.settings import OPEN as SETTINGS_OPEN
from ai_robot.ports import (
    Capability,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DeviceInfo,
    DropIn,
    DropInAnnounced,
    DropInRequest,
    MediaClosed,
    SafetyClass,
    ToolCall,
    Trigger,
    UpdateNotice,
)
from ai_robot.ports.updates import Refusal

PERSON = "person-01a1a592-7000-7a3e-9b51-4c7d2e8f6a13"
DROPPING_IN = {"identity": PERSON, "name": "Linh"}
ON = DropIn(on=True, default=False)
OFF = DropIn(on=False, default=False)
TAKES = dataclasses.replace(LISTENING, drop_in=ON)  # it takes a Drop In now
SWITCH = {"type": "object", "properties": {"on": {"type": "boolean"}}}
FAN = Capability("fan.set", "Turn the fan on or off", SWITCH, SafetyClass.PHYSICAL)
CAMERA = Capability("camera.look", "Look through the camera", SWITCH, SafetyClass.PRIVACY)


async def hello_of(link: WebSocketCloud, cloud: FakeCloud, device: DeviceInfo) -> dict[str, Any]:
    await link.describe(device)
    await link.offer([LAMP], [], conversation=AUDIO)
    side = await cloud.connection()
    return await side.next("hello")


async def dropping_in(
    link: WebSocketCloud, cloud: FakeCloud, device: DeviceInfo = TAKES
) -> tuple[CloudSide, list[FakeRoom]]:
    """A session of 3.15 in which the cloud opens a Drop In, which the robot takes."""
    rooms = rooms_of(link)
    side, _ = await talking(link, cloud, device, protocol="3.15")
    await side.send({"type": "conversation.start", **opening()})
    assert await told(link) == ConversationStart(THEIRS, listen=True, drop_in="Linh")
    await waiting.until(lambda: rooms, TIMEOUT)
    return side, rooms


def opening(conversation: str = THEIRS) -> dict[str, Any]:
    return {"conversation": conversation, "listen": True, "media": MEDIA, "drop_in": DROPPING_IN}


# ---- the setting ----


@pytest.mark.parametrize(
    ("setting", "said"),
    [
        (DropIn(), {"on": False, "default": True}),
        (ON, {"on": True}),
        (OFF, {"on": False}),
        (None, None),  # it takes no Drop In: it says nothing of one
    ],
)
def test_the_hello_reports_the_setting(setting: DropIn | None, said: dict[str, Any] | None) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            hello = await hello_of(link, cloud, dataclasses.replace(LISTENING, drop_in=setting))
            assert hello.get("drop_in") == said

    run(main)


def test_a_setting_on_and_by_default_is_refused() -> None:
    with pytest.raises(ValueError, match="default"):
        DropIn(on=True, default=True)


@pytest.mark.parametrize(("protocol", "reported"), [("3.15", True), ("3.14", False)])
def test_a_changed_setting_reaches_a_cloud_of_3_15_only(protocol: str, reported: bool) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(
                link, cloud, dataclasses.replace(TAKES, drop_in=DropIn()), protocol=protocol
            )
            await link.describe(dataclasses.replace(TAKES, time_zone="Europe/Paris"))
            changed = await side.next("device.changed")
            assert ("drop_in" in changed) is reported
            assert changed.get("drop_in", {"on": True}) == {"on": True}
            assert changed["time_zone"] == "Europe/Paris"

    run(main)


def test_the_owner_turns_drop_in_on_and_the_robot_answers_each_time() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(
                link, cloud, dataclasses.replace(TAKES, drop_in=DropIn()), protocol="3.15"
            )
            for _ in range(2):  # the same answer, though nothing changes the second time
                sent = await side.send({"type": "drop_in.configure", "on": True})
                got = await request(link)
                assert got == DropInRequest(got.id, on=True)
                await link.answer(got, ON)
                changed = await side.next("device.changed")
                assert (changed["reply_to"], changed["drop_in"]) == (sent["seq"], {"on": True})
                await link.describe(dataclasses.replace(TAKES, drop_in=ON))

    run(main)


@pytest.mark.parametrize(
    ("refusal", "code"), [(Refusal.NOT_SUPPORTED, "not_supported"), (Refusal.INTERNAL, "internal")]
)
def test_a_setting_the_robot_cannot_take_is_refused(refusal: Refusal, code: str) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, TAKES, protocol="3.15")
            sent = await side.send({"type": "drop_in.configure", "on": False})
            await link.answer(await request(link), refusal)
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], code)

    run(main)


def test_a_robot_that_takes_no_drop_in_answers_not_supported() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, LISTENING, protocol="3.15")
            sent = await side.send({"type": "drop_in.configure", "on": True})
            error = await side.next("error")
            assert (error["reply_to"], error["code"], error["message"]) == (
                sent["seq"],
                "not_supported",
                "the robot takes no Drop In",
            )

    run(main)


# ---- the choices the cloud gives back ----


async def given_back(link: WebSocketCloud, cloud: FakeCloud, protocol: str) -> CloudSide:
    await link.describe(dataclasses.replace(TAKES, drop_in=DropIn()))
    await link.offer([LAMP], [], conversation=AUDIO)
    side = await cloud.connection()
    await side.next("hello")
    await side.hello(conversations=True, protocol=protocol, choices={"drop_in": {"on": True}})
    return side


@pytest.mark.parametrize(("answer", "said"), [(ON, {"on": True}), (OFF, {"on": False})])
def test_the_robot_takes_back_its_setting_unless_turned_off_since(
    answer: DropIn, said: dict[str, Any]
) -> None:
    """The module answers with the setting it takes: the one given back, or the one its
    owner chose on the device since its hello (off)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await given_back(link, cloud, "3.15")
            got = await request(link)
            assert got == DropInRequest(got.id, on=True, take_back=True)
            await link.answer(got, answer)
            changed = await side.next("device.changed")
            assert ("reply_to" not in changed, changed["drop_in"]) == (True, said)

    run(main)


def test_a_cloud_before_3_15_gives_no_setting_back() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await given_back(link, cloud, "3.14")
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            with pytest.raises(TimeoutError):
                await within(link.request(), 0.2)

    run(main)


def test_a_setting_not_taken_back_in_time_stays_the_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await given_back(link, cloud, "3.15")
            got = await request(link)
            assert isinstance(got, DropInRequest)
            await status_where(link, online=True)
            await link.answer(got, ON)  # too late: the change that follows says it
            assert side.pending() == []  # nothing changed: the default stays

    caplog.set_level(logging.WARNING)
    run(main)
    assert "the robot took back none of its owner's choices within 1 s" in caplog.text


# ---- the guards ----


@pytest.mark.parametrize(
    ("device", "microphones"),
    [
        (dataclasses.replace(DEVICE, drop_in=ON), True),  # the privacy class is off
        (dataclasses.replace(TAKES, drop_in=OFF), True),  # the setting is off
        (dataclasses.replace(TAKES, drop_in=DropIn()), True),  # off by default
        (TAKES, False),  # muted
    ],
)
def test_a_drop_in_the_robot_does_not_take_now_is_refused_alike(
    device: DeviceInfo, microphones: bool
) -> None:
    """The same code and message for every guard: the refusal never says which one."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            side, _ = await talking(link, cloud, device, protocol="3.15")
            await link.listening(microphones)
            sent = await side.send({"type": "conversation.start", **opening()})
            error = await side.next("error")
            assert (error["reply_to"], error["code"], error["message"]) == (
                sent["seq"],
                "not_allowed",
                NO_DROP_IN_NOW,
            )
            assert rooms == []
            assert link.conversations.current is None

    run(main)


def test_a_drop_in_into_another_conversation_is_busy() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms_of(link)
            side, _ = await talking(link, cloud, TAKES, protocol="3.15")
            await asked(link, side)
            sent = await side.send({"type": "conversation.start", **opening()})
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], "busy")

    run(main)


def test_a_robot_that_takes_no_drop_in_refuses_one_as_not_supported() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, LISTENING, protocol="3.15")
            sent = await side.send({"type": "conversation.start", **opening()})
            error = await side.next("error")
            assert (error["reply_to"], error["code"], error["message"]) == (
                sent["seq"],
                "not_supported",
                NO_DROP_IN,
            )

    run(main)


def test_a_session_before_3_15_opens_no_drop_in() -> None:
    """A start's drop_in came with 3.15: a session of 3.14 does not know it, and opens
    the conversation as any other, with no person in its room (Messages, Unknown
    content), as it gives no setting back."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            major, minor = DROP_IN_SINCE
            side, _ = await talking(link, cloud, TAKES, protocol=f"{major}.{minor - 1}")
            await side.send({"type": "conversation.start", **opening()})
            assert await told(link) == ConversationStart(THEIRS, listen=True)
            await waiting.until(lambda: rooms, TIMEOUT)
            assert rooms[0].settings["person"] is None
            assert not link.conversations.dropping_in

    run(main)


# ---- a Drop In ----


def test_the_room_waits_for_the_chime_and_admits_the_person_only() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, rooms = await dropping_in(link, cloud)
            room = rooms[0]
            assert (room.settings["person"], room.settings["listen"]) == (PERSON, True)
            assert link.conversations.dropping_in
            assert room.announcements == 0
            await link.converse(DropInAnnounced(THEIRS))
            assert room.announcements == 1
            assert side.pending() == []  # the room carries it all
            await side.send({"type": "conversation.end", "conversation": THEIRS, "reason": "user"})
            assert await told(link) == ConversationEnd(THEIRS, "user")
            assert not link.conversations.dropping_in

    run(main)


def test_the_robot_opens_no_conversation_during_a_drop_in() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await dropping_in(link, cloud)
            await link.converse(ConversationRequest(MINE, Trigger.WAKE_WORD, {}))
            assert await told(link) == ConversationEnd(MINE, "unavailable")
            assert side.pending() == []

    run(main)


def test_the_robot_opens_a_conversation_once_the_room_of_a_drop_in_closed() -> None:
    """The Drop In is over but for its end: whoever speaks to the robot need not wait."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, rooms = await dropping_in(link, cloud)
            rooms[0].close()
            assert await told(link) == MediaClosed(THEIRS)
            await link.converse(ConversationRequest(MINE, Trigger.WAKE_WORD, {}))
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (THEIRS, "media_lost")
            assert (await side.next("conversation.request"))["conversation"] == MINE

    run(main)


@pytest.mark.parametrize(
    "device",
    [
        dataclasses.replace(TAKES, drop_in=OFF),  # the owner turned it off
        dataclasses.replace(TAKES, allowed_classes={SafetyClass.INFORMATIONAL}, drop_in=ON),
    ],
)
@pytest.mark.parametrize("closed", [False, True])  # the cloud closed its room
def test_a_drop_in_ends_when_the_robot_no_longer_takes_one(
    device: DeviceInfo, closed: bool
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, rooms = await dropping_in(link, cloud)
            if closed:
                rooms[0].close()
                assert await told(link) == MediaClosed(THEIRS)
            await link.describe(device)
            assert await told(link) == ConversationEnd(THEIRS, "not_allowed")
            await side.next("device.changed")  # what changed, then the end
            end = await side.next("conversation.end")
            assert (end["conversation"], end["reason"]) == (THEIRS, "not_allowed")
            await waiting.until(lambda: rooms[0].left, TIMEOUT)

    run(main)


def test_a_drop_in_goes_on_through_other_changes() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await dropping_in(link, cloud)
            await link.describe(dataclasses.replace(TAKES, time_zone="Europe/Paris"))
            assert "time_zone" in await side.next("device.changed")
            assert link.conversations.dropping_in

    run(main)


@pytest.mark.parametrize(
    ("capability", "refused"),
    [(FAN, True), (CAMERA, True), (SETTINGS_OPEN, True), (LAMP, False)],
)
@pytest.mark.parametrize("closed", [False, True])
def test_physical_privacy_and_covering_calls_are_refused_during_a_drop_in(
    capability: Capability, refused: bool, closed: bool
) -> None:
    """And after the cloud closed its room, until its end comes: the cloud sent them before."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            await link.describe(TAKES)
            await link.offer([LAMP, FAN, CAMERA, SETTINGS_OPEN], [], conversation=AUDIO)
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(conversations=True, protocol="3.15")
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            await side.send({"type": "conversation.start", **opening()})
            await told(link)
            await waiting.until(lambda: rooms, TIMEOUT)
            if closed:
                rooms[0].close()
                assert await told(link) == MediaClosed(THEIRS)
            asked = await side.mcp(
                "tools/call", {"name": capability.name, "arguments": {"on": True}}
            )
            if refused:
                answer = await side.next("mcp")
                result = answer["payload"]["result"]
                assert (answer["reply_to"], result["isError"]) == (asked["seq"], True)
                assert result["content"][0]["text"] == DROP_IN_CALL
            else:
                call = await request(link)
                assert isinstance(call, ToolCall) and call.name == capability.name

    run(main)


# ---- the example (platform/protocols/cloud/examples/drop-in.json) ----


def test_the_drop_in_example_runs_as_it_says() -> None:
    """Its robot holds its setting only as its default, off; its owner turns it on, drops
    in, and hangs up; muted, the robot refuses the next one. Its audio steps are the
    room's, which the fake plays."""

    async def main() -> None:
        example = Example("drop-in.json")
        async with robot_and_cloud() as (link, cloud):
            rooms = rooms_of(link)
            classes = {SafetyClass.INFORMATIONAL, SafetyClass.PRIVACY, SafetyClass.SYSTEM}
            device = dataclasses.replace(EXAMPLE_DEVICE, allowed_classes=classes, drop_in=DropIn())
            await link.describe(device)
            await link.offer([], [], conversation=EXAMPLE_AUDIO)
            side = await cloud.connection()
            await example.robot(side, 0)
            await example.cloud(side, 1)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            await example.cloud(side, 2)
            got = await request(link)
            assert got == DropInRequest(got.id, on=True)
            await link.answer(got, ON)
            await example.robot(side, 3)
            await link.describe(dataclasses.replace(device, drop_in=ON))
            await example.cloud(side, 4)
            start = example.message(4, "cloud")
            assert await told(link) == ConversationStart(
                start["conversation"], True, drop_in="Linh"
            )
            await waiting.until(lambda: rooms, TIMEOUT)
            assert rooms[0].settings["person"] == start["drop_in"]["identity"]
            await link.converse(DropInAnnounced(start["conversation"]))  # step 5: the chime
            assert rooms[0].announcements == 1
            await example.cloud(side, 7)
            assert await told(link) == ConversationEnd(start["conversation"], "user")
            await link.listening(False)
            await example.cloud(side, 8)
            await example.robot(side, 9)
            assert side.pending() == []

    run(main)


def test_the_resume_older_drop_in_example_runs_as_it_says(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its robot began its session with a cloud of 3.14, with its Drop In on; the session's
    first 9 messages of the robot and 5 of the cloud, before the example begins, are its
    time zone changing and the cloud's notices. The robot pings at once, here: its first
    ping still follows all that the resume asked of it. Its next session is of 3.15. Then,
    with its data lost, the robot holds its setting only as its default, off, and the cloud
    gives it nothing back."""
    monkeypatch.setattr(link_module.random, "uniform", lambda low, high: low)

    async def main() -> None:
        example = Example("resume-older-drop-in.json")
        resuming = example.message(0, "device")["resume"]
        classes = {SafetyClass.INFORMATIONAL, SafetyClass.PRIVACY, SafetyClass.SYSTEM}
        device = dataclasses.replace(EXAMPLE_DEVICE, allowed_classes=classes, drop_in=ON)
        async with robot_and_cloud() as (link, cloud):
            await link.describe(dataclasses.replace(device, time_zone="UTC"))
            await link.offer([], [], conversation=EXAMPLE_AUDIO)
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(resuming["session"], protocol="3.14", conversations=True)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            for _ in range(resuming["received"]):
                await side.send({"type": "update.notice", "channel": "stable", "version": "0.9.0"})
                assert isinstance(await request(link), UpdateNotice)
            for zone in ["Asia/Ho_Chi_Minh", "UTC"] * 4 + ["Asia/Ho_Chi_Minh"]:
                await link.describe(dataclasses.replace(device, time_zone=zone))
                await side.next("device.changed")
            side, hello = await reconnection(cloud, side)
            side.answer_pings = False  # the example's pong answers
            await example.robot(side, 0, hello)
            await example.cloud(side, 1)
            await waiting.until(lambda: side.pings, TIMEOUT)
            assert side.pings == [example.message(2, "device")]
            await example.cloud(side, 3)
            await example.cloud(side, 4)  # bye newer_version: a new session
            side = await cloud.connection()
            await example.robot(side, 5)
            await example.cloud(side, 6)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            assert side.pending() == []
        async with robot_and_cloud() as (link, cloud):
            await link.describe(dataclasses.replace(device, drop_in=DropIn()))
            await link.offer([], [], conversation=EXAMPLE_AUDIO)
            side = await cloud.connection()
            await example.robot(side, 7)
            await example.cloud(side, 8)
            await waiting.until(lambda: link.connection is not None, TIMEOUT)
            with pytest.raises(TimeoutError):  # nothing to take back
                await within(link.request(), 0.2)
            assert side.pending() == []

    run(main)
