# SPDX-License-Identifier: MIT
"""The voice module: conversations, their turns, answers and limits, and barge-in
(docs/decisions/0013 and 0018), with microphones, a speaker and engines the tests
control."""

from __future__ import annotations

import array
import asyncio
import contextlib
import logging
import uuid
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from buses import QUEUE
from waiting import within

from ai_robot import native
from ai_robot.adapters.microwakeword.wake_word import MicroWakeWords
from ai_robot.adapters.silero.voice_activity import SileroVoiceActivity
from ai_robot.adapters.sim.display_power import SimDisplayPower
from ai_robot.adapters.sim.screen import SimScreen
from ai_robot.adapters.sim.settings import SimSettingsStore
from ai_robot.core.bus import Bus
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.messages import (
    CapabilityCall,
    CapabilityResult,
    CloudStatus,
    ConversationFromCloud,
    ConversationOffered,
    ConversationToCloud,
    DropInChanged,
    ExpressionRequest,
    InteractionChanged,
    InteractionState,
    MicrophonesChanged,
    SceneRequest,
    ScreenPriority,
    ScreenTouched,
    SettingChanged,
    SettingOffered,
    SoundLevel,
    WakeReason,
    WakeUp,
)
from ai_robot.modules.screen import ScreenModule
from ai_robot.modules.settings import SettingsModule
from ai_robot.modules.voice import VoiceModule, chime
from ai_robot.ports import (
    AudioFormat,
    AudioIn,
    AudioOut,
    CloudPart,
    ConversationAudio,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DropInAnnounced,
    Interrupted,
    ResponseEnd,
    ResponseStart,
    ResponseStop,
    RobotPart,
    ScreenState,
    Speech,
    SpeechEnd,
    Trigger,
    TurnCancel,
    TurnStart,
    Voice,
    VoiceActivity,
    WakeWord,
)

FORMAT = AudioFormat(16000, 1)
CHUNK = 640  # 20 ms
SILENCE = bytes(CHUNK)
VOICE = b"V" + bytes(CHUNK - 1)  # what the fake detector takes for voice
WAKE = b"W" + bytes(CHUNK - 1)  # what the fake spotter takes for the wake word
SETTINGS = {
    "voice_threshold": 0.5,
    "nothing_heard": 2.0,
    "barge_in": 0.2,
    "longest": 30.0,
    "offline_expression": "confused",
    "offline_seconds": 2.0,
    "volume": 100,
    "microphones": True,
    "idle": 5,
    "idle_least": 5,
    "idle_most": 30,
    "drop_in_notes": [659.26, 987.77],
    "drop_in_note": 0.01,  # 160 samples a note
    "drop_in_attack": 0.001,
    "drop_in_level": 0.5,
    "drop_in_least_volume": 50,
    "echo_db": -50.0,
    "echo_tail": 0.1,  # 5 chunks
    "volume_step": 5,
    "idle_step": 5,
    "from_cloud_backlog": 1000,
    "ended_kept": 16,
}
DROP_IN = "01a18086-9160-765a-a90f-9dd0604d45f3"  # a Drop In the cloud opens
CHIME = chime(FORMAT, [659.26, 987.77], 0.01, 0.001, 0.5)
LOUD = array.array("h", [1000] * 320).tobytes()  # 20 ms at -30 dB of full scale: it echoes
QUIET = b"\x07\x00" * 320  # 20 ms at -73 dB: it does not
TIMEOUT = 2.0
ENGINES_TIMEOUT = 30.0  # for the real engines on a whole recording, however slow the computer
REMINDER = "01a18086-9160-765a-a90f-9dd0604d45f2"  # a conversation the cloud opens


def chunks(seconds: float, chunk: bytes) -> list[bytes]:
    return [chunk] * round(seconds / 0.02)


class Microphones(AudioIn):
    """Hear what the test gives them; ``heard`` waits until the module has handled it
    all and asks for more."""

    def __init__(self, echo_cancelled: bool) -> None:
        self.chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self.waiting = asyncio.Event()
        self.cancelling = echo_cancelled
        self.speaker: AudioOut | None = None  # the one whose echo they cancel

    @property
    def format(self) -> AudioFormat:
        return FORMAT

    def cancels_echo_of(self, speaker: AudioOut) -> bool:
        return self.cancelling and speaker is self.speaker

    async def read(self) -> bytes:
        if self.chunks.empty():
            self.waiting.set()
        chunk = await self.chunks.get()
        self.waiting.clear()
        return chunk

    async def heard(self, *chunks: bytes, timeout: float = TIMEOUT) -> None:
        self.waiting.clear()
        for chunk in chunks:
            self.chunks.put_nowait(chunk)
        await within(self.waiting.wait(), timeout)


class Speaker(AudioOut):
    def __init__(self) -> None:
        self.played = bytearray()
        self.drops = 0
        self.playing = asyncio.Event()  # cleared to hold drain() back
        self.playing.set()
        self.taking = asyncio.Event()  # cleared to hold write() back, as when it holds enough
        self.taking.set()

    @property
    def format(self) -> AudioFormat:
        return FORMAT

    async def write(self, pcm: bytes) -> None:
        await self.taking.wait()
        self.played.extend(pcm)

    async def drain(self) -> None:
        await self.playing.wait()

    async def drop(self) -> None:
        self.drops += 1


class Spotter(WakeWord):
    def __init__(self, format: AudioFormat = FORMAT) -> None:
        self._format = format
        self.resets = 0

    @property
    def format(self) -> AudioFormat:
        return self._format

    async def spot(self, pcm: bytes) -> str | None:
        return "hey robot" if pcm[:1] == b"W" else None

    def reset(self) -> None:
        self.resets += 1


