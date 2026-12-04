# SPDX-License-Identifier: MIT
"""ai-platform's test vectors (``platform/vectors/``, whose README says how to run them):
texts that every side's JSON reader takes or refuses alike, messages that every side's
schema check finds valid or invalid alike, and versions that every side orders alike, each
within its file's ``seconds``."""

from __future__ import annotations

import itertools
import json
import re
import time
from collections import defaultdict
from functools import cache
from typing import Any

import pytest

from ai_robot.core import releases
from ai_robot.core.config import platform_dir
from ai_robot.core.data import Schema, read_json
from ai_robot.core.versions import newer, precedence


def _file(name: str) -> dict[str, Any]:
    path = platform_dir().parent / "vectors" / f"{name}.json"
    content = json.loads(path.read_text(encoding="utf-8"))
    assert content["vectors"], path
    return content


READING = _file("reading")
VALIDATING = _file("validating")
VERSIONS = _file("versions")


def _bytes(vector: dict[str, Any]) -> bytes:
    """A vector's text: its ``hex``, or its ``text`` or ``parts`` in UTF-8."""
    if "hex" in vector:
        return bytes.fromhex(vector["hex"])
    if "text" in vector:
        return vector["text"].encode()
    return "".join(
        part["text"] * part.get("times", 1)
        if "text" in part
        else "".join(f"{part['before']}{n}{part['after']}" for n in range(part["times"]))
        for part in vector["parts"]
    ).encode()


def _answer(vector: dict[str, Any]) -> tuple[str, Any]:
    """How ``read_json`` answers a vector, given its bytes as a WebSocket text frame or a
    Bluetooth message brings them, and what it read; within the file's time."""
    data = _bytes(vector)
    started = time.perf_counter()
    answer, value = "read", None
    try:
        value = read_json(data)
    except ValueError:
        answer = "refused"
    assert time.perf_counter() - started <= READING["seconds"], vector["id"]
    return answer, value


def _ids(content: dict[str, Any]) -> list[Any]:
    return [pytest.param(vector, id=vector["id"]) for vector in content["vectors"]]


@pytest.mark.parametrize("vector", _ids(READING))
def test_each_text_is_read_as_every_side_reads_it(vector: dict[str, Any]) -> None:
    """``read`` and ``refused`` are ADR-0014's answers; ``either``, a receiver's choice. A
    vector's ``depth`` is past 64, as deep as the robot reads (``JSON_DEPTH``), so it keeps
    its result here."""
    answer, value = _answer(vector)
    if vector["result"] == "either":
        return
    assert answer == vector["result"]
    if answer == "read":
        # What the platform's standard parser returns, number types included.
        expected = json.loads(_bytes(vector).decode())
        assert json.dumps(value) == json.dumps(expected)


def test_each_group_of_texts_is_answered_alike() -> None:
    """A receiver may refuse a number past a double, for one, but in every spelling or none."""
    groups: dict[str, set[str]] = defaultdict(set)
    for vector in READING["vectors"]:
        if "group" in vector:
            groups[vector["group"]].add(_answer(vector)[0])
    assert groups
    for group, answers in groups.items():
        assert len(answers) == 1, group


@cache
def _schema(protocol: str, definition: str) -> Schema:
    """``definition`` of ``protocol``'s schema, checked as the robot checks what it
    receives: through ``Schema``, the one validator that it uses for every protocol."""
    name = f"platform/protocols/{protocol}/schema.json"
    schema = json.loads((platform_dir() / protocol / "schema.json").read_text(encoding="utf-8"))
    return Schema(name, {**schema, "$ref": f"#/$defs/{definition}"})


@pytest.mark.parametrize("vector", _ids(VALIDATING))
def test_each_message_is_checked_as_every_side_checks_it(vector: dict[str, Any]) -> None:
    schema = _schema(vector["protocol"], vector["definition"])
    data = _bytes(vector)
    started = time.perf_counter()
    problem = schema.problem(read_json(data))
    assert time.perf_counter() - started <= VALIDATING["seconds"]
    assert (problem is None) == (vector["result"] == "valid"), problem
    if "keyword" in vector:
        # The rule that the problem names is the only one the message breaks.
        assert problem is not None and _keyword(problem) == vector["keyword"], problem


