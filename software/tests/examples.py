# SPDX-License-Identifier: MIT
"""The specification's examples at the pin, and the tests that replay each: every example is
replayed, or left out with the reason, beside the test that would replay it (as ai-cloud's
tests/examples.py has it)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ai_robot.core.config import platform_dir
from ai_robot.ports.updates import Install, UpdateState

TESTS = Path(__file__).parent


def unaccounted(
    protocol: str, replayed: Mapping[str, str], left_out: Mapping[str, str]
) -> list[str]:
    """What the inventory of ``protocol``'s examples misses: ``replayed`` names the test that
    replays each, as ``<file under tests/>::<function>``, and ``left_out`` why none does."""
    names = {path.name for path in (platform_dir() / protocol / "examples").glob("*.json")}
    named = {*replayed, *left_out}
    wrong = [f"{name}: neither replayed nor left out" for name in sorted(names - named)]
    wrong += [f"{name}: no example" for name in sorted(named - names)]
    wrong += [f"{name}: replayed and left out" for name in sorted(set(replayed) & set(left_out))]
    for name, test in sorted(replayed.items()):
        file, function = test.split("::")
        source = TESTS / file
        defined = re.compile(rf"^(async )?def {re.escape(function)}\(", re.MULTILINE)
        if not source.is_file() or not defined.search(source.read_text(encoding="utf-8")):
            wrong.append(f"{name}: no test {test}")
    return wrong


def filled(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """An example's messages, its notes aside, with the device's reports that a note leaves
    out ("And so on, up to 40"): between two device.changed of an install that stays in its
    state, one for each number skipped, each a percent further."""
    said: list[dict[str, Any]] = []
    for step in steps:
        if "from" not in step:
            continue
        if said:
            said += _skipped(said[-1], step)
        said.append(dict(step))
    return said


def _skipped(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not before["from"] == after["from"] == "device" or "audio" in before or "audio" in after:
        return []  # an audio step tells what the room carries: no message
    first, last = before["message"], after["message"]
    if not first["type"] == last["type"] == "device.changed":
        return []
    begun, ended = first.get("update", {}).get("install"), last.get("update", {}).get("install")
    if begun is None or ended is None or "progress" not in begun or "progress" not in ended:
        return []
    skipped = last["seq"] - first["seq"] - 1
    stays = {**begun, "progress": None} == {**ended, "progress": None}
    if skipped < 1 or not stays or ended["progress"] - begun["progress"] != skipped + 1:
        return []
    return [
        {
            "from": "device",
            "message": {
                **first,
                "seq": first["seq"] + n,
                "update": {
                    **first["update"],
                    "install": {**begun, "progress": begun["progress"] + n},
                },
            },
        }
        for n in range(1, skipped + 1)
    ]


def update_state(update: Mapping[str, Any]) -> UpdateState:
    """A device's ``update``, as an example says it."""
    said = update.get("install")
    install = None
    if said is not None:
        install = Install(
            said["version"],
            said["state"],
            said.get("progress"),
            said.get("error"),
            waiting_for=said.get("waiting_for"),
        )
    return UpdateState(
        update["channel"],
        update["automatic"],
        update.get("available"),
        install,
        tuple(update.get("channels", ())),
        tuple(update.get("defaults", ())),
    )