class Detector(VoiceActivity):
    @property
    def format(self) -> AudioFormat:
        return FORMAT

    async def voice(self, pcm: bytes) -> float:
        return 1.0 if pcm[:1] == b"V" else 0.0

    def reset(self) -> None:
        pass


class Robot:
    """The voice module, its devices, and what it says on the bus."""

    def __init__(
        self, echo_cancelled: bool = True, speaker: Speaker | None = None, **changes: Any
    ) -> None:
        self.bus = Bus(QUEUE)
        self.microphones = Microphones(echo_cancelled)
        self.speaker = speaker or Speaker()
        self.microphones.speaker = self.speaker
        self.spotter = Spotter()
        ports = {
            "audio_in": self.microphones,
            "audio_out": self.speaker,
            "wake_word": self.spotter,
            "voice_activity": Detector(),
        }
        ctx = ModuleContext(
            name="voice",
            bus=self.bus,
            ports=ports,
            robot=RobotInfo(display_name="Robot", kind="robot", model="concept-v0"),
            log=logging.getLogger("test.voice"),
        )
        self.to_cloud = self.bus.subscribe(ConversationToCloud, maxsize=10_000)
        self.states = self.bus.subscribe(InteractionChanged)
        self.offers = self.bus.subscribe(ConversationOffered)
        self.expressions = self.bus.subscribe(ExpressionRequest)
        self.wakes = self.bus.subscribe(WakeUp)
        self.scenes = self.bus.subscribe(SceneRequest)
        self.drop_ins = self.bus.subscribe(DropInChanged)
        self.module = VoiceModule(ctx, **{**SETTINGS, **changes})

    async def sent(self) -> list[RobotPart]:
        """What the robot sent to the cloud since the last call."""
        parts = []
        while self.to_cloud.pending:
            parts.append((await self.to_cloud.get()).part)
        return parts

    async def spoken(self) -> list[RobotPart]:
        """What the robot sent since the last call, but what it heard."""
        return [part for part in await self.sent() if not isinstance(part, Speech)]

    async def state_changes(self) -> list[InteractionState]:
        """Where the conversation went since the last call."""
        states = []
        while self.states.pending:
            states.append((await self.states.get()).state)
        return states

    async def cloud_says(self, *parts: CloudPart) -> None:
        for part in parts:
            self.bus.publish(ConversationFromCloud(part))
        await settle()

    async def online(self, conversations: bool = True) -> None:
        self.bus.publish(CloudStatus(online=True, conversations=conversations))
        await settle()


async def settle() -> None:
    """Let the module handle what was just published."""
    for _ in range(10):
        await asyncio.sleep(0)


@contextlib.asynccontextmanager
async def running(robot: Robot) -> AsyncIterator[Robot]:
    await robot.module.start()
    task = asyncio.create_task(robot.module.run())
    try:
        await settle()
        yield robot
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await robot.module.stop()


async def in_a_conversation(robot: Robot) -> str:
    """Hear the wake word and some voice, have the cloud start the conversation, and
    forget what was sent; returns the conversation."""
    await robot.online()
    await robot.microphones.heard(WAKE, VOICE)
    (request, _) = await robot.sent()
    assert isinstance(request, ConversationRequest)
    await robot.cloud_says(ConversationStart(request.conversation, listen=True))
    await robot.state_changes()
    return request.conversation


async def answering(robot: Robot, conversation: str) -> None:
    """A turn, then the start of its answer."""
    await robot.cloud_says(
        TurnStart(conversation, "t1"),
        SpeechEnd(conversation, "t1"),
        ResponseStart(conversation, "a1", "t1", "vi"),
    )
    await robot.sent()
    await robot.state_changes()


def test_it_offers_conversations_and_starts_idle() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            offer = await robot.offers.get()
            assert (offer.owner, offer.audio) == ("voice", ConversationAudio(FORMAT, FORMAT))
            assert offer.drop_in
            assert await robot.state_changes() == [InteractionState.IDLE]

    asyncio.run(main())


# ---- opening ----


def test_a_wake_word_asks_for_a_conversation_and_streams_from_then_on() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online()
            await robot.state_changes()
            await robot.microphones.heard(SILENCE, WAKE, VOICE, SILENCE)
            request, *speech = await robot.sent()
            assert isinstance(request, ConversationRequest)
            assert request.trigger is Trigger.WAKE_WORD
            assert robot.wakes.pending == 1  # the screen wakes with it
            assert await robot.wakes.get() == WakeUp("voice", WakeReason.WAKE_WORD)
            assert uuid.UUID(request.conversation).version == 7
            conversation = request.conversation
            assert speech == [Speech(conversation, VOICE), Speech(conversation, SILENCE)]
            assert await robot.state_changes() == [InteractionState.TRIGGERED]
            assert robot.spotter.resets == 1  # the same words are not spotted twice
            await robot.cloud_says(ConversationStart(conversation, listen=True))
            assert await robot.state_changes() == [InteractionState.ATTENTIVE]

    asyncio.run(main())


def test_without_the_cloud_the_wake_word_gets_the_robots_cue() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online(conversations=False)
            await robot.microphones.heard(WAKE, VOICE)
            assert await robot.sent() == []
            cue = await within(robot.expressions.get(), TIMEOUT)
            assert (cue.expression, cue.duration) == ("confused", 2.0)

    asyncio.run(main())


