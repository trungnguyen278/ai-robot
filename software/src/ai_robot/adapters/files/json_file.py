# SPDX-License-Identifier: MIT
"""JSON files written whole or not at all, for the robot's state and keys: the one
writer of its files (docs/decisions/0025-power-loss.md, decision 9).

A file is written in a new file beside it, which only its owner may read from its first
byte (``mkstemp``), put on the disk, then put in its place, so that a power cut leaves
the old file or the new one, never half of one."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any


def read(path: Path) -> Any:
    """The JSON value in ``path``; ``None`` if there is no such file. ``OSError`` or
    ``ValueError`` if it cannot be read."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def write(path: Path, value: Any) -> None:
    """Write ``value`` as JSON to ``path``, over the file there if there is one. It is on
    the disk once this returns, with the folders made for it."""
    _put(path, value, os.replace)


def create(path: Path, value: Any) -> None:
    """Write ``value`` as JSON to ``path``, as ``write`` does, but never over a file:
    ``FileExistsError`` if there is one, which stays as it was. For a key, which nothing
    may replace."""
    _put(path, value, _link)


def leftovers(path: Path) -> list[Path]:
    """The files that writing ``path`` may have left beside it, if the power was cut: a
    new file never put in place, or, after ``create``, a second name of ``path`` itself.
    The robot never reads them; whoever erases ``path`` erases them too. Only files are
    the writer's: a folder or a link with such a name is not."""
    try:
        with os.scandir(path.parent) as entries:
            return sorted(
                Path(entry.path)
                for entry in entries
                if entry.name.startswith(_prefix(path)) and entry.is_file(follow_symlinks=False)
            )
    except (FileNotFoundError, NotADirectoryError):
        return []


def _prefix(path: Path) -> str:
    """How the names of ``path``'s new files begin; ``mkstemp`` ends each with its own."""
    return f".{path.name}."


def _link(name: str, path: Path) -> None:
    """Put the file ``name`` at ``path``, which must not exist: link(2) refuses to, with
    ``EEXIST``, as ``O_EXCL`` does, where a rename would replace it. A cut before the
    unlink leaves ``name`` as a second name of the file (``leftovers``)."""
    os.link(name, path)
    os.unlink(name)


def _put(path: Path, value: Any, place: Callable[[str, Path], None]) -> None:
    changed = _make_folders(path.parent)
    text = json.dumps(value, ensure_ascii=False)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=_prefix(path))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        place(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    for folder in changed:
        sync_folder(folder)


def _make_folders(folder: Path) -> list[Path]:
    """Make ``folder`` and the folders that hold it, as needed, each open to its owner
    only, as the XDG Base Directory Specification asks of a folder made to write a file
    in (0.8, read 2026-12-15). The folders whose entries change: ``folder``, and each one
    that holds a folder made here."""
    changed = [folder]
    while not changed[-1].exists():
        changed.append(changed[-1].parent)
    for made in reversed(changed[:-1]):
        made.mkdir(mode=0o700, exist_ok=True)
    return changed


def sync_folder(folder: Path) -> None:
    """Put the entries of ``folder`` on the disk: a file made, renamed or removed in it is
    not there until the folder is synced too (fsync(2), Linux man-pages 6.19, read
    2026-11-19). Only POSIX systems open a folder to sync it."""
    if os.name != "posix":
        return
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
