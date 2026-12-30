# SPDX-License-Identifier: MIT
"""Voice: listening and talking (docs/decisions/0013 and 0018)."""

from __future__ import annotations

import asyncio
import math
from array import array
from collections import deque
from collections.abc import Sequence

from ai_robot import native
from ai_robot.core.checks import count, positive, within
from ai_robot.core.ids import uuid7
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.settings import SettingsHost
from ai_robot.core.tasks import start_task
from ai_robot.messages import (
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
    Setting,
    SettingKind,
    SettingSection,
    SoundLevel,
    WakeReason,
    WakeUp,
)
from ai_robot.ports import (
    AudioFormat,
    AudioIn,
    AudioOut,
    ConversationAudio,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DropInAnnounced,
    Interrupted,
    MediaClosed,
    ResponseEnd,
    ResponseStart,
    ResponseStop,
    RobotPart,
    Speech,
    SpeechEnd,
    Trigger,
    TurnCancel,
    TurnStart,
    Voice,
    VoiceActivity,
    WakeWord,
)

# Fixed by the protocol (platform/protocols/cloud/README.md, Ending): the reasons a
# conversation ends as it should. After any other, the robot gives its cue.
ENDED_WELL = frozenset({"done", "user", "idle", "longest", "muted"})
# And those of a Drop In, whose person did not come or left, or which its setting or
# its privacy class no longer allows (Drop In, Its end).
DROP_IN_ENDED_WELL = ENDED_WELL | {"no_person", "not_allowed"}
# Fixed by the screen protocol (protocol/screen/vocabulary.json): a Drop In's sign.
DROP_IN_SCENE = "drop_in"

# The loudest 16-bit sample: 2**15 - 1, the largest signed 16-bit integer in two's
# complement, the format of the robot's audio (AudioFormat).
INT16_MOST = 32767