@pytest.mark.parametrize("reason", ["limit_reached", "unavailable", "no_answer"])
def test_a_conversation_that_cannot_start_gets_the_robots_cue(reason: str) -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online()
            await robot.microphones.heard(WAKE)
            (request,) = await robot.sent()
            assert isinstance(request, ConversationRequest)
            await robot.state_changes()
            await robot.cloud_says(ConversationEnd(request.conversation, reason))
            assert await robot.state_changes() == [InteractionState.IDLE]
            assert (await within(robot.expressions.get(), TIMEOUT)).expression == ("confused")
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []  # it streams no more

    asyncio.run(main())


def test_the_cloud_opens_a_conversation_to_listen() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online()
            await robot.state_changes()
            await robot.cloud_says(ConversationStart(REMINDER, listen=True))
            assert await robot.state_changes() == [InteractionState.ATTENTIVE]
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(REMINDER, VOICE)]

    asyncio.run(main())


def test_a_wake_word_ends_a_conversation_that_does_not_listen_and_opens_one() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online()
            await robot.cloud_says(
                ConversationStart(REMINDER, listen=False),
                ResponseStart(REMINDER, "a1", None, "vi"),
                Voice(REMINDER, b"\x01\x00" * 4),
            )
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []  # it only talks
            assert bytes(robot.speaker.played) == b"\x01\x00" * 4
            await robot.microphones.heard(WAKE)
            end, request = await robot.sent()
            assert end == ConversationEnd(REMINDER, "user")
            assert isinstance(request, ConversationRequest)
            assert request.conversation != REMINDER

    asyncio.run(main())


def test_a_late_start_of_a_conversation_the_robot_ended_opens_nothing() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await robot.online()
            await robot.microphones.heard(WAKE, *chunks(2.0, SILENCE))
            request, *_, end = await robot.sent()
            assert isinstance(request, ConversationRequest)
            assert end == ConversationEnd(request.conversation, "idle")  # nothing heard
            await robot.cloud_says(ConversationStart(request.conversation, listen=True))
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []
            assert robot.module.conversation is None

    asyncio.run(main())


# ---- turns and answers ----


def test_the_clouds_turns_and_answers_show_on_the_face() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.cloud_says(TurnStart(conversation, "t1"))
            await robot.cloud_says(SpeechEnd(conversation, "t1"))
            await robot.cloud_says(ResponseStart(conversation, "a1", "t1", "vi"))
            await robot.cloud_says(Voice(conversation, b"\x02\x00" * 4))
            robot.speaker.playing.clear()
            await robot.cloud_says(ResponseEnd(conversation, "a1"))
            assert await robot.state_changes() == [
                InteractionState.LISTENING,
                InteractionState.PROCESSING,
                InteractionState.SPEAKING,
            ]
            robot.speaker.playing.set()  # the answer has played
            await settle()
            assert await robot.state_changes() == [InteractionState.ATTENTIVE]
            assert bytes(robot.speaker.played) == b"\x02\x00" * 4

    asyncio.run(main())


def test_it_streams_for_the_whole_conversation_even_while_it_speaks() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.microphones.heard(SILENCE, VOICE)
            assert await robot.sent() == [
                Speech(conversation, SILENCE),
                Speech(conversation, VOICE),
            ]

    asyncio.run(main())


def test_without_echo_cancelling_it_streams_nothing_while_it_speaks() -> None:
    async def main() -> None:
        async with running(Robot(echo_cancelled=False)) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.microphones.heard(*chunks(0.4, VOICE))  # its own voice, perhaps
            assert await robot.sent() == []  # neither streamed nor taken for a barge-in
            assert robot.speaker.drops == 0
            await robot.cloud_says(ResponseEnd(conversation, "a1"))
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(conversation, VOICE)]

    asyncio.run(main())


def test_without_echo_cancelling_it_hears_nothing_until_its_voice_dies_away() -> None:
    async def main() -> None:
        async with running(Robot(echo_cancelled=False)) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.cloud_says(Voice(conversation, LOUD), ResponseEnd(conversation, "a1"))
            await robot.microphones.heard(*chunks(0.1, VOICE))  # echo_tail: its echo, perhaps
            assert await robot.sent() == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(conversation, VOICE)]

    asyncio.run(main())


def test_what_it_plays_too_quietly_to_echo_holds_nothing_back() -> None:
    async def main() -> None:
        # At 5 %, LOUD plays at -56 dB of full scale: below echo_db.
        async with running(Robot(echo_cancelled=False, volume=5)) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.cloud_says(Voice(conversation, LOUD), ResponseEnd(conversation, "a1"))
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(conversation, VOICE)]

    asyncio.run(main())


def test_whether_the_echo_is_cancelled_is_asked_of_the_microphones_each_time() -> None:
    async def main() -> None:
        robot = Robot(echo_cancelled=True)
        robot.microphones.cancelling = False  # as found when they open, after the module
        async with running(robot):
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []

    asyncio.run(main())


def test_barge_in_stops_the_answer_and_tells_the_cloud() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            drops = robot.speaker.drops
            await robot.microphones.heard(*chunks(0.2, VOICE))
            assert robot.speaker.drops == drops + 1
            assert await robot.spoken() == [Interrupted(conversation, "a1")]
            assert await robot.state_changes() == [InteractionState.LISTENING]
            await robot.cloud_says(Voice(conversation, b"\x03\x00" * 4))  # still on its way
            assert robot.speaker.played == bytearray()
            await robot.cloud_says(
                ResponseStart(conversation, "a2", None, "vi"), Voice(conversation, b"\x04\x00")
            )
            assert bytes(robot.speaker.played) == b"\x04\x00"  # the next answer plays

    asyncio.run(main())


def test_a_short_noise_over_an_answer_does_not_interrupt_it() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.microphones.heard(*chunks(0.1, VOICE), SILENCE, *chunks(0.1, VOICE))
            assert await robot.spoken() == []

    asyncio.run(main())


