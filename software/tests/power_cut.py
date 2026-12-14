# SPDX-License-Identifier: MIT
"""A power cut in the middle of a write to a file (docs/decisions/0025-power-loss.md,
decision 9): at each step of the robot's one writer, ``adapters/files/json_file.py``."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import IO, Any

import pytest

# The writer's steps: make its new file, write it, put it on the disk, put it in place.
STEPS = ("make", "write", "sync", "place")


class Cut(Exception):
    """The power went."""


class PowerCut:
    """Cuts the power at ``step`` of a write to ``path``: there, it keeps in ``left`` what
    ``path`` holds, as the disk would once the power is back, and raises ``Cut``."""

    def __init__(self, path: Path, step: str, monkeypatch: pytest.MonkeyPatch) -> None:
        assert step in STEPS, step
        self.path = path
        self.cut = False
        self.left: bytes | None = None
        if step == "make":
            monkeypatch.setattr(tempfile, "mkstemp", self.now)
        elif step == "write":
            fdopen = os.fdopen
            monkeypatch.setattr(os, "fdopen", lambda *a, **k: _Half(self, fdopen(*a, **k)))
        elif step == "sync":
            monkeypatch.setattr(os, "fsync", self.now)
        else:  # a rename over a file, or a link where there is none
            monkeypatch.setattr(os, "replace", self.now)
            monkeypatch.setattr(os, "link", self.now)

    def now(self, *args: object, **kwargs: object) -> None:
        self.cut = True
        self.left = self.path.read_bytes() if self.path.exists() else None
        raise Cut


class _Half:
    """A file opened to be written, which takes half of the first text it is given, and
    then the power goes."""

    def __init__(self, cut: PowerCut, file: IO[Any]) -> None:
        self.power = cut
        self.file = file

    def __enter__(self) -> _Half:
        return self

    def __exit__(self, *exc: object) -> None:
        self.file.close()

    def write(self, text: str) -> int:
        self.file.write(text[: len(text) // 2])
        self.file.flush()
        self.power.now()
        return 0