def test_some_messages_name_the_keyword_they_break() -> None:
    """Else a check of the keywords above would pass without a vector to run it."""
    assert any("keyword" in vector for vector in VALIDATING["vectors"])


@pytest.mark.parametrize("vector", _ids(VERSIONS))
def test_each_version_is_ordered_as_every_side_orders_it(vector: dict[str, Any]) -> None:
    versions = vector["versions"]
    started = time.perf_counter()
    keys = [precedence(version) for version in versions]
    if vector["result"] == "unreadable":
        assert keys == [None] * len(versions)
        assert all(newer("0.0.0-0", than=version) for version in versions)  # below the lowest
    else:
        assert None not in keys
        pairs = list(itertools.pairwise(versions))
        if vector["result"] == "ascending":
            assert all(newer(after, than=before) for before, after in pairs)
            assert not any(newer(before, than=after) for before, after in pairs)
        else:
            assert vector["result"] == "equal"
            assert len(set(keys)) == 1
            assert not any(newer(a, than=b) or newer(b, than=a) for a, b in pairs)
    assert time.perf_counter() - started <= VERSIONS["seconds"]


@pytest.mark.parametrize("vector", _ids(VERSIONS))
def test_the_link_takes_exactly_the_versions_that_semver_reads(vector: dict[str, Any]) -> None:
    """The cloud link's ``$defs/semver`` (the robot validates no other protocol of
    ``protocols``)."""
    assert "cloud" in VERSIONS["protocols"]
    schema = _schema("cloud", "semver")
    for version in vector["versions"]:
        started = time.perf_counter()
        assert (schema.problem(version) is None) == (precedence(version) is not None), version
        assert time.perf_counter() - started <= VERSIONS["seconds"]


def _keyword(problem: str) -> str | None:
    """The schema's keyword whose rule ``problem`` names, as ``core/data.py``'s ``Schema``
    words it: after where, if anywhere, ``'name' is a required property``, ``must be of
    type ...`` or ``breaks <keyword> <its value>``; ``None`` for a schema that is false."""
    rule = _RULE.fullmatch(problem)
    assert rule is not None, problem
    if rule["required"]:
        return "required"
    if rule["type"]:
        return "type"
    return rule["keyword"]


_RULE = re.compile(
    r"(?:.*?: )?(?:(?P<required>'.*' is a required property)|(?P<type>must be of type .+)"
    r"|breaks (?P<keyword>[a-zA-Z]+) .+|is not allowed)",
    re.DOTALL,
)


CHOOSING = _file("choosing")
PHASING = _file("phasing")


@pytest.mark.parametrize("vector", _ids(CHOOSING))
def test_each_channel_file_offers_what_every_side_chooses(vector: dict[str, Any]) -> None:
    """``offers`` is what the robot reports as ``available``; ``installs``, what it
    installs by itself, of the releases whose phase takes it in."""
    assert _schema("updates", "from_publisher").problem(vector["file"]) is None
    device = vector["device"]
    reader = releases.Reader(
        device["id"], device["channel"], device["kind"], device["model"], device["software"]
    )
    started = time.perf_counter()
    file = releases.channel_file(vector["file"])
    offered = releases.choose(file, reader, phased=False)
    installs = releases.choose(file, reader, phased=True)
    assert time.perf_counter() - started <= CHOOSING["seconds"]
    assert (offered and offered.version) == vector["offers"]
    assert (installs and installs.version) == vector["installs"]


@pytest.mark.parametrize("vector", _ids(PHASING))
def test_each_device_falls_in_the_bucket_every_side_computes(vector: dict[str, Any]) -> None:
    started = time.perf_counter()
    bucket = releases.bucket(vector["device_id"], vector["version"])
    assert time.perf_counter() - started <= PHASING["seconds"]
    prefix = int(vector["prefix"], 16)
    assert prefix % 100 == vector["bucket"] == bucket