def test_a_stopped_answer_is_dropped_and_its_voice_not_played() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            drops = robot.speaker.drops
            await robot.cloud_says(ResponseStop(conversation, "a1"))
            assert robot.speaker.drops == drops + 1
            assert await robot.state_changes() == [InteractionState.ATTENTIVE]
            await robot.cloud_says(Voice(conversation, b"\x05\x00"))
            assert robot.speaker.played == bytearray()

    asyncio.run(main())


def test_parts_of_another_conversation_are_ignored() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await in_a_conversation(robot)
            await robot.cloud_says(
                ResponseStart(REMINDER, "a9", None, "vi"), Voice(REMINDER, b"\x06\x00")
            )
            assert robot.speaker.played == bytearray()
            assert await robot.state_changes() == []

    asyncio.run(main())


# ---- the limits ----


def test_nothing_heard_after_the_wake_word_ends_the_conversation() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.microphones.heard(*chunks(1.0, SILENCE))  # 1.0 s heard with the voice
            assert await robot.spoken() == []
            robot.module._voiced = False  # as if the voice had been nothing
            await robot.microphones.heard(*chunks(1.0, SILENCE))
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]
            assert await robot.state_changes() == [InteractionState.IDLE]

    asyncio.run(main())


def test_a_silence_of_idle_seconds_ends_the_conversation() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.microphones.heard(*chunks(4.98, SILENCE))
            assert await robot.spoken() == []
            await robot.microphones.heard(SILENCE)
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []  # it streams no more (PRIV-1)

    asyncio.run(main())


def test_speech_the_cloud_drops_counts_as_silence() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.cloud_says(TurnStart(conversation, "t1"))
            await robot.microphones.heard(*chunks(2.0, VOICE))  # someone else, on the phone
            await robot.cloud_says(TurnCancel(conversation, "t1", "not_for_the_device"))
            await robot.microphones.heard(*chunks(2.98, SILENCE))
            assert await robot.spoken() == []
            await robot.microphones.heard(SILENCE)
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]

    asyncio.run(main())


def test_voice_the_cloud_has_not_judged_holds_the_silence() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.microphones.heard(*chunks(4.0, SILENCE), *chunks(3.0, VOICE))
            await robot.microphones.heard(*chunks(0.98, SILENCE))
            assert await robot.spoken() == []
            await robot.microphones.heard(SILENCE)
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]

    asyncio.run(main())


def test_thinking_and_speaking_hold_the_conversation_open() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.cloud_says(TurnStart(conversation, "t1"), SpeechEnd(conversation, "t1"))
            await robot.microphones.heard(*chunks(6.0, SILENCE))  # the cloud thinks
            await robot.cloud_says(ResponseStart(conversation, "a1", "t1", "vi"))
            robot.speaker.playing.clear()
            await robot.cloud_says(ResponseEnd(conversation, "a1"))
            await robot.microphones.heard(*chunks(6.0, SILENCE))  # the robot speaks
            assert await robot.spoken() == []
            robot.speaker.playing.set()
            await settle()
            await robot.microphones.heard(*chunks(4.98, SILENCE))
            assert await robot.spoken() == []
            await robot.microphones.heard(SILENCE)
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]

    asyncio.run(main())


def test_the_longest_conversation_ends() -> None:
    async def main() -> None:
        async with running(Robot(longest=3.0)) as robot:
            conversation = await in_a_conversation(robot)  # 0.02 s heard
            await robot.cloud_says(TurnStart(conversation, "t1"))
            await robot.microphones.heard(*chunks(2.96, VOICE))
            assert await robot.spoken() == []
            await robot.microphones.heard(VOICE)
            assert await robot.spoken() == [ConversationEnd(conversation, "longest")]

    asyncio.run(main())


def test_the_cloud_ends_the_conversation() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.cloud_says(Voice(conversation, b"\x07\x00"))
            robot.speaker.playing.clear()
            await robot.cloud_says(
                ResponseEnd(conversation, "a1"), ConversationEnd(conversation, "done")
            )
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == []  # it streams no more at once (PRIV-1)
            robot.speaker.playing.set()  # what was left of the answer played out
            await settle()
            assert await robot.state_changes() == [InteractionState.IDLE]
            assert bytes(robot.speaker.played) == b"\x07\x00"
            assert robot.expressions.pending == 0  # it ended well: no cue
            await robot.cloud_says(Voice(conversation, b"\x08\x00"))  # crossed the end
            assert bytes(robot.speaker.played) == b"\x07\x00"

    asyncio.run(main())


def test_a_conversation_lost_on_its_way_gets_the_robots_cue() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.cloud_says(ConversationEnd(conversation, "media_lost"))
            assert await robot.state_changes() == [InteractionState.IDLE]
            assert (await within(robot.expressions.get(), TIMEOUT)).expression == ("confused")

    asyncio.run(main())


# ---- the settings ----


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("voice_threshold", 1.5),
        ("nothing_heard", -1.0),
        ("barge_in", float("nan")),
        ("longest", 0.0),
        ("offline_expression", ""),
        ("offline_seconds", 0.0),
        ("volume", 83),  # not a step of 5
        ("volume", 120),
        ("microphones", "yes"),
        ("idle", 7),  # not a step of 5
        ("idle", 35),
        ("idle_least", 0),
        ("idle_most", 4),  # below idle_least
        ("echo_db", 3.0),  # above full scale
        ("echo_db", float("-inf")),
        ("echo_tail", 0.0),
        ("volume_step", 0),
        ("idle_step", 0),
        ("from_cloud_backlog", 0),
        ("ended_kept", 0),
    ],
)
def test_settings_are_checked(setting: str, value: Any) -> None:
    with pytest.raises(ValueError, match=setting):
        Robot(**{setting: value})