class VoiceModule(Module):
    """Listens and talks: it holds the robot's conversations with the cloud
    (docs/decisions/0018).

    - **Opening.** A wake word opens a conversation, if the cloud takes them. If it does
      not, or the conversation cannot start, the face shows ``offline_expression`` for
      ``offline_seconds``: the robot's cue, without words. The cloud may open one too,
      to listen or only to talk; a wake word ends one that does not listen, and opens
      another.
    - **Listening.** The robot streams what it hears for the whole conversation, the
      face showing it.
    - **Echo** (docs/decisions/0032). Unless what the microphones hear is cleared of what
      the speaker plays (their ``cancels_echo_of``), the robot streams nothing while it
      speaks, nor for ``echo_tail`` seconds after it plays anything as loud as
      ``echo_db``, in dB of full scale: the time its sound takes to leave the speaker and
      die away. In a Drop In, the person and the robot's side then take turns.
    - **Turns** are the cloud's: the face shows when the user speaks, when the robot
      thinks and when it speaks, and that it is attentive between turns.
    - **Answers** play as they come. With the echo cancelled, ``barge_in`` seconds of
      voice over an answer stop it at once, and the cloud hears of it; it already has
      the words.
    - **Limits.** The robot ends a conversation after ``nothing_heard`` seconds from its
      opening in which nobody spoke, neither the user, by its own ears or the cloud's, nor
      the robot: as after a false wake. It ends one after ``idle`` seconds of silence since
      its last answer, after ``longest`` seconds, and when its microphones go off. No
      silence ends it while an answer plays, nor while a turn is open or waits for its
      answer. A turn that the cloud drops counts as silence, whole, and so does an open one
      that a new turn ends (What counts as silence).
    - **A room that the cloud closed** (``MediaClosed``). The conversation's end is on its
      way: until it comes, the robot streams nothing, and shows neither that it listens nor
      a Drop In's sign. A wake word ends the conversation at once and opens another, and
      what ends any conversation ends this one.
    - **Drop In.** The cloud may open one for a person of the home
      (platform/protocols/cloud/README.md, Drop In): the robot says that one lasts
      (``DropInChanged``), shows its sign, the screen protocol's ``drop_in`` scene, above
      every other request (``ScreenPriority.PRIVACY``), and plays its chime, then streams
      what it hears and plays the person's voice. The chime (docs/decisions/0031) is
      ``drop_in_notes``, in Hz, one after the other, each ``drop_in_note`` seconds long,
      rising over ``drop_in_attack`` seconds and then fading to silence, at
      ``drop_in_level`` of full scale and at no less than ``drop_in_least_volume``
      percent. A touch on the screen ends it, and so do the mute and ``longest``, but no
      silence; one that comes while the microphones are off ends at once, ``muted``, and
      one whose chime cannot play, ``error``.
    - **Voice** is a window whose probability of voice reaches ``voice_threshold``.
      Durations are measured in the audio heard, to the byte, not on a clock.

    It publishes where the conversation is (``InteractionChanged``), and the loudness
    of what the microphones hear (``SoundLevel``).

    **Settings** (docs/decisions/0016): the ``volume`` of the robot's voice, in percent;
    whether the ``microphones`` are on (off, the robot hears nothing, and the screen
    says so: ``MicrophonesChanged``, PRIV-1); and ``idle``, which trades privacy for
    ease, from ``idle_least`` to ``idle_most`` seconds.
    """

    owns = ("audio_in", "audio_out", "wake_word", "voice_activity")

    def __init__(
        self,
        ctx: ModuleContext,
        *,
        voice_threshold: float,
        nothing_heard: float,
        barge_in: float,
        longest: float,
        offline_expression: str,
        offline_seconds: float,
        volume: int,
        microphones: bool,
        idle: int,
        idle_least: int,
        idle_most: int,
        volume_step: int,
        idle_step: int,
        drop_in_notes: Sequence[float],
        drop_in_note: float,
        drop_in_attack: float,
        drop_in_level: float,
        drop_in_least_volume: int,
        echo_db: float,
        echo_tail: float,
        from_cloud_backlog: int,
        ended_kept: int,
    ) -> None:
        super().__init__(ctx)
        self.microphones = self.port("audio_in", AudioIn)
        self.speaker = self.port("audio_out", AudioOut)
        self.wake_word = self.port("wake_word", WakeWord)
        self.voice_activity = self.port("voice_activity", VoiceActivity)
        self.voice_threshold = within("voice_threshold", voice_threshold, 0, 1)
        self.nothing_heard = positive("nothing_heard", nothing_heard)
        self.barge_in = positive("barge_in", barge_in)
        self.longest = positive("longest", longest)
        if not offline_expression:
            raise ValueError("offline_expression must name an expression")
        self.offline_expression = offline_expression
        self.offline_seconds = positive("offline_seconds", offline_seconds)
        if positive("idle_least", idle_least) > idle_most:
            raise ValueError(f"idle_most must not be below idle_least, got {idle_most}")
        self.volume = volume
        self.microphones_on = microphones
        self._said_microphones = False  # whether it told the others yet
        self.settings = SettingsHost(self)
        self.settings.add(
            Setting(
                "voice.volume",
                SettingKind.VALUE,
                SettingSection.SOUND,
                "Volume",
                volume,
                schema={
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 100,
                    "multipleOf": count("volume_step", volume_step),
                },
                unit="%",
            ),
            self._set_volume,
        )
        self.settings.add(
            Setting(
                "voice.microphones",
                SettingKind.VALUE,
                SettingSection.SOUND,
                "Microphones",
                microphones,
                schema={"type": "boolean"},
                help="Off, the robot hears nothing until they are on again",
            ),
            self._set_microphones,
        )
        self.settings.add(
            Setting(
                "voice.idle",
                SettingKind.VALUE,
                SettingSection.SOUND,
                "End a conversation after",
                idle,
                schema={
                    "type": "integer",
                    "minimum": idle_least,
                    "maximum": idle_most,
                    "multipleOf": count("idle_step", idle_step),
                },
                unit="s",
                help="Seconds in which nobody speaks to the robot",
            ),
            self._set_idle,
        )
        for port in (self.wake_word, self.voice_activity):
            if port.format != self.microphones.format:
                raise ValueError(
                    f"the microphones give {self.microphones.format}, "
                    f"but {type(port).__name__} takes {port.format}"
                )
        self._chime = chime(
            self.speaker.format, drop_in_notes, drop_in_note, drop_in_attack, drop_in_level
        )
        self.drop_in_least_volume = within("drop_in_least_volume", drop_in_least_volume, 0, 100)
        if not (math.isfinite(echo_db) and echo_db <= 0):
            raise ValueError("echo_db must be a level in dB of full scale: 0 or below")
        self._echo_level = INT16_MOST * 10 ** (echo_db / 20)  # the RMS that echoes
        self.rate = self.microphones.format.bytes_per_second
        # The durations, in bytes of audio heard, which add up exactly.
        self._nothing_heard = self._bytes(self.nothing_heard)
        self._barge_in = self._bytes(self.barge_in)
        self._longest = self._bytes(self.longest)
        self._idle = self._bytes(idle)
        self._echo_tail = self._bytes(positive("echo_tail", echo_tail))
        self._echoing = 0  # what the robot played still echoes for so much audio heard
        self.status = self.bus.subscribe(CloudStatus)
        self.from_cloud = self.bus.subscribe(
            ConversationFromCloud, maxsize=count("from_cloud_backlog", from_cloud_backlog)
        )
        self.touches = self.bus.subscribe(ScreenTouched)
        self.conversations = False  # whether the cloud takes conversations now
        self.state = InteractionState.IDLE
        # The conversation, while there is one.
        self.conversation: str | None = None
        self.started = False  # the cloud accepted it, or opened it
        self.listen = False  # the robot streams what it hears
        self.turn: str | None = None  # the cloud's turn, until its answer starts or it drops it
        self.thinking = False  # the user has finished speaking: an answer is coming
        self.response: str | None = None  # the answer playing
        self._muted = False  # drop the cloud's voice: its answer was stopped or interrupted
        self.closing = False  # the cloud closed its room: its end is on its way
        self.dropping_in = False  # the conversation is a Drop In
        self.announced = False  # its chime played: what the robot hears may go out
        self._announcing: asyncio.Task[None] | None = None  # plays the chime
        self._finishing: asyncio.Task[None] | None = None  # plays out an answer that ended
        self._ended: deque[str] = deque(maxlen=count("ended_kept", ended_kept))
        # What was heard in it, in bytes of audio.
        self._heard = 0  # since it opened
        self._spoken = False  # whether anyone spoke since: the user, or the robot
        self._quiet = 0  # the silence since the last answer (What counts as silence)
        self._turn_heard = 0  # since the turn started, or an answer that it began over ended
        self._voice_run = 0  # voice heard over the answer, without a break

    # ---- lifecycle ----

    async def start(self) -> None:
        audio = ConversationAudio(self.microphones.format, self.speaker.format)
        self.bus.publish(ConversationOffered(self.name, audio, drop_in=True))
        self.bus.publish(InteractionChanged(self.state))
        self.settings.offer()

    async def run(self) -> None:
        await self.settings.apply_pending()  # the owner's choices, before anything is heard
        self.bus.publish(MicrophonesChanged(self.microphones_on))
        self._said_microphones = True
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._listen())
            tasks.create_task(self._hear_the_cloud())
            tasks.create_task(self._follow_status())
            tasks.create_task(self._follow_touches())
            tasks.create_task(self.settings.serve())

    async def stop(self) -> None:
        self.status.close()
        self.from_cloud.close()
        self.touches.close()
        self.settings.close()
        self._cancel_finishing()
        self._cancel_announcing()
        await self.speaker.drop()

    # ---- what the microphones hear ----

    async def _listen(self) -> None:
        while True:
            chunk = await self.microphones.read()
            echoing = self._echoing > 0
            self._echoing = max(0, self._echoing - len(chunk))
            if not self.microphones_on:
                continue  # off: nothing is heard, nor measured
            self.bus.publish(SoundLevel(native.rms_int16(chunk)))
            # The engines hear everything, so that their state follows the audio.
            voiced = await self.voice_activity.voice(chunk) >= self.voice_threshold
            wake_word = await self.wake_word.spot(chunk)
            if wake_word is not None:
                self.wake_word.reset()  # so that the same words are not spotted twice
            if wake_word is not None and not self.listening:
                self.log.info("heard %r", wake_word)
                self.bus.publish(WakeUp(self.name, WakeReason.WAKE_WORD))
                await self._open(Trigger.WAKE_WORD)
            elif self.conversation is not None:
                await self._hear(chunk, voiced, echoing)

    @property
    def listening(self) -> bool:
        """Whether the conversation streams what the robot hears: one that listens, whose
        room the cloud has not closed."""
        return self.listen and not self.closing

    async def _hear(self, chunk: bytes, voiced: bool, echoing: bool) -> None:
        """A chunk heard in the conversation, ``echoing`` what the robot played: stream
        it, watch for a barge-in, and keep the conversation within its limits."""
        assert self.conversation is not None
        size = len(chunk)
        self._heard += size
        speaking = self._speaking()
        if self.listening and (self.announced or not self.dropping_in):
            self._spoken = self._spoken or voiced
            if self.echo_cancelled or not (speaking or echoing):
                self._send(Speech(self.conversation, chunk))
        if self._heard >= self._longest:
            await self._end("longest")
        elif speaking:
            if self.listening and self.echo_cancelled and self.response is not None:
                await self._watch_for_barge_in(voiced, size)
        elif self.turn is not None:  # open, or taken: its answer may be slow
            self._turn_heard += size  # silence once the cloud drops the turn
        else:
            if not (self.listening and voiced):
                self._quiet += size
            if self.dropping_in:
                return  # a call between people has its silences (Drop In, Its end)
            if self.listen and not self._spoken and self._heard >= self._nothing_heard:
                self.log.info("nothing heard in conversation %s", self.conversation)
                await self._end("idle")
            elif self._quiet >= self._idle:
                await self._end("idle")

    async def _watch_for_barge_in(self, voiced: bool, size: int) -> None:
        """Voice over the answer: ``barge_in`` of it stops the answer at once (PERF-3).
        The stream goes on, so the cloud already has the words that interrupted."""
        self._voice_run = self._voice_run + size if voiced else 0
        if self._voice_run < self._barge_in:
            return
        assert self.conversation is not None and self.response is not None
        self.log.info("barge-in over response %s", self.response)
        self._send(Interrupted(self.conversation, self.response))
        self._set_state(InteractionState.LISTENING)  # before the wait: an end may come in it
        await self._stop_answer()

    # ---- opening and ending ----

    async def _open(self, trigger: Trigger) -> None:
        """Ask the cloud for a conversation, and listen from now on."""
        if self.conversation is not None:  # one that does not listen: the user ends it
            await self._end("media_lost" if self.closing else "user")
        await self._stop_answer()  # what is left of one that ended
        if not self.conversations:
            self.log.info("the cloud takes no conversations now")
            self._cue()
            return
        self.conversation = uuid7()
        self.started = False
        self.listen = True
        self._reset()
        self._send(ConversationRequest(self.conversation, trigger))
        self._set_state(InteractionState.TRIGGERED)

    def _on_start(self, part: ConversationStart) -> None:
        if part.conversation == self.conversation:  # the one the robot asked for
            self.started = True
            self.listen = part.listen
            if self.state is InteractionState.TRIGGERED:
                self._set_state(self._at_rest())
            return
        if part.conversation in self._ended:
            return  # the robot ended it before it started
        if self.conversation is not None:
            self.log.warning("conversation %s starts while another is open", part.conversation)
            if part.drop_in is not None:  # it can show no sign: it ends
                self._send(ConversationEnd(part.conversation, "error"))
            return
        if part.drop_in is not None:
            self._drop_in(part.conversation, part.drop_in)
            return
        purpose = "to listen" if part.listen else "to talk"
        self.log.info("the cloud opens conversation %s %s", part.conversation, purpose)
        self.conversation = part.conversation
        self.started = True
        self.listen = part.listen
        self._reset()
        self._set_state(self._at_rest())

    def _drop_in(self, conversation: str, name: str) -> None:
        """A person of the home, ``name``, drops in: the sign shows and the chime plays,
        before anything heard goes out (Drop In, What the device plays and shows). The
        face shows that the robot listens, which wakes it."""
        self.log.info("the cloud opens Drop In %s", conversation)  # no name (PRIV-5)
        if not self.microphones_on:  # muted before the link heard of it (Drop In, Its end)
            self.log.info("ending Drop In %s at once: the microphones are off", conversation)
            self._send(ConversationEnd(conversation, "muted"))
            return
        self.conversation = conversation
        self.started = True
        self.listen = True
        self.dropping_in = True
        self.announced = False
        self._reset()
        self.bus.publish(DropInChanged(live=True))  # first: a panel open closes with it
        sign = SceneRequest(self.name, DROP_IN_SCENE, {"name": name}, ScreenPriority.PRIVACY)
        self.bus.publish(sign)
        self._set_state(InteractionState.ATTENTIVE)
        self._announcing = start_task(
            self._announce(conversation), "playing the chime of a Drop In", self.log
        )

    async def _announce(self, conversation: str) -> None:
        volume = max(self.volume, self.drop_in_least_volume)
        chime = self._chime if volume == 100 else native.scale_int16(self._chime, volume / 100)
        try:
            await self._play(chime)
            await self.speaker.drain()
        except Exception:  # the speaker failed: nobody near was warned, so it ends
            # Still this Drop In, since its end cancels this task; forgotten first, so
            # that the end it makes now does not cancel it.
            self._announcing = None
            self.log.exception("the chime of Drop In %s could not play", conversation)
            await self._end("error")
            return
        self._announcing = None
        if self.conversation == conversation:
            self.announced = True
            self._send(DropInAnnounced(conversation))

    async def _follow_touches(self) -> None:
        while True:
            await self.touches.get()
            if self.dropping_in:  # a touch hangs up (Drop In, Its end)
                await self._end("user")

    async def _end(self, reason: str) -> None:
        """The robot ends the conversation."""
        assert self.conversation is not None
        self.log.info("ending conversation %s: %s", self.conversation, reason)
        self._send(ConversationEnd(self.conversation, reason))
        dropped_in = self.dropping_in
        self._forget()
        self._set_state(InteractionState.IDLE)  # before the waits: another may open in them
        await self._stop_answer()
        if dropped_in:  # nothing of the person, nor of the chime, plays on
            await self.speaker.drop()

    async def _on_end(self, part: ConversationEnd) -> None:
        """The conversation ended, or could not start."""
        self.log.info("conversation %s ended: %s", part.conversation, part.reason)
        dropped_in = self.dropping_in
        well = DROP_IN_ENDED_WELL if dropped_in else ENDED_WELL
        cue = not self.started or part.reason not in well
        self._forget()
        await self._play_out(dropped_in)
        if cue:
            self._cue()

    async def _on_closed(self) -> None:
        """The cloud closed the conversation's room: its end is on its way, and says why. The
        robot hears nothing more in it, and shows so at once (PRIV-1), but no loss (The room,
        A room that the cloud closed)."""
        self.log.info("the cloud closed the room of conversation %s", self.conversation)
        self.closing = True
        if self.dropping_in:
            self._hang_up()
        await self._play_out(self.dropping_in)

    async def _play_out(self, dropped_in: bool) -> None:
        """Nothing more comes of the conversation: what is left of an answer plays out, but
        nothing of a Drop In."""
        if self.response is not None and self._finishing is None:
            self._finish_once_played()  # its end will not come
        if self._finishing is None:  # before the wait: another conversation may open in it
            self._set_state(InteractionState.IDLE)
        if dropped_in:
            await self.speaker.drop()

    def _hang_up(self) -> None:
        """The Drop In is live no more: its chime stops, and its sign goes."""
        self._cancel_announcing()
        self.bus.publish(SceneRequest(self.name, None))
        self.bus.publish(DropInChanged(live=False))

    def _forget(self) -> None:
        if self.conversation is not None:
            self._ended.append(self.conversation)
        self.conversation = None
        self.started = False
        self.listen = False
        self.turn = None
        self.thinking = False
        if self.dropping_in and not self.closing:  # the closing hung up already
            self._hang_up()
        self.dropping_in = False
        self.closing = False

    def _reset(self) -> None:
        """What a new conversation has heard: nothing yet."""
        self.turn = None
        self.thinking = False
        self._heard = 0
        self._spoken = False
        self._quiet = 0
        self._turn_heard = 0
        self._voice_run = 0
        self._muted = False

    def _cue(self) -> None:
        """The robot's cue that it cannot talk now: a face, without words."""
        self.bus.publish(
            ExpressionRequest(self.name, self.offline_expression, duration=self.offline_seconds)
        )

    # ---- what the cloud says ----

    async def _hear_the_cloud(self) -> None:
        while True:
            part = (await self.from_cloud.get()).part
            if isinstance(part, ConversationStart):
                self._on_start(part)
            elif part.conversation != self.conversation:
                continue  # it crossed the end of its conversation
            elif isinstance(part, Voice):
                if not self._muted and (self.announced or not self.dropping_in):
                    await self._play(self._at_volume(part.pcm))
            elif isinstance(part, TurnStart):
                if self.turn is not None and not self.thinking:  # one still open: silence
                    self._quiet += self._turn_heard
                self.turn = part.turn
                self.thinking = False
                self._turn_heard = 0
                self._spoken = True
                if not self._speaking():
                    self._set_state(InteractionState.LISTENING)
            elif isinstance(part, SpeechEnd):
                if part.turn == self.turn:
                    self.thinking = True
                    if not self._speaking():
                        self._set_state(InteractionState.PROCESSING)
            elif isinstance(part, TurnCancel):
                if part.turn == self.turn:
                    self.log.info("the cloud drops turn %s: %s", part.turn, part.reason)
                    self.turn = None
                    self.thinking = False
                    self._quiet += self._turn_heard  # it was not meant for the robot
                    if not self._speaking():
                        self._set_state(self._at_rest())
            elif isinstance(part, ResponseStart):
                self._on_response(part)
            elif isinstance(part, ResponseEnd):
                if part.response == self.response:
                    self._finish_once_played()
            elif isinstance(part, ResponseStop):
                if part.response == self.response:
                    await self._stop_answer()
                    self._set_state(self._at_rest())
            elif isinstance(part, MediaClosed):
                await self._on_closed()
            elif isinstance(part, ConversationEnd):
                await self._on_end(part)

    def _on_response(self, part: ResponseStart) -> None:
        self._cancel_finishing()  # a new answer ends the one before
        self.response = part.response
        self._muted = False
        self._voice_run = 0
        if part.turn == self.turn:  # one that no turn asked for closes none
            self.turn = None
            self.thinking = False
        self._spoken = True
        self._quiet = 0  # the silence, and the time of a turn still open, count from the
        self._turn_heard = 0  # answer's end (What counts as silence)
        self._set_state(InteractionState.SPEAKING)

    def _finish_once_played(self) -> None:
        """Once the answer has been played, go back to what the conversation is."""

        async def finish() -> None:
            await self.speaker.drain()
            self._finishing = None
            self.response = None
            self._set_state(self._at_rest())

        self._finishing = start_task(finish(), "finishing an answer", self.log)

    async def _stop_answer(self) -> None:
        """Stop the answer playing at once, if one plays, and drop the rest of its voice."""
        if not self._speaking():
            return
        self._cancel_finishing()
        if self.response is not None:
            self._muted = True
        self.response = None
        self._voice_run = 0
        await self.speaker.drop()

    def _speaking(self) -> bool:
        """Whether an answer plays, or plays out."""
        return self.response is not None or self._finishing is not None

    @property
    def echo_cancelled(self) -> bool:
        """Whether what the microphones hear is cleared of what the speaker plays: asked
        each time, since the microphones find out once open (docs/decisions/0032)."""
        return self.microphones.cancels_echo_of(self.speaker)

    async def _play(self, pcm: bytes) -> None:
        """Play ``pcm``; when it is loud enough to echo, the microphones hear its echo
        until ``echo_tail`` after ``write`` returns, which is when little of it is left to
        play: what the speaker holds."""
        await self.speaker.write(pcm)
        if native.rms_int16(pcm) >= self._echo_level:
            self._echoing = self._echo_tail

    def _at_rest(self) -> InteractionState:
        """Where the conversation is between its turns and answers."""
        if self.conversation is None or self.closing:
            return InteractionState.IDLE
        if self.thinking:
            return InteractionState.PROCESSING
        if self.turn is not None:
            return InteractionState.LISTENING
        return InteractionState.ATTENTIVE if self.listen else InteractionState.IDLE

    async def _follow_status(self) -> None:
        while True:
            status = await self.status.get()
            self.conversations = status.online and status.conversations

    # ---- settings ----

    async def _set_volume(self, volume: int) -> None:
        self.volume = volume

    async def _set_idle(self, idle: int) -> None:
        self._idle = self._bytes(idle)

    async def _set_microphones(self, on: bool) -> None:
        if on == self.microphones_on:
            return
        self.microphones_on = on
        if on:
            # What was heard before they went off is no part of what comes now.
            self.wake_word.reset()
            self.voice_activity.reset()
            self.log.info("the microphones are on")
        else:
            self.log.info("the microphones are off")
            if self.conversation is not None and self.listen:
                await self._end("muted")
        if self._said_microphones:
            self.bus.publish(MicrophonesChanged(on))

    def _at_volume(self, pcm: bytes) -> bytes:
        return pcm if self.volume == 100 else native.scale_int16(pcm, self.volume / 100)

    # ---- helpers ----

    def _bytes(self, seconds: float) -> int:
        """``seconds`` of the microphones' audio, in whole frames' bytes."""
        frame = self.microphones.format.frame_bytes
        return round(seconds * self.rate / frame) * frame

    def _send(self, part: RobotPart) -> None:
        self.bus.publish(ConversationToCloud(part))

    def _set_state(self, state: InteractionState) -> None:
        if state != self.state:
            self.state = state
            self.bus.publish(InteractionChanged(state))

    def _cancel_announcing(self) -> None:
        if self._announcing is not None:
            self._announcing.cancel()
            self._announcing = None

    def _cancel_finishing(self) -> None:
        if self._finishing is not None:
            self._finishing.cancel()
            self._finishing = None


