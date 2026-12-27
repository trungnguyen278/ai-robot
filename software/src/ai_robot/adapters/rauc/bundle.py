# SPDX-License-Identifier: MIT
"""The bundle that the robot downloads, on its disk
(docs/decisions/0029-download-then-install.md, decisions 1, 2, 4 and 5).

It is a download, not state: this module appends to it as it arrives, the one writer of the
robot's files beside ``json_file``. Its size and SHA-256 say whether it is used."""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path

from ai_robot.adapters.files import json_file
from ai_robot.core.data import read_json
from ai_robot.core.releases import Bundle

log = logging.getLogger(__name__)

FALLOC_FL_KEEP_SIZE = 0x01  # room for a file, its length left as it is (linux/falloc.h)
PIECE = 4 << 20  # bytes read at a time to check the file: what a pause waits for, at most
# A strong entity tag that a request can carry back in If-Match (RFC 9110, 8.8.3 and 13.1.1),
# but for the bytes past ASCII that its etagc also allows, as adapters/https has it.
STRONG_TAG = re.compile(r'"[!#-~]*"')


class BundleFile:
    """The bundle that the robot downloads, or has downloaded, in ``folder``: the file, and
    beside it a record of which bundle it is, with the strong entity tag of the answer that
    began it, by which the robot goes on from it. One bundle at a time.

    Each call reads or writes the disk, and may raise ``OSError``. They are for one thread,
    one after the other (``adapters/rauc/download.py``)."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "bundle.raucb"
        self.record = folder / "bundle.json"
        # Whether its bytes may be of more than one answer: a file of an earlier run's may.
        self.resumed = True

    def held(self, bundle: Bundle) -> tuple[int, str | None]:
        """How many bytes of ``bundle`` the file holds, and the strong entity tag of the
        answer that began it, if that answer gave one."""
        try:
            length = self.path.stat().st_size
            record = read_json(self.record.read_bytes())
        except FileNotFoundError:
            return 0, None
        except ValueError:
            log.warning("%s cannot be read: the download starts again", self.record)
            return 0, None
        version, size, sha256 = bundle
        tag = record.get("tag") if isinstance(record, dict) else None
        if record != {"version": version, "size": size, "sha256": sha256, "tag": tag}:
            return 0, None
        return length, strong(tag)

    def begin(self, bundle: Bundle, tag: str | None) -> None:
        """Start again with an empty file, for ``bundle``, as an answer with the strong
        entity tag ``tag`` begins it. The old file leaves the disk before the record names
        another answer: no cut pairs the bytes of one with the tag of another."""
        self.delete()
        version, size, sha256 = bundle
        record = {"version": version, "size": size, "sha256": sha256, "tag": tag}
        json_file.write(self.record, record)
        with open(self.path, "xb") as file:
            _allocate(file.fileno(), size)
        self.resumed = False

    def resume(self, size: int) -> None:
        """Go on from the end of the file, which is to hold ``size`` bytes."""
        with open(self.path, "r+b") as file:
            _allocate(file.fileno(), size)
        self.resumed = True

    def append(self, data: bytes) -> None:
        """Add ``data`` at the end of the file, which must be there: a file that is gone,
        as after a factory reset, is not made again."""
        with open(self.path, "r+b") as file:
            file.seek(0, os.SEEK_END)
            file.write(data)

    def read(self, take: Callable[[bytes], object], start: int) -> int:
        """Give ``take`` the piece of the file that begins at ``start``: how many bytes it
        has, none at the end of the file."""
        with open(self.path, "rb") as file:
            file.seek(start)
            piece = file.read(PIECE)
        take(piece)
        return len(piece)

    def delete(self) -> None:
        """Delete the file and its record, if there are any, from the disk too."""
        files = [self.path, self.record, *json_file.leftovers(self.record)]
        # The file first: a record alone says nothing.
        if [path for path in files if _deleted(path)]:
            json_file.sync_folder(self.path.parent)


def strong(tag: object) -> str | None:
    """``tag``, if it is a strong entity tag that a request can carry back."""
    return tag if isinstance(tag, str) and STRONG_TAG.fullmatch(tag) else None


def _deleted(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def _allocate(descriptor: int, size: int) -> None:
    """Keep room on the disk for the first ``size`` bytes of a file, whose length stays as it
    is: ``fallocate(2)`` with ``FALLOC_FL_KEEP_SIZE``, which Python does not offer
    (``os.posix_fallocate`` lengthens the file). ``OSError`` if the system cannot, as when
    the disk lacks the room."""
    libc = ctypes.CDLL(None, use_errno=True)
    offset = ctypes.c_long  # off_t, in glibc
    libc.fallocate.argtypes = (ctypes.c_int, ctypes.c_int, offset, offset)
    while libc.fallocate(descriptor, FALLOC_FL_KEEP_SIZE, 0, size) != 0:
        error = ctypes.get_errno()
        if error != errno.EINTR:
            raise OSError(error, os.strerror(error))