def test_engines_that_take_other_audio_are_refused() -> None:
    robot = Robot()
    ports = {
        "audio_in": robot.microphones,
        "audio_out": robot.speaker,
        "wake_word": Spotter(AudioFormat(48000, 1)),
        "voice_activity": Detector(),
    }
    ctx = ModuleContext(
        "voice",
        Bus(QUEUE),
        ports,
        RobotInfo("Robot", "robot", "concept-v0"),
        logging.getLogger("test"),
    )
    with pytest.raises(ValueError, match="Spotter takes"):
        VoiceModule(ctx, **SETTINGS)


async def microphones(robot: Robot) -> list[bool]:
    """What the module said of its microphones since the last call."""
    said = []
    while robot.mics.pending:
        said.append((await robot.mics.get()).on)
    return said


def settings_robot(**changes: Any) -> Robot:
    robot = Robot(**changes)
    robot.mics = robot.bus.subscribe(MicrophonesChanged)
    robot.levels = robot.bus.subscribe(SoundLevel)
    robot.offered = robot.bus.subscribe(SettingOffered)
    return robot


def test_it_offers_its_settings() -> None:
    async def main() -> None:
        async with running(settings_robot(volume=60, idle=15)) as robot:
            offered = {}
            while robot.offered.pending:
                setting = (await robot.offered.get()).setting
                offered[setting.name] = setting
            assert offered["voice.volume"].value == 60
            assert offered["voice.volume"].unit == "%"
            assert offered["voice.microphones"].value is True
            idle = offered["voice.idle"]
            assert (idle.value, idle.unit) == (15, "s")
            assert idle.schema is not None
            assert (idle.schema["minimum"], idle.schema["maximum"]) == (5, 30)
            assert await microphones(robot) == [True]

    asyncio.run(main())


def test_the_volume_and_the_silence_move_by_their_configured_steps() -> None:
    async def main() -> None:
        robot = settings_robot(volume_step=25, volume=50, idle_step=1, idle=7)
        async with running(robot):
            offered = {}
            while robot.offered.pending:
                setting = (await robot.offered.get()).setting
                offered[setting.name] = setting
            schemas = offered["voice.volume"].schema, offered["voice.idle"].schema
            assert schemas[0] is not None and schemas[1] is not None
            assert (schemas[0]["multipleOf"], schemas[1]["multipleOf"]) == (25, 1)

    asyncio.run(main())


def test_the_owner_chooses_the_silence_that_ends_a_conversation() -> None:
    async def main() -> None:
        async with running(settings_robot()) as robot:
            robot.bus.publish(SettingChanged("voice.idle", 10))
            await settle()
            conversation = await in_a_conversation(robot)
            await robot.microphones.heard(*chunks(9.98, SILENCE))
            assert await robot.spoken() == []
            await robot.microphones.heard(SILENCE)
            assert await robot.spoken() == [ConversationEnd(conversation, "idle")]

    asyncio.run(main())


def test_microphones_off_hear_nothing() -> None:
    async def main() -> None:
        async with running(settings_robot()) as robot:
            await robot.online()
            await microphones(robot)
            robot.bus.publish(SettingChanged("voice.microphones", False))
            await settle()
            assert await microphones(robot) == [False]
            while robot.levels.pending:
                await robot.levels.get()
            await robot.microphones.heard(WAKE, VOICE)
            assert await robot.sent() == []  # no conversation
            assert robot.levels.pending == 0  # nothing measured
            assert robot.wakes.pending == 0  # nor woken
            resets = robot.spotter.resets
            robot.bus.publish(SettingChanged("voice.microphones", True))
            await settle()
            assert await microphones(robot) == [True]
            assert robot.spotter.resets == resets + 1  # what came before is forgotten
            await robot.microphones.heard(WAKE)
            (request,) = await robot.sent()
            assert isinstance(request, ConversationRequest)

    asyncio.run(main())


def test_microphones_off_end_the_conversation() -> None:
    async def main() -> None:
        async with running(settings_robot()) as robot:
            conversation = await in_a_conversation(robot)
            robot.bus.publish(SettingChanged("voice.microphones", False))
            await settle()
            assert await robot.sent() == [ConversationEnd(conversation, "muted")]
            assert await robot.state_changes() == [InteractionState.IDLE]

    asyncio.run(main())


def test_the_volume_scales_the_robots_voice() -> None:
    async def main() -> None:
        async with running(settings_robot(volume=50)) as robot:
            conversation = await in_a_conversation(robot)
            await answering(robot, conversation)
            await robot.cloud_says(Voice(conversation, b"\x10\x00" * 4))  # 16
            robot.bus.publish(SettingChanged("voice.volume", 25))
            await settle()
            await robot.cloud_says(Voice(conversation, b"\x10\x00" * 4))
            assert bytes(robot.speaker.played) == b"\x08\x00" * 4 + b"\x04\x00" * 4

    asyncio.run(main())


def test_a_value_its_schema_refuses_is_not_applied() -> None:
    async def main() -> None:
        async with running(settings_robot()) as robot:
            while robot.offered.pending:
                await robot.offered.get()
            robot.bus.publish(SettingChanged("voice.volume", 7))
            await settle()
            assert robot.module.volume == 100
            again = (await robot.offered.get()).setting  # offered again, as it is
            assert (again.name, again.value) == ("voice.volume", 100)

    asyncio.run(main())


