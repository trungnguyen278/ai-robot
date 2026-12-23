# SPDX-License-Identifier: MIT
"""PipeWire's echo canceller, chosen with ``echo_canceller = "pipewire"``
(docs/decisions/0032-echo.md).

PipeWire's echo-cancel module, with the WebRTC audio processing library, offers a source and
a sink. What is played into the sink is the echo that it takes out of what the microphones
hear, and the source gives what is left. With the two as PipeWire's default input and
output, everything that the robot plays reaches the canceller, and the robot hears what is
left (docs/decisions/0013-listening-on-the-robot.md).

The robot writes the module's configuration from its own, and ``tools/pi/audio.sh`` puts it
in place and makes the two the defaults. Each time the microphones open, the robot asks
PipeWire whether they still are: only then does it count its echo as cancelled.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ai_robot.core.data import read_json

log = logging.getLogger(__name__)

# PipeWire's names (docs.pipewire.org, page_module_echo_cancel, PipeWire 1.6; read
# 2026-12-23).
MODULE = "libpipewire-module-echo-cancel"
LIBRARY = "aec/libspa-aec-webrtc"  # the module's only canceller (spa/plugins/aec/aec-webrtc.cpp)
WEBRTC = "webrtc."  # the prefix of the WebRTC library's own settings, in aec.args
# What pw-dump prints of WirePlumber's choices: the metadata named "default", whose
# default.audio.* keys hold the default nodes' names as JSON (src/tools/pw-dump.c;
# WirePlumber 0.5, src/scripts/default-nodes).
METADATA = "PipeWire:Interface:Metadata"
DEFAULTS = "default"
SOURCE_KEY = "default.audio.source"
SINK_KEY = "default.audio.sink"
DUMP = ("pw-dump",)  # PipeWire's tool that prints its objects as JSON

SETTINGS = (
    "source",
    "sink",
    "microphones",
    "speaker",
    "position",
    "webrtc",
    "dump_timeout",
)
HEADER = """\
# PipeWire's echo canceller for the robot (docs/decisions/0032-echo.md), written by
# tools/pi/audio.sh from the robot's configuration, [ports.audio_in.portaudio.pipewire].
# Change that, not this file, and run the script again.
"""


@dataclass(frozen=True)
class Canceller:
    """PipeWire's echo canceller, as the ``[ports.audio_in.portaudio.pipewire]`` table
    describes it."""

    source: str  # its source's node name: what the robot hears
    sink: str  # its sink's node name: what the robot plays into
    microphones: str  # the node that it hears through, or "" for PipeWire's choice
    speaker: str  # the node that it plays through, or "" for PipeWire's choice
    position: tuple[str, ...]  # its channels, by PipeWire's names
    webrtc: Mapping[str, bool | int | float | str]  # the WebRTC library's settings
    dump_timeout: float  # the seconds pw-dump may take to answer

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> Canceller:
        """The canceller that ``settings``, the table, describes."""
        for key in settings:
            if key not in SETTINGS:
                raise ValueError(f"pipewire: unknown setting {key!r}")
        for key in SETTINGS:
            if key not in settings:
                raise ValueError(f"pipewire.{key} is missing")
        source = _name(settings, "source")
        sink = _name(settings, "sink")
        if source == sink:
            raise ValueError("pipewire.source and pipewire.sink must differ")
        position = settings["position"]
        if (
            not isinstance(position, list)
            or not position
            or not all(isinstance(channel, str) and channel for channel in position)
        ):
            raise ValueError("pipewire.position must list the channels, by PipeWire's names")
        webrtc = settings["webrtc"]
        if not isinstance(webrtc, Mapping):
            raise ValueError("pipewire.webrtc must be a table")
        for key, value in webrtc.items():
            if not isinstance(value, bool | int | float | str):
                raise ValueError(f"pipewire.webrtc.{key} must be a boolean, a number or text")
        dump_timeout = settings["dump_timeout"]
        if (
            isinstance(dump_timeout, bool)
            or not isinstance(dump_timeout, int | float)
            or not math.isfinite(dump_timeout)
            or dump_timeout <= 0
        ):
            raise ValueError("pipewire.dump_timeout must be a positive number of seconds")
        return cls(
            source=source,
            sink=sink,
            microphones=_target(settings, "microphones"),
            speaker=_target(settings, "speaker"),
            position=tuple(position),
            webrtc=dict(webrtc),
            dump_timeout=float(dump_timeout),
        )


def _name(settings: Mapping[str, Any], key: str) -> str:
    value = settings[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"pipewire.{key} must name a node")
    return value


def _target(settings: Mapping[str, Any], key: str) -> str:
    value = settings[key]
    if not isinstance(value, str):
        raise ValueError(f"pipewire.{key} must name a node, or be empty for PipeWire's choice")
    return value


def configuration(canceller: Canceller) -> str:
    """PipeWire's configuration that loads ``canceller``: a drop-in for ``pipewire.conf.d``,
    whose arrays are appended to PipeWire's own, in standard JSON, which PipeWire reads too
    (pipewire.conf(5))."""
    args: dict[str, Any] = {
        "library.name": LIBRARY,
        "audio.position": list(canceller.position),
        "aec.args": {WEBRTC + key: value for key, value in canceller.webrtc.items()},
        "capture.props": _targeting(canceller.microphones),
        "source.props": {"node.name": canceller.source},
        "sink.props": {"node.name": canceller.sink},
        "playback.props": _targeting(canceller.speaker),
    }
    modules = [{"name": MODULE, "args": args}]
    return f"{HEADER}context.modules = {json.dumps(modules, indent=4)}\n"


def _targeting(node: str) -> dict[str, str]:
    """A stream's properties that link it to ``node``; none leave the choice to PipeWire."""
    return {"target.object": node} if node else {}


