# SPDX-License-Identifier: MIT
"""Versions of the robot's software, in Semantic Versioning 2.0.0
(https://semver.org/spec/v2.0.0.html, read 2026-12-01): read by its grammar, and
ordered by its precedence (§11), as the cloud link orders them
(platform/protocols/cloud/README.md, Updates and Update required).

SemVer reads a version in ASCII, with no ``v`` and no leading zero. Its numbers compare
as integers of any size: here by their length, then their digits, which orders numbers
without leading zeros as integers, with no conversion and no limit. Build metadata does
not count. ``platform/vectors/versions.json`` holds the cases on which libraries differ.
"""

from __future__ import annotations

import re
from typing import TypeAlias

# What a version's precedence compares: its three numbers, then (1,) for a normal
# version, above (0, identifiers) for a pre-release (§11).
Precedence: TypeAlias = tuple[object, ...]

_DIGITS = frozenset("0123456789")
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_IDENTIFIER = frozenset("0123456789-" + _LETTERS)  # an identifier's characters (§9, §10)

# A Python package's version, as its metadata normalizes it (PEP 440, "Normalization"),
# when SemVer has one for it: three release numbers, an alpha, beta or release candidate,
# and a local version. A development, post or epoch release has none.
_PYTHON = re.compile(
    r"(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)"
    r"(?:(a|b|rc)(0|[1-9][0-9]*))?"
    r"(?:[+]([a-z0-9]+(?:[.][a-z0-9]+)*))?"
)
# PEP 440's pre-release letters, spelled as SemVer's own examples spell them (§9, §11).
_PRE_RELEASES = {"a": "alpha", "b": "beta", "rc": "rc"}


def precedence(text: str) -> Precedence | None:
    """What orders ``text`` among versions, by SemVer's precedence; ``None`` if SemVer
    cannot read it."""
    rest, plus, build = text.partition("+")
    if plus and not all(_identifier(part) for part in build.split(".")):
        return None
    core, minus, pre_release = rest.partition("-")
    numbers = core.split(".")
    if len(numbers) != 3 or not all(_number(number) for number in numbers):
        return None
    major, minor, patch = ((len(number), number) for number in numbers)
    if not minus:
        return major, minor, patch, (1,)
    identifiers = pre_release.split(".")
    if not all(_identifier(part) for part in identifiers):
        return None
    if any(set(part) <= _DIGITS and not _number(part) for part in identifiers):
        return None  # a numeric identifier with a leading zero (§9)
    return major, minor, patch, (0, *(_order(part) for part in identifiers))


def readable(text: str) -> bool:
    """Whether SemVer reads ``text``."""
    return precedence(text) is not None


def newer(version: str, than: str) -> bool:
    """Whether ``version``, which SemVer must read, comes after ``than``. A ``than`` that
    SemVer cannot read comes before every version, as the cloud takes a ``software`` that
    it cannot read as below every lowest (Update required)."""
    after = precedence(version)
    if after is None:
        raise ValueError("not a version that SemVer reads")
    before = precedence(than)
    return before is None or after > before


def from_python(version: str) -> str:
    """The SemVer of a Python package's ``version`` (PEP 440, normalized): ``0.8.0rc1``
    is ``0.8.0-rc.1``, in the same order. A version that SemVer has none for comes back
    unchanged, which SemVer then cannot read."""
    match = _PYTHON.fullmatch(version)
    if match is None:
        return version
    major, minor, patch, letters, number, local = match.groups()
    text = f"{major}.{minor}.{patch}"
    if letters is not None:
        text += f"-{_PRE_RELEASES[letters]}.{number}"
    if local is not None:
        text += f"+{local}"
    return text


def _identifier(part: str) -> bool:
    return bool(part) and set(part) <= _IDENTIFIER


def _number(part: str) -> bool:
    """A numeric identifier: digits, with no leading zero (§2, §9)."""
    return bool(part) and set(part) <= _DIGITS and (part == "0" or part[0] != "0")


def _order(identifier: str) -> tuple[int, int, str] | tuple[int, str]:
    """A pre-release identifier's place: numbers as integers, below the others, which
    compare in ASCII's order (§11)."""
    if set(identifier) <= _DIGITS:
        return 0, len(identifier), identifier
    return 1, identifier