def test_kept_settings_apply_before_it_hears_anything() -> None:
    async def main() -> None:
        robot = settings_robot()
        robot.bus.publish(SettingChanged("voice.microphones", False))  # as settings starts
        async with running(robot):
            assert await microphones(robot) == [False]  # off from the start
            await robot.online()
            await robot.microphones.heard(WAKE)
            assert await robot.sent() == []

    asyncio.run(main())


def test_the_real_engines_open_a_conversation_in_a_recording() -> None:
    """A recording, as the microphones would hear it: the wake word opens a
    conversation, and everything that follows streams."""
    data = Path(__file__).parent / "data"

    def recording(name: str) -> bytes:
        with wave.open(str(data / name)) as audio:
            return audio.readframes(audio.getnframes())

    async def main() -> None:
        robot = Robot()
        spotter, detector = MicroWakeWords(models=["okay_nabu"]), SileroVoiceActivity()
        robot.module.wake_word = spotter
        robot.module.voice_activity = detector
        await spotter.open()
        await detector.open()
        try:
            async with running(robot):
                await robot.online()
                speech = recording("speech.wav")
                heard = recording("okay_nabu.wav") + speech + bytes(2 * 32000)
                await robot.microphones.heard(
                    *(heard[at : at + CHUNK] for at in range(0, len(heard), CHUNK)),
                    timeout=ENGINES_TIMEOUT,
                )
                request, *rest = await robot.sent()
        finally:
            await spotter.close()
        assert isinstance(request, ConversationRequest)
        streamed = b"".join(part.pcm for part in rest if isinstance(part, Speech))
        assert [part for part in rest if not isinstance(part, Speech)] == []  # it goes on
        assert heard.endswith(streamed)  # from the wake word's end
        assert len(streamed) >= len(speech) + 2 * 32000

    asyncio.run(main())


# ---- Drop In (ai-platform ADR-0027) ----


async def dropped_in(robot: Robot, *, announced: bool = True) -> None:
    """The cloud opens a Drop In; with ``announced``, its chime plays out."""
    await robot.online()
    await robot.state_changes()
    if not announced:
        robot.speaker.playing.clear()
    await robot.cloud_says(ConversationStart(DROP_IN, listen=True, drop_in="Linh"))


async def scenes(robot: Robot) -> list[SceneRequest]:
    shown = []
    while robot.scenes.pending:
        shown.append(await robot.scenes.get())
    return shown


async def drop_ins(robot: Robot) -> list[bool]:
    """Whether a Drop In lasts, as voice said it since the last call."""
    said = []
    while robot.drop_ins.pending:
        said.append((await robot.drop_ins.get()).live)
    return said


def test_a_drop_in_shows_its_sign_and_chimes_before_anything_goes_out() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await dropped_in(robot, announced=False)
            [sign] = await scenes(robot)
            assert (sign.source, sign.scene, sign.data) == ("voice", "drop_in", {"name": "Linh"})
            assert sign.priority is ScreenPriority.PRIVACY  # above everything: set-up too
            assert await drop_ins(robot) == [True]
            assert await robot.state_changes() == [InteractionState.ATTENTIVE]
            assert bytes(robot.speaker.played) == CHIME  # at 100: as it was made
            await robot.microphones.heard(VOICE)
            await robot.cloud_says(Voice(DROP_IN, b"\x07\x00"))
            assert await robot.sent() == []  # neither heard nor played before the chime ends
            assert bytes(robot.speaker.played) == CHIME
            robot.speaker.playing.set()
            await settle()
            assert await robot.sent() == [DropInAnnounced(DROP_IN)]
            await robot.microphones.heard(VOICE)
            await robot.cloud_says(Voice(DROP_IN, b"\x07\x00"))
            assert await robot.sent() == [Speech(DROP_IN, VOICE)]
            assert bytes(robot.speaker.played) == CHIME + b"\x07\x00"

    asyncio.run(main())


def test_a_drop_in_with_echo_cancelling_streams_while_the_person_speaks() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await dropped_in(robot)
            await robot.cloud_says(Voice(DROP_IN, LOUD))
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [DropInAnnounced(DROP_IN), Speech(DROP_IN, VOICE)]

    asyncio.run(main())


def test_a_drop_in_without_echo_cancelling_takes_turns_with_the_person() -> None:
    async def main() -> None:
        async with running(Robot(echo_cancelled=False)) as robot:
            await dropped_in(robot)
            assert await robot.sent() == [DropInAnnounced(DROP_IN)]
            await robot.microphones.heard(*chunks(0.1, VOICE))  # the chime dies away
            assert await robot.sent() == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(DROP_IN, VOICE)]
            await robot.cloud_says(Voice(DROP_IN, LOUD))  # the person speaks
            await robot.microphones.heard(*chunks(0.1, VOICE))
            assert await robot.sent() == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(DROP_IN, VOICE)]
            await robot.cloud_says(Voice(DROP_IN, QUIET))  # the person is silent
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(DROP_IN, VOICE)]
            assert bytes(robot.speaker.played) == CHIME + LOUD + QUIET

    asyncio.run(main())


def test_the_echo_of_what_it_plays_lasts_from_when_the_speaker_takes_it() -> None:
    async def main() -> None:
        async with running(Robot(echo_cancelled=False)) as robot:
            await dropped_in(robot)
            await robot.microphones.heard(*chunks(0.1, SILENCE))  # the chime dies away
            await robot.sent()
            robot.speaker.taking.clear()  # it holds all it takes, playing what came before
            await robot.cloud_says(Voice(DROP_IN, LOUD))
            await robot.microphones.heard(*chunks(0.1, VOICE))
            assert await robot.sent() == [Speech(DROP_IN, VOICE)] * 5
            robot.speaker.taking.set()
            await settle()
            await robot.microphones.heard(*chunks(0.1, VOICE))
            assert await robot.sent() == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(DROP_IN, VOICE)]

    asyncio.run(main())


