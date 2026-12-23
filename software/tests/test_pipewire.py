# SPDX-License-Identifier: MIT
"""PipeWire's echo canceller: the configuration the robot writes for it, and how the robot
finds out whether it is in place, with a pw-dump that stands in for PipeWire's."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from waiting import until, within

from ai_robot.adapters import create_adapter
from ai_robot.adapters.portaudio import pipewire
from ai_robot.adapters.portaudio.audio import PortAudioIn, PortAudioOut
from ai_robot.adapters.portaudio.pipewire import Canceller, configuration, defaults, in_place
from ai_robot.core.config import load_config

SETTINGS: dict[str, Any] = {
    "source": "robot-source",
    "sink": "robot-sink",
    "microphones": "",
    "speaker": "",
    "position": ["MONO"],
    "webrtc": {"noise_suppression": True, "gain_control": False},
    "dump_timeout": 10.0,
}
TIMEOUT = 10.0  # a Python started as pw-dump, however slow the computer
WAIT = 2 * TIMEOUT  # for what waits up to TIMEOUT itself


def modules(text: str) -> Any:
    """The modules that a drop-in loads, read back from its JSON."""
    lines = text.splitlines()
    header = [line for line in lines if line.startswith("#")]
    assert lines[: len(header)] == header  # the comments come first
    body = "\n".join(lines[len(header) :])
    name, _, value = body.partition(" = ")
    assert name == "context.modules"
    return json.loads(value)


def pretend(monkeypatch: pytest.MonkeyPatch, script: str, *arguments: str) -> None:
    """pw-dump runs ``script``, in Python, with ``arguments``."""
    monkeypatch.setattr(pipewire, "DUMP", (sys.executable, "-c", script, *arguments))


def prints(monkeypatch: pytest.MonkeyPatch, objects: Any) -> None:
    """pw-dump prints ``objects``."""
    pretend(monkeypatch, "import sys; print(sys.argv[1])", json.dumps(objects))


def metadata(name: str, *entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": 31,
        "type": "PipeWire:Interface:Metadata",
        "props": {"metadata.name": name},
        "metadata": list(entries),
    }


def default(key: str, node: str, subject: int = 0) -> dict[str, Any]:
    return {"subject": subject, "key": key, "type": "Spa:String:JSON", "value": {"name": node}}


def chosen(source: str, sink: str) -> list[dict[str, Any]]:
    """What pw-dump prints of a PipeWire whose defaults are ``source`` and ``sink``."""
    return [
        {"id": 0, "type": "PipeWire:Interface:Core", "info": {}},
        metadata("settings", {"subject": 0, "key": "clock.rate", "value": 48000}),
        metadata(
            "default",
            default("default.audio.source", source),
            default("default.audio.sink", sink),
            {"subject": 0, "key": "default.configured.audio.sink", "value": {"name": "elsewhere"}},
        ),
    ]


# ---- its settings ----


def test_the_settings_describe_the_canceller() -> None:
    canceller = Canceller.from_settings({**SETTINGS, "speaker": "speakers"})
    assert canceller == Canceller(
        source="robot-source",
        sink="robot-sink",
        microphones="",
        speaker="speakers",
        position=("MONO",),
        webrtc={"noise_suppression": True, "gain_control": False},
        dump_timeout=10.0,
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"echo": 1}, "unknown setting 'echo'"),
        ({"source": ""}, "pipewire.source must name a node"),
        ({"sink": 7}, "pipewire.sink must name a node"),
        ({"sink": "robot-source"}, "must differ"),
        ({"microphones": None}, "pipewire.microphones"),
        ({"speaker": 1}, "pipewire.speaker"),
        ({"position": []}, "pipewire.position"),
        ({"position": ["FL", ""]}, "pipewire.position"),
        ({"position": "MONO"}, "pipewire.position"),
        ({"webrtc": []}, "pipewire.webrtc must be a table"),
        ({"webrtc": {"gain_control": [True]}}, "pipewire.webrtc.gain_control"),
        ({"dump_timeout": 0}, "pipewire.dump_timeout"),
        ({"dump_timeout": -1.0}, "pipewire.dump_timeout"),
        ({"dump_timeout": float("inf")}, "pipewire.dump_timeout"),
        ({"dump_timeout": "5"}, "pipewire.dump_timeout"),
        ({"dump_timeout": True}, "pipewire.dump_timeout"),
    ],
)
def test_the_settings_are_checked(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Canceller.from_settings({**SETTINGS, **change})


@pytest.mark.parametrize("key", list(SETTINGS))
def test_each_setting_is_needed(key: str) -> None:
    settings = {name: value for name, value in SETTINGS.items() if name != key}
    with pytest.raises(ValueError, match=f"pipewire.{key} is missing"):
        Canceller.from_settings(settings)


# ---- its configuration ----


def test_the_configuration_loads_the_echo_cancel_module_with_webrtc() -> None:
    text = configuration(Canceller.from_settings(SETTINGS))
    assert text.endswith("\n")
    assert modules(text) == [
        {
            "name": "libpipewire-module-echo-cancel",
            "args": {
                "library.name": "aec/libspa-aec-webrtc",
                "audio.position": ["MONO"],
                "aec.args": {"webrtc.noise_suppression": True, "webrtc.gain_control": False},
                "capture.props": {},  # WirePlumber chooses the microphones...
                "source.props": {"node.name": "robot-source"},
                "sink.props": {"node.name": "robot-sink"},
                "playback.props": {},  # ...and the speaker
            },
        }
    ]


def test_the_configuration_links_the_canceller_to_the_nodes_named() -> None:
    canceller = Canceller.from_settings({**SETTINGS, "microphones": "array", "speaker": "amp"})
    [module] = modules(configuration(canceller))
    assert module["args"]["capture.props"] == {"target.object": "array"}
    assert module["args"]["playback.props"] == {"target.object": "amp"}


def test_the_pi_profile_has_pipewire_s_canceller(shipped_config: Path) -> None:
    table = load_config("pi", shipped_config)["ports"]["audio_in"]
    audio_in = create_adapter("audio_in", table)
    assert isinstance(audio_in, PortAudioIn) and audio_in.canceller is not None
    [module] = modules(configuration(audio_in.canceller))
    shipped = table["portaudio"]["pipewire"]
    assert module["args"]["source.props"] == {"node.name": shipped["source"]}
    assert module["args"]["sink.props"] == {"node.name": shipped["sink"]}
    speaker = create_adapter("audio_out", load_config("pi", shipped_config)["ports"]["audio_out"])
    assert isinstance(speaker, PortAudioOut) and speaker.device is None  # "default"
    assert not audio_in.cancels_echo_of(speaker)  # until found in place


# ---- whether it is in place ----


def test_the_defaults_are_read_from_wireplumber_s_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    prints(monkeypatch, chosen("robot-source", "robot-sink"))
    assert asyncio.run(within(defaults(TIMEOUT), WAIT)) == ("robot-source", "robot-sink")


@pytest.mark.parametrize(
    "objects",
    [
        [],  # no WirePlumber
        [metadata("default")],  # nothing chosen
        [metadata("route-settings", default("default.audio.source", "robot-source"))],
        [metadata("default", default("default.audio.source", "robot-source", subject=3))],
        [metadata("default", {"subject": 0, "key": "default.audio.source", "value": "x"})],
        [metadata("default", {"subject": 0, "key": "default.audio.source", "value": {}})],
        [metadata("default", {"subject": 0, "key": ["default.audio.source"], "value": {}})],
        [{"type": "PipeWire:Interface:Metadata", "props": None, "metadata": []}],
        [{"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}}],
        ["neither an object", 5],
    ],
)
def test_defaults_not_chosen_are_none(monkeypatch: pytest.MonkeyPatch, objects: Any) -> None:
    prints(monkeypatch, objects)
    assert asyncio.run(within(defaults(TIMEOUT), WAIT)) == (None, None)


def test_pipewire_s_own_pw_dump_is_understood() -> None:
    if shutil.which(pipewire.DUMP[0]) is None:
        pytest.skip("PipeWire's pw-dump is not installed")
    # CI runs PipeWire without WirePlumber, and the robot with it: either may answer.
    source, sink = asyncio.run(within(defaults(TIMEOUT), WAIT))
    assert source is None or isinstance(source, str)
    assert sink is None or isinstance(sink, str)


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("print('Error: failed to connect')", "printed no JSON that the robot reads"),
        ("print('[' * 65 + ']' * 65)", "nests deeper than 64"),  # ai-platform's ADR-0014
        ('print(\'[{"a": 1, "a": 2}]\')', "repeats a name"),
        ("print('{}')", "printed no list"),
        ("import sys; sys.exit(1)", "pw-dump failed"),
    ],
)
def test_a_pw_dump_that_fails_says_so(
    monkeypatch: pytest.MonkeyPatch, script: str, message: str
) -> None:
    pretend(monkeypatch, script)
    with pytest.raises(ValueError, match=message):
        asyncio.run(within(defaults(TIMEOUT), WAIT))


def test_a_missing_pw_dump_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipewire, "DUMP", ("ai-robot-no-such-pw-dump",))
    with pytest.raises(ValueError, match="did not start"):
        asyncio.run(within(defaults(TIMEOUT), WAIT))


def test_a_pw_dump_that_does_not_answer_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    pretend(monkeypatch, "import time; time.sleep(60)")
    with pytest.raises(ValueError, match=r"did not answer within 0\.5 s"):
        asyncio.run(within(defaults(0.5), TIMEOUT))  # long before the 60 s it would sleep


def test_a_cancelled_question_ends_pw_dump(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started = tmp_path / "started"
    pretend(
        monkeypatch,
        "import pathlib, sys, time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)",
        str(started),
    )

    async def main() -> None:
        task = asyncio.create_task(defaults(TIMEOUT))
        await until(started.exists, TIMEOUT)
        task.cancel()
        await asyncio.wait([task], timeout=TIMEOUT)
        assert task.cancelled()

    asyncio.run(main())


def test_the_canceller_is_in_place_when_its_nodes_are_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prints(monkeypatch, chosen("robot-source", "robot-sink"))
    assert asyncio.run(within(in_place(Canceller.from_settings(SETTINGS)), TIMEOUT))


@pytest.mark.parametrize(
    ("source", "sink"), [("microphones", "robot-sink"), ("robot-source", "speakers")]
)
def test_the_canceller_is_out_of_place_unless_both_are(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, source: str, sink: str
) -> None:
    prints(monkeypatch, chosen(source, sink))
    with caplog.at_level(logging.ERROR):
        assert not asyncio.run(within(in_place(Canceller.from_settings(SETTINGS)), TIMEOUT))
    assert "not its echo canceller's" in caplog.text
    for node in (source, sink):  # the log names no value
        assert node not in caplog.text


@pytest.mark.parametrize(
    ("script", "seconds", "message"),
    [
        ("import sys; sys.exit(3)", TIMEOUT, "pw-dump failed"),
        ("import time; time.sleep(60)", 0.5, "did not answer within 0.5 s"),
    ],
)
def test_a_canceller_that_cannot_be_asked_about_is_out_of_place(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    script: str,
    seconds: float,
    message: str,
) -> None:
    pretend(monkeypatch, script)
    canceller = Canceller.from_settings({**SETTINGS, "dump_timeout": seconds})
    with caplog.at_level(logging.ERROR):
        assert not asyncio.run(within(in_place(canceller), WAIT))
    assert message in caplog.text


def test_a_value_too_deep_to_read_leaves_the_canceller_out_of_place(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Any client of PipeWire may set a metadata value, which pw-dump prints as it is
    # (src/tools/pw-dump.c, json_dump_val): one nested deeper than json.loads can read
    # raised RecursionError, which stopped the robot at its start.
    deep = metadata("elsewhere", {"subject": 0, "key": "deep", "value": "DEEP"})
    pretend(
        monkeypatch,
        "import sys; print(sys.argv[1].replace('\"DEEP\"', '[' * 100000 + ']' * 100000))",
        json.dumps([*chosen("robot-source", "robot-sink"), deep]),
    )
    with caplog.at_level(logging.ERROR):
        assert not asyncio.run(within(in_place(Canceller.from_settings(SETTINGS)), WAIT))
    assert "nests deeper than 64" in caplog.text
