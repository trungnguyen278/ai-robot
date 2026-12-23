# SPDX-License-Identifier: MIT
"""Microphones and speaker."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from ai_robot.ports.base import Port


@dataclass(frozen=True, slots=True)
class AudioFormat:
    """Signed 16-bit little-endian PCM, channels interleaved."""

    sample_rate: int  # frames per second
    channels: int

    def __post_init__(self) -> None:
        if self.sample_rate <= 0 or self.channels <= 0:
            raise ValueError(
                f"invalid audio format: {self.sample_rate} Hz, {self.channels} channel(s)"
            )

    @property
    def frame_bytes(self) -> int:
        """Bytes per frame: one sample for each channel."""
        return 2 * self.channels

    @property
    def bytes_per_second(self) -> int:
        return self.sample_rate * self.frame_bytes


class EchoCanceller(StrEnum):
    """What clears what the microphones hear of what the robot plays, its echo, chosen in
    the configuration (docs/decisions/0032-echo.md)."""

    NONE = "none"  # nothing: the robot streams nothing while it plays
    DEVICE = "device"  # the microphones themselves: a voice processor's, or headphones
    PIPEWIRE = "pipewire"  # PipeWire's echo canceller, its default input and output

    @classmethod
    def named(cls, name: str) -> EchoCanceller:
        """The canceller called ``name`` in the configuration."""
        try:
            return cls(name)
        except ValueError:
            choices = ", ".join(repr(choice.value) for choice in cls)
            raise ValueError(f"echo_canceller must be one of {choices}") from None


class AudioIn(Port):
    """Microphones."""

    @property
    @abstractmethod
    def format(self) -> AudioFormat:
        """Format of the audio returned by ``read``."""

    @abstractmethod
    def cancels_echo_of(self, speaker: AudioOut) -> bool:
        """Whether what they hear is cleared of what ``speaker`` plays, its echo: by the
        echo canceller of the configuration, once found working, and only if what
        ``speaker`` plays reaches it (docs/decisions/0032-echo.md)."""

    @abstractmethod
    async def read(self) -> bytes:
        """Wait for the next chunk of audio and return it."""


class AudioOut(Port):
    """Speaker."""

    @property
    @abstractmethod
    def format(self) -> AudioFormat:
        """Format of the audio accepted by ``write``."""

    @abstractmethod
    async def write(self, pcm: bytes) -> None:
        """Queue audio for playback, waiting while the output buffer is full."""

    @abstractmethod
    async def drain(self) -> None:
        """Wait until the audio queued before the call has been played; what is
        written meanwhile does not hold it up."""

    @abstractmethod
    async def drop(self) -> None:
        """Stop playback at once and discard queued audio, e.g. when interrupted."""