def test_the_chime_plays_at_its_least_volume_at_most() -> None:
    async def main() -> None:
        async with running(settings_robot(volume=0)) as robot:
            await dropped_in(robot)
            assert bytes(robot.speaker.played) == native.scale_int16(CHIME, 0.5)

    asyncio.run(main())


def test_a_drop_in_ends_neither_on_silence_nor_on_nothing_heard() -> None:
    async def main() -> None:
        async with running(Robot(idle=5, nothing_heard=2.0, longest=30.0)) as robot:
            await dropped_in(robot)
            await robot.sent()
            await robot.microphones.heard(*chunks(10.0, SILENCE))
            assert [p for p in await robot.sent() if not isinstance(p, Speech)] == []

    asyncio.run(main())


def test_a_drop_in_ends_at_the_longest() -> None:
    async def main() -> None:
        async with running(Robot(longest=1.0)) as robot:
            await dropped_in(robot)
            await robot.sent()
            await robot.microphones.heard(*chunks(1.02, SILENCE))
            assert await robot.spoken() == [ConversationEnd(DROP_IN, "longest")]

    asyncio.run(main())


def test_a_touch_hangs_up_and_the_sign_goes() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await dropped_in(robot)
            await robot.sent()
            await scenes(robot)
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            await settle()
            assert await robot.sent() == [ConversationEnd(DROP_IN, "user")]
            assert [(s.source, s.scene) for s in await scenes(robot)] == [("voice", None)]
            assert robot.speaker.drops == 1  # nothing of the person plays on
            assert await robot.state_changes() == [
                InteractionState.ATTENTIVE,
                InteractionState.IDLE,
            ]
            await robot.cloud_says(Voice(DROP_IN, b"\x07\x00"))
            assert bytes(robot.speaker.played) == CHIME

    asyncio.run(main())


def test_a_touch_outside_a_drop_in_ends_nothing() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            await settle()
            assert await robot.spoken() == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(conversation, VOICE)]

    asyncio.run(main())


def test_the_mute_ends_a_drop_in() -> None:
    async def main() -> None:
        async with running(settings_robot()) as robot:
            await dropped_in(robot)
            await robot.sent()
            robot.bus.publish(SettingChanged("voice.microphones", False))
            await settle()
            assert await robot.sent() == [ConversationEnd(DROP_IN, "muted")]
            assert [s.scene for s in await scenes(robot)] == ["drop_in", None]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("reason", "cue"),
    [("no_person", False), ("not_allowed", False), ("user", False), ("media_lost", True)],
)
def test_the_end_of_a_drop_in_takes_the_sign_away(reason: str, cue: bool) -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await dropped_in(robot)
            await robot.cloud_says(ConversationEnd(DROP_IN, reason))
            assert [s.scene for s in await scenes(robot)] == ["drop_in", None]
            assert await drop_ins(robot) == [True, False]
            assert robot.speaker.drops == 1
            assert await robot.state_changes() == [
                InteractionState.ATTENTIVE,
                InteractionState.IDLE,
            ]
            assert (robot.expressions.pending > 0) is cue

    asyncio.run(main())


def test_a_drop_in_that_ends_while_it_chimes_announces_nothing() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            await dropped_in(robot, announced=False)
            await robot.cloud_says(ConversationEnd(DROP_IN, "user"))
            robot.speaker.playing.set()
            await settle()
            assert await robot.sent() == []

    asyncio.run(main())


def test_a_drop_in_into_another_conversation_ends_at_once() -> None:
    async def main() -> None:
        async with running(Robot()) as robot:
            conversation = await in_a_conversation(robot)
            await robot.cloud_says(ConversationStart(DROP_IN, listen=True, drop_in="Linh"))
            assert await robot.sent() == [ConversationEnd(DROP_IN, "error")]
            assert await scenes(robot) == []
            await robot.microphones.heard(VOICE)
            assert await robot.sent() == [Speech(conversation, VOICE)]

    asyncio.run(main())


class Broken(Speaker):
    """A speaker that cannot play, and that takes a moment to stop."""

    async def write(self, pcm: bytes) -> None:
        raise OSError("the device went away")

    async def drop(self) -> None:
        await asyncio.sleep(0)
        await super().drop()


def test_a_drop_in_whose_chime_cannot_play_ends_at_once() -> None:
    """Nobody near was warned: nothing may go out, and no one waits for ``longest``."""

    async def main() -> None:
        async with running(Robot(speaker=Broken())) as robot:
            await dropped_in(robot)
            assert await robot.sent() == [ConversationEnd(DROP_IN, "error")]
            assert [s.scene for s in await scenes(robot)] == ["drop_in", None]
            assert await drop_ins(robot) == [True, False]
            assert robot.speaker.drops == 1
            assert await robot.state_changes() == [
                InteractionState.ATTENTIVE,
                InteractionState.IDLE,
            ]

    asyncio.run(main())


def test_a_drop_in_that_comes_while_muted_ends_at_once() -> None:
    """The link had not heard of the mute yet: voice ends it, before any sign or chime."""

    async def main() -> None:
        async with running(settings_robot()) as robot:
            robot.bus.publish(SettingChanged("voice.microphones", False))
            await settle()
            await dropped_in(robot)
            assert await robot.sent() == [ConversationEnd(DROP_IN, "muted")]
            assert await scenes(robot) == []
            assert await drop_ins(robot) == []
            assert await robot.state_changes() == []
            assert bytes(robot.speaker.played) == b""
            await robot.cloud_says(Voice(DROP_IN, b"\x07\x00"))
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            await settle()
            assert bytes(robot.speaker.played) == b""
            assert await robot.sent() == []

    asyncio.run(main())


