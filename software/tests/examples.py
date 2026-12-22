# SPDX-License-Identifier: MIT
"""The specification's examples at the pin, and the tests that replay each: every example is
replayed, or left out with the reason, beside the test that would replay it (as ai-cloud's
tests/examples.py has it)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from ai_robot.core.config import platform_dir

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