async def defaults(timeout: float) -> tuple[str | None, str | None]:
    """The names of PipeWire's default input and output, as WirePlumber chose them; None
    for one that it has not chosen. Raises ValueError, saying why, when PipeWire cannot be
    asked within ``timeout`` seconds."""
    try:
        process = await asyncio.create_subprocess_exec(
            *DUMP, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError:
        raise ValueError("pw-dump did not start: is PipeWire installed?") from None
    try:
        async with asyncio.timeout(timeout):
            output, _ = await process.communicate()
    except TimeoutError:
        raise ValueError(f"pw-dump did not answer within {timeout:g} s") from None
    finally:
        if process.returncode is None:  # timed out, or cancelled: end it, and reap it
            process.kill()
            await process.wait()
    if process.returncode:
        raise ValueError("pw-dump failed: is PipeWire running?")
    return _defaults(output)


def _defaults(output: bytes) -> tuple[str | None, str | None]:
    # Another program's JSON, read as any other side's: a value that any client of
    # PipeWire set in its metadata, which pw-dump prints as it is, may nest past what
    # json.loads survives (src/tools/pw-dump.c, json_dump_val).
    try:
        objects = read_json(output)
    except ValueError as error:  # it names the rule broken, never the text
        raise ValueError(f"pw-dump printed no JSON that the robot reads: {error}") from None
    if not isinstance(objects, list):
        raise ValueError("pw-dump printed no list of objects")
    chosen: dict[str, str | None] = {SOURCE_KEY: None, SINK_KEY: None}
    for item in objects:
        if (
            isinstance(item, dict)
            and item.get("type") == METADATA
            and isinstance(item.get("props"), dict)
            and item["props"].get("metadata.name") == DEFAULTS
            and isinstance(item.get("metadata"), list)
        ):
            for entry in item["metadata"]:
                if isinstance(entry, dict) and entry.get("subject") == 0:
                    key = entry.get("key")
                    if isinstance(key, str) and key in chosen:  # a list would not hash
                        chosen[key] = _node(entry.get("value"))
    return chosen[SOURCE_KEY], chosen[SINK_KEY]


def _node(value: Any) -> str | None:
    """The node's name in a default.audio.* value, ``{"name": ...}``."""
    name = value.get("name") if isinstance(value, dict) else None
    return name if isinstance(name, str) else None


async def in_place(canceller: Canceller) -> bool:
    """Whether PipeWire's default input and output are ``canceller``'s source and sink, so
    that it cancels the echo of all the robot plays; the log says why not."""
    try:
        source, sink = await defaults(canceller.dump_timeout)
    except ValueError as error:
        log.error(
            "could not ask PipeWire whether its echo canceller is in place (%s), so the "
            "robot streams nothing while it plays",
            error,
        )
        return False
    if source == canceller.source and sink == canceller.sink:
        return True
    log.error(
        "PipeWire's default input and output are not its echo canceller's, so the robot "
        "streams nothing while it plays: tools/pi/audio.sh sets them (tools/pi/README.md)"
    )
    return False