class Watching(Speaker):
    """A speaker that notes what the screen shows as each write begins."""

    def __init__(self, screen: SimScreen) -> None:
        super().__init__()
        self.screen = screen
        self.seen: list[ScreenState] = []

    async def write(self, pcm: bytes) -> None:
        self.seen.append(self.screen.state)
        await super().write(pcm)


class Recording(SimScreen):
    """A screen that keeps each state it shows."""

    def __init__(self) -> None:
        super().__init__()
        self.states: list[ScreenState] = []

    async def show(self, state: ScreenState) -> None:
        self.states.append(state)
        await super().show(state)


SCREEN = {  # the screen module's settings, as in config/base.toml
    "quiet_db": -50.0,
    "loud_db": -10.0,
    "voice_rate": 25.0,
    "reaction_seconds": 3.0,
    "reaction_max_seconds": 30.0,
    "scene_max_seconds": 86400.0,
    "sleep_after": 5,
    "sleep_choices": [1, 2, 5, 10, 30],
}


@contextlib.asynccontextmanager
async def with_screen_and_settings(robot: Robot, screen: SimScreen) -> AsyncIterator[None]:
    """Run the screen and settings modules beside voice, on its bus."""

    def context(name: str, ports: dict[str, Any]) -> ModuleContext:
        info = RobotInfo(display_name="Robot", kind="robot", model="concept-v0")
        return ModuleContext(name, robot.bus, ports, info, logging.getLogger(f"test.{name}"))

    settings = SettingsModule(context("settings", {"settings": SimSettingsStore()}))
    ports = {"screen": screen, "display_power": SimDisplayPower()}
    modules = (settings, ScreenModule(context("screen", ports), **SCREEN))
    for module in modules:
        await module.start()
    tasks = [asyncio.create_task(module.run()) for module in modules]
    try:
        async with running(robot):
            yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for module in reversed(modules):
            await module.stop()


def test_nothing_covers_the_sign_and_a_touch_on_it_hangs_up() -> None:
    """The settings were open as a Drop In came: they close as its sign shows, before
    its chime; neither a press held nor the cloud opens them while it lasts, set-up's
    screen stays beneath it, and the touch that hangs up reaches the robot
    (docs/decisions/0031)."""

    async def main() -> None:
        screen = Recording()
        robot = Robot(speaker=Watching(screen))
        async with with_screen_and_settings(robot, screen):
            results = robot.bus.subscribe(CapabilityResult)
            screen.hold(0.5, 0.5)
            await settle()
            assert screen.state.panel is not None  # the owner opened the settings
            setup = {"state": "connecting"}
            robot.bus.publish(SceneRequest("setup", "setup", setup, ScreenPriority.ALERT))
            await dropped_in(robot, announced=False)
            [chiming] = robot.speaker.seen
            assert (chiming.scene, chiming.panel) == ("drop_in", None)
            signs = [state for state in screen.states if state.scene == "drop_in"]
            assert signs and all(state.panel is None for state in signs)

            screen.hold(0.5, 0.5)
            robot.bus.publish(CapabilityCall("c1", "settings.open", {}))
            new_code = {"state": "code", "code": "12345678", "discriminator": 1234}
            robot.bus.publish(SceneRequest("setup", "setup", new_code, ScreenPriority.ALERT))
            await settle()
            result = await within(results.get(), TIMEOUT)
            assert (result.call, dict(result.data)) == ("c1", {"open": False})
            assert (screen.state.scene, screen.state.panel) == ("drop_in", None)
            robot.speaker.playing.set()
            await settle()
            assert await robot.sent() == [DropInAnnounced(DROP_IN)]

            screen.tap(0.5, 0.5)
            await settle()
            assert await robot.spoken() == [ConversationEnd(DROP_IN, "user")]
            assert screen.state.scene == "setup"  # what was beneath shows again
            assert dict(screen.state.scene_data) == new_code
            screen.hold(0.5, 0.5)
            await settle()
            assert screen.state.panel is not None

    asyncio.run(main())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"notes": []}, "drop_in_notes"),
        ({"notes": [8000.0]}, "drop_in_notes"),
        ({"notes": [0.0]}, "drop_in_notes"),
        ({"notes": [float("nan")]}, "drop_in_notes"),
        ({"note": 0.0}, "drop_in_note"),
        ({"attack": 0.0}, "drop_in_attack"),
        ({"attack": 0.02}, "drop_in_attack"),
        ({"level": 0.0}, "drop_in_level"),
        ({"level": 1.5}, "drop_in_level"),
    ],
)
def test_the_chime_is_checked(change: dict[str, Any], message: str) -> None:
    given = {"notes": [440.0], "note": 0.01, "attack": 0.001, "level": 0.5, **change}
    with pytest.raises(ValueError, match=message):
        chime(FORMAT, **given)


def test_the_chime_rises_then_fades_to_silence_on_each_channel() -> None:
    stereo = chime(AudioFormat(16000, 2), [440.0, 880.0], 0.01, 0.002, 0.5)
    samples = array.array("h", stereo)
    assert len(samples) == 2 * 2 * 160
    assert samples[0::2] == samples[1::2]  # the same on both channels
    left = samples[0::2]
    assert left[0] == 0 and abs(left[159]) < 10  # starts and ends quiet
    assert max(abs(v) for v in left[:160]) <= 0.5 * 32767
    assert max(abs(v) for v in left[:160]) > 0.25 * 32767  # near its level, after the rise
    assert max(abs(v) for v in left[:16]) < max(abs(v) for v in left[16:48])  # it rises