def chime(
    audio: AudioFormat, notes: Sequence[float], note: float, attack: float, level: float
) -> bytes:
    """A Drop In's chime in ``audio``'s format, 16-bit samples in the machine's order as
    the speaker takes them: each of ``notes``, in Hz, one after the other, ``note``
    seconds long, rising over ``attack`` seconds, then fading to silence, at ``level`` of
    full scale. The robot makes it, so that no vendor's sound is used (docs/decisions/0031)."""
    rate = audio.sample_rate
    if not notes:
        raise ValueError("drop_in_notes must name at least one note")
    for pitch in notes:
        if not (math.isfinite(pitch) and 0 < pitch < rate / 2):
            raise ValueError(f"drop_in_notes: {pitch} Hz is not between 0 and {rate / 2:g} Hz")
    if not 0 < attack <= positive("drop_in_note", note):
        raise ValueError(f"drop_in_attack must be above 0 and at most drop_in_note, got {attack}")
    if within("drop_in_level", level, 0, 1) == 0:
        raise ValueError(f"drop_in_level must be above 0, got {level}")
    length = round(note * rate)
    rise = max(1, round(attack * rate))
    full = level * INT16_MOST
    samples = array("h")
    for pitch in notes:
        for n in range(length):
            envelope = min(1.0, n / rise) * (1 - n / length) ** 2
            value = round(full * envelope * math.sin(2 * math.pi * pitch * n / rate))
            samples.extend([value] * audio.channels)
    return samples.tobytes()
