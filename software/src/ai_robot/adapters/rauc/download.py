# SPDX-License-Identifier: MIT
"""The bundles of the robot's updates, downloaded from their publisher over HTTPS
(docs/decisions/0029-download-then-install.md, decisions 1 to 4;
platform/protocols/updates/README.md, Trusting an update)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import aiohttp

from ai_robot.adapters.http import coded, failure, https_get, https_session
from ai_robot.adapters.rauc.bundle import BundleFile, strong
from ai_robot.core.releases import Bundle, Release
from ai_robot.ports.updates import InstallError, InstallFailed, WrongBundle

log = logging.getLogger(__name__)

WHOLE = 100  # percent of a bundle that is whole, and checked
# The part of a bundle that a 206 gives: "bytes <first>-<last>/<complete>", or "*" for a
# complete length that its host does not say (RFC 9110, 14.4). A unit's name has no case
# (14.1), and no size of the protocol has more digits (2^53 - 1, $defs/size).
PART = re.compile(r"bytes ([0-9]{1,16})-[0-9]{1,16}/([0-9]{1,16}|\*)", re.IGNORECASE)

T = TypeVar("T")


class DiskError(Exception):
    """The disk refused what the download asked of it. No ``OSError``, as aiohttp's are."""


class _Other(Exception):
    """A release's address gives another bundle than the release's: ``why``. ``verdict`` is
    what it is once the same is seen twice in a row, or once, if that is ``enough``, while
    the channel's file still names that bundle (ADR-0029, decision 2)."""

    def __init__(self, why: str, verdict: InstallError, *, enough: bool = False) -> None:
        super().__init__(why)
        self.verdict = verdict
        self.enough = enough


@dataclass(frozen=True, slots=True)
class _Doubts:
    """What the robot found wrong, in a row, with the bundle at an address, while its
    channel's file goes on naming it: each ``seen`` once, and the ``verdict`` that awaits
    it; ``replaced`` if the file named another bundle before, whose address was wrong too."""

    bundle: Bundle
    seen: frozenset[InstallError] = frozenset()
    verdict: InstallError | None = None
    replaced: bool = False

    def after(self, other: _Other) -> _Doubts:
        judged = other.enough or other.verdict in self.seen
        return dataclasses.replace(
            self, seen=self.seen | {other.verdict}, verdict=other.verdict if judged else None
        )


