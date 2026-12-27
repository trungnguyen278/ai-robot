# SPDX-License-Identifier: MIT
"""The releases of the robot's software, as an update channel's file lists them: the one
that the file offers the robot, and the one that it installs by itself
(platform/protocols/updates/README.md, Choosing a release and Phased releases).

Every side that reads a channel file chooses alike: the robot, which reports what it is
offered as ``available``, and the cloud, which announces it. ``platform/vectors/
choosing.json`` and ``phasing.json`` hold the cases, which ``tests/test_vectors.py`` runs.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, TypeAlias

from ai_robot.core.config import platform_dir
from ai_robot.core.data import Schema
from ai_robot.core.versions import newer

WHOLE = 100  # a release's phase when its file gives none: every device (Phased releases)
LARGEST_FILE = 4 << 20  # bytes in a channel file at most, the bound included (The channel file)

Bundle: TypeAlias = tuple[str, int, str]  # a release's version, size and SHA-256


@dataclass(frozen=True, slots=True)
class Release:
    """One version of the software, for one ``kind`` and ``model`` of device: its
    bundle's address (``url``), ``size`` in bytes and SHA-256; the lowest software that
    it installs over (``lowest``, the file's ``from``), if any; its release notes, for
    people (``notes``); and its phase, the share of devices, in percent, that install it
    by themselves (``rollout_percent``)."""

    kind: str
    model: str
    version: str
    url: str
    size: int
    sha256: str
    lowest: str | None = None
    notes: str | None = None
    rollout_percent: int = WHOLE

    @property
    def bundle(self) -> Bundle:
        """What tells its bundle from every other: its version, size and SHA-256. The same
        version may get another bundle, as when its publisher signs it again."""
        return self.version, self.size, self.sha256


@dataclass(frozen=True, slots=True)
class ChannelFile:
    """An update channel's file: the ``channel`` that it is, and its ``releases``, in the
    order it lists them; and, of the copy that the robot read, the seconds until that
    copy goes stale (``stale_in``), as its host's ``Cache-Control`` and ``Age`` say
    (RFC 9111, 4.2), or ``None`` when they do not (Reading the file)."""

    channel: str
    releases: tuple[Release, ...]
    stale_in: float | None = None

    def __post_init__(self) -> None:
        if self.stale_in is not None and not 0 <= self.stale_in < math.inf:
            raise ValueError("stale_in: seconds, from 0")


@dataclass(frozen=True, slots=True)
class Reader:
    """The device that reads a channel file: its identifier (``id``, ``""`` while it is
    unknown), the ``channel`` it follows, its ``kind`` and ``model``, as its ``hello``
    names them, and its ``software``."""

    id: str
    channel: str
    kind: str
    model: str
    software: str


@cache
def schema() -> Schema:
    """``$defs/from_publisher`` of the update channels' schema, which a channel file
    passes before the robot reads it (Reading the file)."""
    path = platform_dir() / "updates" / "schema.json"
    root = json.loads(path.read_text(encoding="utf-8"))
    return Schema.definitions("platform/protocols/updates/schema.json", root, ["from_publisher"])[
        "from_publisher"
    ]


def checked(data: Any, channel: str) -> ChannelFile:
    """The file of ``channel`` that ``data`` holds, read from JSON by ``read_json``.
    ``ValueError`` if the schema refuses it, naming where and the rule, never a value,
    or if it is another channel's file."""
    problem = schema().problem(data)
    if problem is not None:
        raise ValueError(f"the channel file breaks its schema: {problem}")
    if data["channel"] != channel:
        raise ValueError("the channel file is another channel's")
    return channel_file(data)


def channel_file(data: Mapping[str, Any]) -> ChannelFile:
    """The channel file that ``data`` holds, once ``$defs/from_publisher`` of the update
    channels' schema has passed it. Fields that it does not know, it ignores (REL-5)."""
    releases = tuple(
        Release(
            kind=release["kind"],
            model=release["model"],
            version=release["version"],
            url=release["url"],
            size=int(release["size"]),  # JSON may write a whole number as 1.0 or 1e3
            sha256=release["sha256"],
            lowest=release.get("from"),
            notes=release.get("notes"),
            rollout_percent=release.get("rollout_percent", WHOLE),
        )
        for release in data["releases"]
    )
    return ChannelFile(data["channel"], releases)


def passes(release: Release, reader: Reader) -> bool:
    """Whether ``release`` is one that ``reader`` could install next: for its kind and
    model, compared as written, above its software by SemVer's precedence, and whose
    ``from``, if any, its software meets. A software that SemVer cannot read is below
    every version, so only a release without ``from`` installs over it."""
    return (
        (release.kind, release.model) == (reader.kind, reader.model)
        and newer(release.version, reader.software)
        and (release.lowest is None or not newer(release.lowest, reader.software))
    )


def choose(
    file: ChannelFile, reader: Reader, *, phased: bool, above: str | None = None
) -> Release | None:
    """Of the releases in ``file`` that pass for ``reader``, the highest, and of those
    of the same precedence, the first listed; ``None`` when none passes, or when the
    file is of another channel than the reader's.

    - ``phased``: only a release whose phase takes the reader in, as for what it installs
      by itself. Otherwise, whatever its phase: what the file offers it, which it
      reports as ``available``, and the cloud announces.
    - ``above``: only a version above that one, by SemVer's precedence."""
    if file.channel != reader.channel:
        return None
    best: Release | None = None
    for release in file.releases:
        if (
            passes(release, reader)
            and (not phased or within_phase(release, reader.id))
            and (above is None or newer(release.version, above))
            and (best is None or newer(release.version, best.version))
        ):
            best = release
    return best


def within_phase(release: Release, device: str) -> bool:
    """Whether the phase of ``release`` takes in the device ``device``: its bucket is
    below ``rollout_percent``. A device whose identifier is not known yet is in a whole
    phase only."""
    if release.rollout_percent >= WHOLE:
        return True
    return bool(device) and bucket(device, release.version) < release.rollout_percent


def bucket(device: str, version: str) -> int:
    """The device's bucket for ``version``, from 0 to 99: the first 4 bytes of the
    SHA-256 of ``<its identifier, in lower case>:<version, as written>``, in UTF-8, read
    as an unsigned big-endian integer, modulo 100 (Phased releases)."""
    digest = hashlib.sha256(f"{device.lower()}:{version}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100
