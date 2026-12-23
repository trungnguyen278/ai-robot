# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio

import pytest
from waiting import within

from ai_robot.adapters.sim.audio import SimAudioIn, SimAudioOut


def test_the_microphones_deliver_chunks_in_real_time() -> None:
    async def scenario() -> None:
        microphones = SimAudioIn(sample_rate=16000, channels=1, chunk_ms=20, echo_canceller="none")
        loop = asyncio.get_running_loop()
        began = loop.time()
        chunks = [await microphones.read() for _ in range(5)]
        assert all(len(chunk) == 640 for chunk in chunks)  # 320 samples of 2 bytes
        assert loop.time() - began >= 0.09

    asyncio.run(scenario())


@pytest.mark.parametrize(("canceller", "cancelled"), [("none", False), ("device", True)])
def test_the_microphones_claim_what_the_configuration_says(canceller: str, cancelled: bool) -> None:
    microphones = SimAudioIn(sample_rate=16000, channels=1, chunk_ms=20, echo_canceller=canceller)
    speaker = SimAudioOut(sample_rate=16000, channels=1, buffer_ms=200.0)
    assert microphones.cancels_echo_of(speaker) is cancelled


@pytest.mark.parametrize(("canceller", "message"), [("pipewire", "portaudio"), ("", "one of")])
def test_the_microphones_take_no_canceller_they_cannot_have(canceller: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        SimAudioIn(sample_rate=16000, channels=1, chunk_ms=20, echo_canceller=canceller)


def test_the_speaker_takes_as_long_as_real_playback() -> None:
    async def scenario() -> None:
        speaker = SimAudioOut(sample_rate=16000, channels=1, buffer_ms=100.0)
        loop = asyncio.get_running_loop()
        began = loop.time()
        await within(speaker.write(bytes(9600)), timeout=1.0)  # 0.3 s of audio
        written = loop.time() - began  # once 0.1 s, the buffer, is left
        await within(speaker.drain(), timeout=1.0)
        assert written >= 0.1 and loop.time() - began >= 0.15  # half of 0.2 s and of 0.3 s

    asyncio.run(scenario())


def test_drop_releases_a_blocked_writer() -> None:
    async def scenario() -> None:
        speaker = SimAudioOut(sample_rate=16000, channels=1, buffer_ms=200.0)
        loop = asyncio.get_running_loop()
        began = loop.time()
        writing = asyncio.create_task(speaker.write(bytes(3 * 32000)))  # 3 s of audio
        await asyncio.sleep(0.05)
        await speaker.drop()
        await within(writing, timeout=1.0)
        await within(speaker.drain(), timeout=1.0)
        assert loop.time() - began < 1.0

    asyncio.run(scenario())