class Downloader:
    """Downloads the bundle of a release into ``folder``, one at a time, and goes on from
    what it holds after a cut, a pause or a restart.

    - **Each attempt** asks the release's address again, follows ``redirects`` redirects at
      most, and ends once no byte came for ``stall`` seconds. ``attempts`` in a row that
      take the file no further, ``retry_delay`` seconds apart, fail the download.
    - **A bundle past ``room`` bytes** is refused before any request, and each attempt keeps
      the room for the whole bundle before its first byte.
    - **What it logs** names the version, and the host that it reached, never an address,
      whose query may hold a signature."""

    def __init__(
        self,
        folder: Path,
        *,
        room: int,
        stall: float,
        attempts: int,
        retry_delay: float,
        redirects: int,
    ) -> None:
        self.room = room
        self.stall = stall
        self.attempts = attempts
        self.retry_delay = retry_delay
        self.redirects = redirects
        self._file = BundleFile(folder)
        # One thread for the file: what a pause left under way there ends before what
        # comes next begins, and what had not begun never does.
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bundle")
        self._http: aiohttp.ClientSession | None = None
        # Whether the whole file is its bundle, once checked, until an attempt changes it.
        self._matches: bool | None = None
        self._doubts: _Doubts | None = None

    @property
    def path(self) -> Path:
        """Where the bundle is, once whole."""
        return self._file.path

    async def open(self) -> None:
        self._http = await https_session()

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()
        await asyncio.to_thread(self._worker.shutdown)  # once the disk is left alone

    async def held(self, release: Release) -> int:
        """As ``Updater.held``. A file as long as the bundle that is not the bundle counts
        99: ``download`` says what follows."""
        length, _ = await self._disk(self._file.held, release.bundle)
        if length < release.size:
            return length * WHOLE // release.size
        return WHOLE if await self._check(release) else WHOLE - 1

    async def download(self, release: Release, progress: Callable[[int], None]) -> None:
        """As ``Updater.download``."""
        self._ask(release.bundle)
        try:
            if release.size > self.room:
                log.warning("version %s has a bundle larger than the room for it", release.version)
                raise InstallFailed(InstallError.DOWNLOAD_FAILED)
            try:
                await self._bring(release, progress)
                if not await self._check(release):
                    raise self._mismatch("its SHA-256 is another")
            except _Other as other:
                log.warning(
                    "version %s: another bundle is at its address: %s", release.version, other
                )
                await self._delete()
                # Nothing is awaited from here: a pause comes before the doubt, or after.
                doubts = self._doubts or _Doubts(release.bundle)
                self._doubts = doubts.after(other)
                raise WrongBundle(str(other)) from None
        except DiskError as error:
            log.error("version %s: the disk cannot hold its bundle: %s", release.version, error)
            self._doubts = None
            with contextlib.suppress(DiskError):
                await self._delete()
            raise InstallFailed(InstallError.DOWNLOAD_FAILED) from None
        except InstallFailed:
            self._doubts = None
            raise
        self._doubts = None
        progress(WHOLE)

    async def discard(self) -> None:
        """As ``Updater.discard``."""
        self._doubts = None
        await self._delete()

    def forget(self) -> None:
        """Check the whole file again before it is used again, as after a write from it
        that failed."""
        self._matches = None

    def _ask(self, bundle: Bundle) -> None:
        """``bundle`` is asked for, after the channel's file was read again if its address
        gave another: ``InstallFailed`` if that settles it."""
        doubts = self._doubts
        if doubts is None:
            return
        verdict = doubts.verdict
        if doubts.bundle != bundle:
            # A file that names yet another bundle each time, and an address that holds none
            # of them: the next check begins anew.
            again = doubts.replaced and doubts.seen
            verdict = InstallError.DOWNLOAD_FAILED if again else None
            self._doubts = _Doubts(bundle, replaced=True)
        if verdict is not None:
            self._doubts = None
            raise InstallFailed(verdict)

    async def _bring(self, release: Release, progress: Callable[[int], None]) -> None:
        """Make one attempt after another, until the file is as long as the bundle."""
        length, tag = await self._disk(self._file.held, release.bundle)
        farthest, fruitless = length, 0
        while length < release.size:
            why = await self._attempt(release, length, tag, progress)
            length, tag = await self._disk(self._file.held, release.bundle)
            if length >= release.size:
                return
            log.warning(
                "version %s: %d of %d bytes: %s", release.version, length, release.size, why
            )
            # Further than any before it, not only further: a host from which nothing can go
            # on would otherwise begin again for ever.
            fruitless = 0 if length > farthest else fruitless + 1
            farthest = max(length, farthest)
            if fruitless == self.attempts:
                raise InstallFailed(InstallError.DOWNLOAD_FAILED)
            await asyncio.sleep(self.retry_delay)

    async def _attempt(
        self, release: Release, length: int, tag: str | None, progress: Callable[[int], None]
    ) -> str:
        """Ask the release's address for what follows the file's ``length`` bytes, of the
        bundle that had the strong entity tag ``tag``, or for all of it, and add to the file
        what comes. Why the answer ended."""
        assert self._http is not None, "the downloader is not open"
        size = release.size
        asked = {}
        if length > 0 and tag is not None:
            asked = {"Range": f"bytes={length}-", "If-Match": tag}
        self._matches = None
        try:
            async with (
                asyncio.timeout(self.stall) as stall,
                https_get(self._http, release.url, asked, redirects=self.redirects) as answer,
            ):
                log.info(
                    "version %s: %r answers %d, from byte %d of %d",
                    release.version,
                    answer.url.host,
                    answer.status,
                    length if asked else 0,
                    size,
                )
                if asked and answer.status in (412, 416):
                    # 416: its bundle, whatever its tag, is no longer than what the robot has.
                    raise _Other("it changed", InstallError.DOWNLOAD_FAILED)
                if answer.status == 404:
                    raise InstallFailed(InstallError.DOWNLOAD_FAILED)
                if answer.status != 200 and not (asked and answer.status == 206):
                    return f"its host answered {answer.status}"
                if coded(answer):
                    return "its host gave it in a content coding"
                if answer.status == 206:
                    if not self._follows(answer, length, size, tag):
                        await self._delete()  # or the next attempt would ask the same again
                        return "its host gave another part than the one asked for"
                    await self._aside(stall, self._file.resume, size)
                else:
                    if answer.content_length not in (None, size):
                        raise _Other(
                            "its size is another", InstallError.INVALID_UPDATE, enough=True
                        )
                    given = strong(answer.headers.get("ETag"))
                    await self._aside(stall, self._file.begin, release.bundle, given)
                    length = 0
                async for chunk in answer.content.iter_any():
                    before, length = length, length + len(chunk)
                    if length > size:
                        raise self._mismatch("it is longer")
                    await self._aside(stall, self._file.append, chunk)
                    percent = length * WHOLE // size
                    if percent != before * WHOLE // size and percent < WHOLE:
                        progress(percent)
        except TimeoutError:
            return f"nothing came for {self.stall:g} s"
        except aiohttp.ClientError as error:
            return failure(error)
        return "its host ended the answer"

    async def _aside(
        self, stall: asyncio.Timeout, work: Callable[..., object], *args: object
    ) -> None:
        """``work``, of the file, while no byte is waited for: however long the disk takes,
        the next has ``stall`` seconds to come."""
        stall.reschedule(None)
        await self._disk(work, *args)
        stall.reschedule(asyncio.get_running_loop().time() + self.stall)

    def _follows(
        self, answer: aiohttp.ClientResponse, length: int, size: int, tag: str | None
    ) -> bool:
        """Whether a ``206`` goes on from the file's ``length`` bytes: ``_Other`` if it is
        of another bundle than theirs."""
        part = PART.fullmatch(answer.headers.get("Content-Range", ""))
        if answer.headers.get("ETag", tag) != tag:
            raise _Other("it has another tag", InstallError.DOWNLOAD_FAILED)
        if part is not None and part[2] != "*" and int(part[2]) != size:
            raise _Other("it changed its size", InstallError.DOWNLOAD_FAILED)
        return part is not None and int(part[1]) == length

    def _mismatch(self, why: str) -> _Other:
        """The bundle that came is not the release's. Of more than one answer, it may be the
        robot's own, as after a power cut: it is brought once more, in one."""
        return _Other(why, InstallError.INVALID_UPDATE, enough=not self._file.resumed)

    async def _check(self, release: Release) -> bool:
        """Whether the file, as long as the bundle at least, is the bundle."""
        if self._matches is None:
            digest, start = hashlib.sha256(), 0
            while piece := await self._disk(self._file.read, digest.update, start):
                start += piece
            self._matches = start == release.size and digest.hexdigest() == release.sha256
        return self._matches

    async def _delete(self) -> None:
        await self._disk(self._file.delete)

    async def _disk(self, work: Callable[..., T], *args: object) -> T:
        """``work``, of the file, in its thread: ``DiskError`` if the disk refuses it."""
        try:
            return await asyncio.get_running_loop().run_in_executor(self._worker, work, *args)
        except OSError as error:
            raise DiskError(str(error)) from error
