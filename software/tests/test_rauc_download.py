# SPDX-License-Identifier: MIT
"""The bundles of the robot's updates, downloaded over HTTPS (adapters/rauc/download.py)
from a publisher on this computer, into a file on the disk (adapters/rauc/bundle.py)
(docs/decisions/0029-download-then-install.md, decisions 1, 2, 4 and 5)."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import gzip
import hashlib
import json
import logging
import random
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from fake_publisher import HOST, Answer, Authority, FakePublisher
from logs import of_the_test
from waiting import until, within

from ai_robot.adapters.files import json_file
from ai_robot.adapters.rauc import bundle
from ai_robot.adapters.rauc.bundle import BundleFile
from ai_robot.adapters.rauc.download import DiskError, Downloader
from ai_robot.core.releases import Release
from ai_robot.ports.updates import InstallError, InstallFailed, WrongBundle

if sys.platform != "linux":
    pytest.skip("the download keeps its room with Linux's fallocate(2)", allow_module_level=True)

TIMEOUT = 10.0  # seconds that anything here may take, far above what it needs
PATH = "/v1/robot-0.9.0.raucb"
SECRET = "sig=not-for-a-log"  # in the query of a signed link
DATA = random.Random(5).randbytes(300_001)
OTHER = random.Random(6).randbytes(300_001)  # another bundle, as long
FAILED, INVALID = InstallError.DOWNLOAD_FAILED, InstallError.INVALID_UPDATE


@pytest.fixture
def authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Authority:
    """The one certificate authority that the robot trusts."""
    made = Authority(tmp_path)
    made.trust(monkeypatch)
    return made


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Where the robot keeps its download: a folder that it makes."""
    return tmp_path / "state" / "update"


@pytest.fixture(autouse=True)
def quiet(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No log of a download gives an address, or a link's signature."""
    with caplog.at_level(logging.DEBUG, logger="ai_robot"):
        yield
    assert not [line for line in of_the_test(caplog) if PATH in line or SECRET in line]


class Host:
    """A file at an address, as a host of files gives it (RFC 9110, 13.1.1, 14.2 and 14.4):
    ``data`` whole, with its entity tag ``tag``, or the part asked for, and ``412`` to a
    request for another tag. ``cuts`` are how long the robot's file in ``folder`` is when it
    drops each of its first answers."""

    def __init__(
        self, folder: Path, data: bytes = DATA, *cuts: int, tag: str | None = '"1"'
    ) -> None:
        self.file = folder / "bundle.raucb"
        self.data = data
        self.tag = tag
        self.cuts = list(cuts)

    async def __call__(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("If-Match", self.tag) != self.tag:
            return web.Response(status=412)
        response = web.StreamResponse()
        if self.tag is not None:
            response.headers["ETag"] = self.tag
        start, whole = 0, len(self.data)
        if (part := request.headers.get("Range")) is not None:
            start = int(part.removeprefix("bytes=").removesuffix("-"))
            response.set_status(206)
            response.headers["Content-Range"] = f"bytes {start}-{whole - 1}/{whole}"
        response.content_length = whole - start
        await response.prepare(request)
        if self.cuts:
            cut = self.cuts.pop(0)
            await response.write(self.data[start:cut])
            await until(lambda: length(self.file) == cut, TIMEOUT)
            assert request.transport is not None
            request.transport.abort()
        else:
            await response.write(self.data[start:])
        return response


def length(path: Path) -> int:
    """How long the file at ``path`` is, or -1 if there is none."""
    return path.stat().st_size if path.exists() else -1


def says(content: bytes = b"", status: int = 200, **headers: str) -> Answer:
    """An answer of ``content``; a header's name has ``_`` for each ``-``."""
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return lambda _: web.Response(body=content, status=status, headers=named)


def chunks(content: bytes) -> Answer:
    """An answer of ``content`` that does not say how long it is."""

    async def answer(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(content)
        return response

    return answer


def stops(content: bytes = b"", status: int = 200, **headers: str) -> Answer:
    """An answer that says the length of ``DATA``, gives ``content``, then nothing more."""
    named = {"ETag": '"1"'} | {name.replace("_", "-"): said for name, said in headers.items()}

    async def answer(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(status=status, headers=named)
        response.content_length = len(DATA)
        await response.prepare(request)
        await response.write(content)
        await asyncio.Event().wait()
        return response

    return answer


def one_by_one(*answers: Answer) -> Answer:
    """Each of ``answers``, one request after the other, then ``404``."""
    left = list(answers)
    return lambda request: left.pop(0)(request) if left else web.Response(status=404)


def release(url: str, data: bytes = DATA, version: str = "0.9.0", **fields: Any) -> Release:
    """The release that a channel's file lists for the bundle ``data``."""
    said = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest(), **fields}
    return Release("robot", "concept-v0", version, url, **said)


@contextlib.asynccontextmanager
async def opened(folder: Path, **settings: Any) -> AsyncIterator[Downloader]:
    fields = {"room": 1 << 20, "stall": TIMEOUT, "attempts": 3, "retry_delay": 0.01, "redirects": 2}
    downloads = Downloader(folder, **{**fields, **settings})
    await downloads.open()
    try:
        yield downloads
    finally:
        await within(downloads.close(), TIMEOUT)


@contextlib.asynccontextmanager
async def published(
    authority: Authority, folder: Path, answer: Answer, **settings: Any
) -> AsyncIterator[tuple[FakePublisher, Downloader, Release]]:
    """A publisher that gives ``answer`` for a release's bundle, and the robot's downloader."""
    async with FakePublisher(authority.server()) as host, opened(folder, **settings) as downloads:
        host.answers[PATH] = answer
        yield host, downloads, release(host.url + PATH)


async def got(downloads: Downloader, of: Release) -> list[int]:
    """What the download of ``of``, which goes well, tells of how much it holds."""
    told: list[int] = []
    await within(downloads.download(of, told.append), TIMEOUT)
    return told


async def fails(downloads: Downloader, of: Release) -> InstallError:
    """The error that the download of ``of`` ends with."""
    with pytest.raises(InstallFailed) as raised:
        await got(downloads, of)
    return raised.value.error


async def wrong(downloads: Downloader, of: Release) -> None:
    """Another bundle than ``of``'s is at its address: nothing is held any more."""
    with pytest.raises(WrongBundle):
        await got(downloads, of)
    assert await downloads.held(of) == 0
    assert files(downloads) == []


def files(downloads: Downloader) -> list[str]:
    """The files in the downloader's folder."""
    folder = downloads.path.parent
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def parts(host: FakePublisher) -> list[tuple[str | None, str | None]]:
    """What each request asked for: its range, of the bundle with which tag."""
    return [(asked.get("Range"), asked.get("If-Match")) for _, asked in host.requests]


# ---- a download, and how it goes on ----


def test_a_bundle_is_downloaded_whole_and_checked(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (host, downloads, wanted):
            assert await downloads.held(wanted) == 0
            told = await got(downloads, wanted)
            assert told == sorted(set(told)) and told[-1] == 100
            assert downloads.path.read_bytes() == DATA
            assert await downloads.held(wanted) == 100
            assert parts(host) == [(None, None)]
            # Whole already, it is not asked for again.
            assert await got(downloads, wanted) == [100]
            assert len(host.requests) == 1

    asyncio.run(main())


def test_the_progress_is_told_at_each_percent(authority: Authority, folder: Path) -> None:
    data = DATA[:150]  # some bytes make no new percent

    async def main() -> None:
        async def drips(request: web.Request) -> web.StreamResponse:
            response = web.StreamResponse()
            response.content_length = len(data)
            await response.prepare(request)
            for n in range(1, len(data) + 1):
                await response.write(data[n - 1 : n])
                while length(downloads.path) != n:
                    await asyncio.sleep(0)
            return response

        async with published(authority, folder, drips) as (host, downloads, _):
            told = await got(downloads, release(host.url + PATH, data))
            assert told == list(range(1, 101))

    asyncio.run(main())


def test_a_bundle_is_checked_whatever_came_before_it(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (host, downloads, of):
            await got(downloads, of)
            assert await downloads.held(of) == 100
            await wrong(downloads, release(host.url + PATH, OTHER, "0.9.1"))

    asyncio.run(main())


def test_a_request_says_nothing_of_the_robot(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder, DATA, 1000)) as (host, downloads, of):
            await got(downloads, of)
            for _, headers in host.requests:
                assert set(headers) <= {"Host", "Accept", "Accept-Encoding", "Range", "If-Match"}
                assert headers["Accept-Encoding"] == "identity"

    asyncio.run(main())


def test_each_attempt_asks_the_releases_address_and_goes_on_from_the_file(
    authority: Authority, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (host, downloads, of):
            links = [f"/signed/{n}" for n in (1, 2, 3)]
            host.answers[PATH] = one_by_one(
                *(says(status=302, Location=f"{link}?{SECRET}") for link in links)
            )
            file = Host(folder, DATA, 1000, 250_000)
            host.answers |= dict.fromkeys(links, file)
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert [path for path, _ in host.requests] == [
                step for link in links for step in (PATH, link)
            ]
            assert parts(host)[1::2] == [
                (None, None),
                ("bytes=1000-", '"1"'),
                ("bytes=250000-", '"1"'),
            ]
            assert any("0 of 300001" in text for text in caplog.messages)
            assert any("250000 of 300001" in text for text in caplog.messages)

    asyncio.run(main())


def test_the_host_that_an_attempt_reaches_is_logged_and_no_address(
    authority: Authority, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with (
            FakePublisher(authority.server("localhost")) as signed,
            published(authority, folder, Host(folder)) as (host, downloads, of),
        ):
            link = f"{signed.url.replace(HOST, 'localhost')}{PATH}?{SECRET}"
            signed.answers[PATH] = Host(folder)
            host.answers[PATH] = says(status=302, Location=link)
            await got(downloads, of)
            assert "version 0.9.0: 'localhost' answers 200, from byte 0 of 300001" in (
                caplog.messages
            )

    asyncio.run(main())


def test_a_pause_keeps_what_came_and_another_run_goes_on_from_it(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        async with published(authority, folder, stops(DATA[:150_000])) as (host, downloads, of):
            download = asyncio.create_task(downloads.download(of, lambda _: None))
            await until(lambda: length(downloads.path) == 150_000, TIMEOUT)
            download.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(download, TIMEOUT)
            assert await downloads.held(of) == 49  # rounded down
            host.answers[PATH] = Host(folder)
            async with opened(folder) as later:
                assert await later.held(of) == 49
                told = await got(later, of)
                assert told == sorted(set(told)) and told[0] >= 50 and told[-1] == 100
                assert later.path.read_bytes() == DATA
            assert parts(host)[-1] == ("bytes=150000-", '"1"')

    asyncio.run(main())


@pytest.mark.parametrize("tag", [None, 'W/"1"', '"\u00e9"', '"a b"', "1", '"1", "2"'])
def test_without_a_strong_tag_to_name_an_attempt_starts_again(
    authority: Authority, folder: Path, tag: str | None
) -> None:
    async def main() -> None:
        file = Host(folder, DATA, 1000, 200_000, tag=tag)
        async with published(authority, folder, file) as (host, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host) == [(None, None)] * 3

    asyncio.run(main())


def test_a_tag_that_is_no_text_is_no_tag(authority: Authority, folder: Path) -> None:
    head = b'HTTP/1.1 200 OK\r\nETag: "\xff"\r\nContent-Length: %d\r\n\r\n' % len(DATA)

    async def raw(request: web.Request) -> web.StreamResponse:
        assert request.transport is not None
        request.transport.write(head + DATA[:1000])
        await until(lambda: length(folder / "bundle.raucb") == 1000, TIMEOUT)
        request.transport.abort()
        return web.Response()

    async def main() -> None:
        async with published(authority, folder, one_by_one(raw, Host(folder))) as run:
            host, downloads, of = run
            await got(downloads, of)
            assert parts(host) == [(None, None)] * 2

    asyncio.run(main())


def test_a_host_that_ignores_the_range_begins_the_file_again(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        whole = says(DATA, ETag='"2"')
        cut = Host(folder, DATA, 1000)
        async with published(authority, folder, one_by_one(cut, whole)) as (host, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host) == [(None, None), ("bytes=1000-", '"1"')]

    asyncio.run(main())


def test_a_file_begun_again_goes_on_by_the_tag_of_the_answer_that_began_it(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        first, second = Host(folder, DATA, 1000), Host(folder, DATA, 2000, tag='"2"')

        def again(request: web.Request) -> Any:  # it ignores the range
            return second(request.clone(headers={}))

        answers = one_by_one(first, again, second)
        async with published(authority, folder, answers) as (host, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host)[1:] == [("bytes=1000-", '"1"'), ("bytes=2000-", '"2"')]

    asyncio.run(main())


@pytest.mark.parametrize(
    "part",
    [
        "bytes 0-300000/300001",  # another beginning
        "bytes 1001-300000/300001",
        "bytes 1000-300000",  # no complete length
        "bytes=1000-300000/300001",
        "items 1000-300000/300001",
        "bytes */300001",
        "bytes 1000-300000/300001, bytes 0-0/1",
        "",
    ],
)
def test_a_part_that_does_not_follow_the_file_begins_it_again(
    authority: Authority, folder: Path, part: str
) -> None:
    async def main() -> None:
        other = says(DATA[1000:], status=206, ETag='"1"', Content_Range=part)
        answers = one_by_one(Host(folder, DATA, 1000), other, Host(folder))
        async with published(authority, folder, answers) as (host, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host) == [(None, None), ("bytes=1000-", '"1"'), (None, None)]

    asyncio.run(main())


@pytest.mark.parametrize("part", ["bytes 1000-300000/*", "Bytes 1000-300000/300001"])
def test_a_part_that_follows_the_file_may_leave_its_tag_and_length_out(
    authority: Authority, folder: Path, part: str
) -> None:
    async def main() -> None:
        rest = says(DATA[1000:], status=206, Content_Range=part)
        answers = one_by_one(Host(folder, DATA, 1000), rest)
        async with published(authority, folder, answers) as (_, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA

    asyncio.run(main())


# ---- what fails it ----


@pytest.mark.parametrize(
    ("answer", "asks"),  # and the requests that each attempt makes
    [
        (says(status=500), 1),
        (says(status=403), 1),
        (says(DATA, status=206, Content_Range="bytes 0-300000/300001"), 1),  # no part was asked for
        (says(status=412), 1),  # nor a condition set
        (says(status=416), 1),
        (says(gzip.compress(DATA), Content_Encoding="gzip"), 1),
        (says(status=302, Location="http://127.0.0.1/"), 1),
        (says(status=302, Location=PATH), 2),  # for ever
        (says(status=302), 1),  # to nowhere
    ],
)
def test_attempts_that_bring_nothing_fail_the_download_after_so_many(
    authority: Authority, folder: Path, answer: Answer, asks: int
) -> None:
    async def main() -> None:
        settings = {"attempts": 4, "redirects": 1}
        async with published(authority, folder, answer, **settings) as (host, downloads, of):
            assert await fails(downloads, of) is FAILED
            assert len(host.requests) == 4 * asks
            assert host.plain == [] and files(downloads) == []

    asyncio.run(main())


def test_attempts_are_a_delay_apart(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        settings = {"attempts": 3, "retry_delay": 0.2}
        async with published(authority, folder, says(status=500), **settings) as (_, downloads, of):
            began = time.monotonic()
            assert await fails(downloads, of) is FAILED
            assert time.monotonic() - began > 0.2  # half of the two delays between three

    asyncio.run(main())


def test_a_download_that_fails_keeps_what_it_holds(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        busy = says(status=503)
        answers = one_by_one(Host(folder, DATA, 150_000), busy, busy, busy, Host(folder))
        async with published(authority, folder, answers) as (host, downloads, of):
            assert await fails(downloads, of) is FAILED  # at the third that brings nothing
            assert len(host.requests) == 4
            assert await downloads.held(of) == 49
            await got(downloads, of)
            assert parts(host)[-1] == ("bytes=150000-", '"1"')
            assert downloads.path.read_bytes() == DATA

    asyncio.run(main())


def test_an_attempt_that_brings_more_starts_the_count_again(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        file, busy = Host(folder, DATA, 1000, 2000), says(status=503)
        answers = one_by_one(busy, busy, file, busy, busy, file, busy, busy, file)
        async with published(authority, folder, answers) as (_, downloads, of):
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA

    asyncio.run(main())


def test_attempts_that_bring_no_more_than_before_are_counted(
    authority: Authority, folder: Path
) -> None:
    """A host from which nothing can go on, and which never gives the whole."""

    async def main() -> None:
        file = Host(folder, DATA, 1000, 900, 1000, 800, 1000, 700, tag=None)
        async with published(authority, folder, file) as (host, downloads, of):
            assert await fails(downloads, of) is FAILED
            assert len(host.requests) == 4  # the first went further than none

    asyncio.run(main())


def test_a_bundle_that_is_gone_fails_at_once_and_keeps_the_file(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        answers = one_by_one(Host(folder, DATA, 150_000))  # then 404
        async with published(authority, folder, answers) as (host, downloads, of):
            assert await fails(downloads, of) is FAILED
            assert len(host.requests) == 2
            assert await downloads.held(of) == 49

    asyncio.run(main())


def test_a_host_that_goes_silent_ends_the_attempt(authority: Authority, folder: Path) -> None:
    async def silent(request: web.Request) -> web.StreamResponse:
        await asyncio.Event().wait()
        return web.Response()

    async def main() -> None:
        answers = one_by_one(silent, stops(DATA[:1000]), Host(folder))
        async with published(authority, folder, answers, stall=0.3) as (host, downloads, of):
            await got(downloads, of)
            assert parts(host) == [(None, None), (None, None), ("bytes=1000-", '"1"')]

    asyncio.run(main())


def test_a_slow_host_or_disk_is_no_silence(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def drips(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"ETag": '"1"'})
        response.content_length = len(DATA)
        await response.prepare(request)
        for start in range(0, len(DATA), 50_000):
            await asyncio.sleep(0.2)
            await response.write(DATA[start : start + 50_000])
        return response

    def slowly(work: Callable[..., None]) -> Callable[..., None]:
        def slow(self: BundleFile, *args: Any) -> None:
            time.sleep(0.9 if slow_once else 0.0)
            slow_once.clear()
            work(self, *args)

        slow_once = [True]
        return slow

    for name in ("begin", "append"):
        monkeypatch.setattr(BundleFile, name, slowly(getattr(BundleFile, name)))

    async def main() -> None:
        async with published(authority, folder, drips, stall=0.8) as (host, downloads, of):
            await got(downloads, of)
            assert len(host.requests) == 1

    asyncio.run(main())


def test_a_bundle_past_the_room_fails_before_any_request(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        room = len(DATA)
        async with published(authority, folder, Host(folder), room=room) as (host, downloads, of):
            more = release(of.url, size=room + 1)
            assert await fails(downloads, more) is FAILED
            assert host.requests == []
            await got(downloads, of)

    asyncio.run(main())


def test_each_attempt_keeps_the_whole_bundles_room_before_its_first_byte(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[tuple[int, int]] = []
    allocate, append = bundle._allocate, BundleFile.append

    def allocated(descriptor: int, size: int) -> None:
        allocate(descriptor, size)
        kept.append((size, 0))

    def appended(self: BundleFile, data: bytes) -> None:
        room = self.path.stat().st_blocks * 512  # blocks of 512 bytes, on Linux (stat(2))
        assert room >= len(DATA)
        assert length(self.path) == kept[-1][1]  # the file is no longer than what came
        append(self, data)
        kept.append((room, length(self.path)))

    monkeypatch.setattr(bundle, "_allocate", allocated)
    monkeypatch.setattr(BundleFile, "append", appended)

    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (_, downloads, of):
            await got(downloads, of)

    asyncio.run(main())
    assert kept[0] == (len(DATA), 0)


@pytest.mark.parametrize("attempt", [1, 2])
def test_a_disk_without_the_room_deletes_the_file_and_fails(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    left = [None] * (attempt - 1)

    def allocate(_: int, size: int) -> None:
        assert size == len(DATA)
        if not left:
            raise OSError(errno.ENOSPC, "No space left on device")
        left.pop()

    monkeypatch.setattr(bundle, "_allocate", allocate)

    async def main() -> None:
        file = Host(folder, DATA, 1000)
        async with published(authority, folder, file) as (host, downloads, of):
            assert await fails(downloads, of) is FAILED
            assert len(host.requests) == attempt
            assert files(downloads) == []

    asyncio.run(main())


def test_the_disks_room_is_asked_again_after_an_interruption(tmp_path: Path) -> None:
    """``fallocate`` may be interrupted by a signal (``EINTR``), and is refused for a file
    that is not open to be written."""
    path = tmp_path / "file"
    path.write_bytes(b"12345")
    with path.open("r+b") as file:
        bundle._allocate(file.fileno(), 100_000)
        assert length(path) == 5 and path.stat().st_blocks * 512 >= 100_000
    with path.open("rb") as file, pytest.raises(OSError) as raised:
        bundle._allocate(file.fileno(), 100_000)
    assert raised.value.errno == errno.EBADF


# ---- another bundle at the address ----

# Each is told by its head: the robot takes no byte of it.
CHANGED = {
    "412": says(status=412),
    "416": says(status=416, Content_Range="bytes */1000"),
    "another tag": stops(status=206, ETag='"2"', Content_Range="bytes 1000-300000/300001"),
    "another length": stops(status=206, Content_Range="bytes 1000-299999/300000"),
}


@pytest.mark.parametrize("changed", CHANGED.values(), ids=CHANGED)
def test_a_bundle_that_changed_is_never_joined_to_another(
    authority: Authority, folder: Path, changed: Answer
) -> None:
    async def main() -> None:
        answers = one_by_one(Host(folder, DATA, 1000), changed, Host(folder))
        async with published(authority, folder, answers) as (host, downloads, of):
            await wrong(downloads, of)
            # The file names it still: it is downloaded from the start.
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host) == [(None, None), ("bytes=1000-", '"1"'), (None, None)]

    asyncio.run(main())


def test_a_bundle_that_changed_twice_in_a_row_fails(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        cut, changed = Host(folder, DATA, 1000, 1000, 1000, 1000), says(status=412)
        answers = one_by_one(*[cut, changed] * 4, Host(folder))
        async with published(authority, folder, answers) as (host, downloads, of):
            await wrong(downloads, of)
            await wrong(downloads, of)
            assert await fails(downloads, of) is FAILED
            assert len(host.requests) == 4  # without a request
            # The next check begins anew.
            await wrong(downloads, of)
            await wrong(downloads, of)
            assert await fails(downloads, of) is FAILED

    asyncio.run(main())


async def endless(request: web.Request) -> web.StreamResponse:
    """An answer that never ends, and does not say so."""
    response = web.StreamResponse()
    await response.prepare(request)
    while True:
        await response.write(DATA)


MISMATCHES = {
    "another SHA-256": says(OTHER),
    "another length": says(DATA + b"1"),
    "a shorter one": says(DATA[:-1]),
    "longer than it says": chunks(DATA + b"1"),
    "endless": endless,
}


@pytest.mark.parametrize("other", MISMATCHES.values(), ids=MISMATCHES)
def test_another_bundle_in_one_answer_is_invalid_if_the_file_names_it_again(
    authority: Authority, folder: Path, other: Answer
) -> None:
    async def main() -> None:
        async with published(authority, folder, one_by_one(other)) as (host, downloads, of):
            await wrong(downloads, of)
            assert await fails(downloads, of) is INVALID
            assert len(host.requests) == 1  # without another
            # That error has been told: an owner who asks again makes the robot try again.
            host.answers[PATH] = Host(folder)
            await got(downloads, of)

    asyncio.run(main())


def test_a_bundle_shorter_than_the_release_is_no_other_until_it_is_whole(
    authority: Authority, folder: Path
) -> None:
    """An answer that does not say how long it is may only have been cut."""

    async def main() -> None:
        answers = one_by_one(chunks(DATA[:1000]), Host(folder))
        async with published(authority, folder, answers) as (_, downloads, of):
            await got(downloads, of)

    asyncio.run(main())


def test_a_mismatch_of_two_answers_is_downloaded_once_more_in_one(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        mixed = [Host(folder, OTHER, 1000), Host(folder)]
        async with published(authority, folder, one_by_one(*mixed)) as (host, downloads, of):
            await wrong(downloads, of)
            host.answers[PATH] = Host(folder)
            await got(downloads, of)
            assert downloads.path.read_bytes() == DATA
            assert parts(host)[-1] == (None, None)

            await downloads.discard()
            host.answers[PATH] = one_by_one(*mixed, says(OTHER))
            mixed[0].cuts.append(1000)
            await wrong(downloads, of)
            await wrong(downloads, of)
            assert await fails(downloads, of) is INVALID

    asyncio.run(main())


def test_the_release_that_the_file_names_then_is_downloaded(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder, OTHER)) as (_, downloads, of):
            await wrong(downloads, of)
            signed_again = release(of.url, OTHER)
            await got(downloads, signed_again)
            assert downloads.path.read_bytes() == OTHER
            assert await downloads.held(signed_again) == 100

    asyncio.run(main())


def test_a_file_that_names_yet_another_bundle_each_time_fails(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        async with published(authority, folder, says(OTHER)) as (host, downloads, first):
            second, third = (release(first.url, DATA + bytes([n]) * n) for n in (1, 2))
            await wrong(downloads, first)
            await wrong(downloads, second)
            assert await fails(downloads, third) is FAILED
            assert len(host.requests) == 2
            await wrong(downloads, third)  # the next check begins anew

    asyncio.run(main())


def test_a_bundle_replaced_before_its_address_was_wrong_is_no_other(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        async with published(authority, folder, says(OTHER)) as (host, downloads, first):
            second = release(first.url, DATA + b"1")
            await wrong(downloads, first)
            # The next is only paused, and its publisher replaces it meanwhile.
            asked = asyncio.Event()

            async def silent(_: web.Request) -> web.StreamResponse:
                asked.set()
                await asyncio.Event().wait()
                return web.Response()

            host.answers[PATH] = silent
            download = asyncio.create_task(downloads.download(second, lambda _: None))
            await within(asked.wait(), TIMEOUT)
            download.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(download, TIMEOUT)
            host.answers[PATH] = Host(folder)
            await got(downloads, first)

    asyncio.run(main())


@pytest.mark.parametrize("ends", ["whole", "failed", "discarded", "disk"])
def test_what_was_wrong_before_a_download_ended_counts_no_more(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    def full(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    async def main() -> None:
        cut, changed = Host(folder, DATA, 1000, 1000), says(status=412)
        middle = {"whole": [Host(folder)], "failed": [says(status=404)], "disk": [says(DATA)]}
        answers = [cut, changed, *middle.get(ends, []), cut, changed]
        async with published(authority, folder, one_by_one(*answers)) as (host, downloads, of):
            await wrong(downloads, of)
            if ends == "failed":
                assert await fails(downloads, of) is FAILED
            elif ends == "disk":
                with monkeypatch.context() as patch:
                    patch.setattr(bundle, "_allocate", full)
                    assert await fails(downloads, of) is FAILED
            elif ends == "whole":
                await got(downloads, of)
                await downloads._delete()  # as if its disk had lost it
            else:
                await downloads.discard()
            await wrong(downloads, of)
            host.answers[PATH] = Host(folder)
            await got(downloads, of)  # the second since is the first in a row

    asyncio.run(main())


def test_a_pause_as_the_wrong_file_goes_judges_nothing(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    delete = BundleFile.delete

    async def main() -> None:
        async with published(authority, folder, says(OTHER)) as (host, downloads, of):
            loop, deleting = asyncio.get_running_loop(), asyncio.Event()

            def slow(self: BundleFile) -> None:
                if length(self.path) == len(OTHER):
                    loop.call_soon_threadsafe(deleting.set)
                    time.sleep(0.1)
                delete(self)

            monkeypatch.setattr(BundleFile, "delete", slow)
            download = asyncio.create_task(downloads.download(of, lambda _: None))
            await within(deleting.wait(), TIMEOUT)
            download.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(download, TIMEOUT)
            assert await downloads.held(of) == 0
            await wrong(downloads, of)  # and not invalid at once
            assert len(host.requests) == 2

    asyncio.run(main())


# ---- the file ----


def record(folder: Path, of: Release, **fields: Any) -> None:
    """What stands beside the robot's file for ``of``."""
    said = {"version": of.version, "size": of.size, "sha256": of.sha256, "tag": '"1"', **fields}
    json_file.write(folder / "bundle.json", said)


def test_the_file_is_one_bundles(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (_, downloads, of):
            await got(downloads, of)
            for other in (
                release(of.url, version="0.9.1"),
                release(of.url, OTHER),
                release(of.url, size=of.size + 1),
            ):
                assert await downloads.held(other) == 0
            # Its address is no part of what it is: a publisher may move it.
            assert await downloads.held(release("https://other.example/")) == 100

    asyncio.run(main())


def test_a_whole_file_is_checked_and_a_wrong_one_is_almost_whole(folder: Path) -> None:
    async def main() -> None:
        async with opened(folder) as downloads:
            of = release("https://updates.example/")
            record(folder, of)
            for held, data in [(99, DATA[:-1]), (100, DATA), (99, OTHER), (99, DATA + b"1")]:
                downloads.path.write_bytes(data)
                downloads.forget()
                assert await downloads.held(of) == held
            # Whose file says another size than that of the bundle that it signs.
            shorter = release(of.url, size=of.size - 1)
            record(folder, shorter)
            downloads.path.write_bytes(DATA)
            downloads.forget()
            assert await downloads.held(shorter) == 99

    asyncio.run(main())


def test_a_whole_file_of_another_run_that_does_not_match_is_brought_once_more(
    authority: Authority, folder: Path
) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (host, downloads, of):
            record(folder, of)
            downloads.path.write_bytes(OTHER)
            await wrong(downloads, of)
            assert host.requests == []
            await got(downloads, of)

    asyncio.run(main())


def test_a_file_is_checked_again_once_it_is_forgotten(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (_, downloads, of):
            await got(downloads, of)
            downloads.path.write_bytes(OTHER)
            assert await downloads.held(of) == 100  # as it was checked
            downloads.forget()
            assert await downloads.held(of) == 99

    asyncio.run(main())


@pytest.mark.parametrize(
    "said",
    [
        b"{",
        b"[]",
        b"null",
        b'{"version": "0.9.0"}',
        b'{"version": "0.9.0", "version": "0.9.0"}',
        b"\xff",
    ],
)
def test_a_record_that_cannot_be_read_is_none(folder: Path, said: bytes) -> None:
    async def main() -> None:
        async with opened(folder) as downloads:
            folder.mkdir(parents=True)
            downloads.path.write_bytes(DATA)
            (folder / "bundle.json").write_bytes(said)
            assert await downloads.held(release("https://updates.example/")) == 0

    asyncio.run(main())


@pytest.mark.parametrize("tag", [None, 1, 'W/"1"', '"\n"', "missing"])
def test_a_record_without_a_strong_tag_goes_on_from_nothing(
    authority: Authority, folder: Path, tag: Any
) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (host, downloads, of):
            record(folder, of, tag=tag)
            if tag == "missing":
                said = json.loads((folder / "bundle.json").read_text())
                del said["tag"]
                json_file.write(folder / "bundle.json", said)
            downloads.path.write_bytes(DATA[:1000])
            await got(downloads, of)
            assert parts(host) == [(None, None)]
            assert downloads.path.read_bytes() == DATA

    asyncio.run(main())


def test_the_old_file_leaves_the_disk_before_the_record_names_another_answer(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A power cut at any step never pairs the bytes of one answer with the tag of another."""
    old, new = release("https://updates.example/"), release("https://updates.example/", OTHER)
    file = BundleFile(folder)
    file.begin(old.bundle, '"1"')
    file.append(DATA[:1000])
    assert file.held(old.bundle) == (1000, '"1"')
    steps: list[str] = []
    write, sync = json_file.write, json_file.sync_folder

    def written(path: Path, value: Any) -> None:
        assert not file.path.exists() and not path.exists() and steps == ["sync"]
        write(path, value)
        steps.append("write")
        assert file.held(new.bundle) == (0, None)  # a record alone says nothing

    def synced(path: Path) -> None:
        sync(path)
        steps.append("sync")

    monkeypatch.setattr(json_file, "write", written)
    monkeypatch.setattr(json_file, "sync_folder", synced)
    file.begin(new.bundle, '"2"')
    assert steps[-1] == "write"
    assert file.held(new.bundle) == (0, '"2"') and file.held(old.bundle) == (0, None)


def test_a_discard_deletes_all_that_the_download_left(authority: Authority, folder: Path) -> None:
    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (_, downloads, of):
            await downloads.discard()  # there is nothing yet
            await got(downloads, of)
            (folder / ".bundle.json.abc").write_bytes(b"{")  # as a power cut leaves
            await downloads.discard()
            assert files(downloads) == []
            assert await downloads.held(of) == 0
            # Nor does a record or a file without the other stay.
            for name in ("bundle.json", "bundle.raucb"):
                (folder / name).write_bytes(b"")
                await downloads.discard()
                assert files(downloads) == []

    asyncio.run(main())


def test_a_file_that_is_gone_is_not_made_again(authority: Authority, folder: Path) -> None:
    """As after a factory reset, which erases the file of a download that goes on."""

    async def main() -> None:
        gone = asyncio.Event()

        async def answer(request: web.Request) -> web.StreamResponse:
            response = web.StreamResponse()
            response.content_length = len(DATA)
            await response.prepare(request)
            await response.write(DATA[:1000])
            await gone.wait()
            await response.write(DATA[1000:])
            return response

        async with published(authority, folder, answer) as (_, downloads, of):
            download = asyncio.create_task(downloads.download(of, lambda _: None))
            await until(lambda: length(downloads.path) == 1000, TIMEOUT)
            for path in folder.iterdir():
                path.unlink()
            gone.set()
            with pytest.raises(InstallFailed) as raised:
                await within(download, TIMEOUT)
            assert raised.value.error is FAILED
            assert files(downloads) == []

    asyncio.run(main())


def test_what_a_pause_left_under_way_on_the_disk_ends_before_the_next_begins(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    append, order = BundleFile.append, list[str]()

    async def main() -> None:
        async with published(authority, folder, Host(folder)) as (_, downloads, of):
            loop, appending = asyncio.get_running_loop(), asyncio.Event()

            def slow(self: BundleFile, data: bytes) -> None:
                loop.call_soon_threadsafe(appending.set)
                time.sleep(0.1)
                append(self, data)
                order.append("appended")

            monkeypatch.setattr(BundleFile, "append", slow)
            download = asyncio.create_task(downloads.download(of, lambda _: None))
            await within(appending.wait(), TIMEOUT)
            download.cancel()
            with pytest.raises(asyncio.CancelledError):
                await within(download, TIMEOUT)
            assert order == []
            await downloads.discard()
            assert order == ["appended"] and files(downloads) == []
            # A stop waits for it too.
            appending.clear()
            download = asyncio.create_task(downloads.download(of, lambda _: None))
            await within(appending.wait(), TIMEOUT)
            download.cancel()
        assert order == ["appended"] * 2
        with pytest.raises(asyncio.CancelledError):
            await within(download, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("work", ["held", "begin", "append", "resume", "read", "delete"])
def test_a_disk_that_fails_ends_the_download(
    authority: Authority, folder: Path, monkeypatch: pytest.MonkeyPatch, work: str
) -> None:
    def broken(*_: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    async def main() -> None:
        file = Host(folder, OTHER if work == "delete" else DATA, 1000)
        async with published(authority, folder, file) as (_, downloads, of):
            if work == "delete":  # but the file that it begins has none to delete before it
                begin = BundleFile.begin

                def began(self: BundleFile, *args: Any) -> None:
                    begin(self, *args)
                    monkeypatch.setattr(BundleFile, "delete", broken)

                monkeypatch.setattr(BundleFile, "begin", began)
            else:
                monkeypatch.setattr(BundleFile, work, broken)
            assert await fails(downloads, of) is FAILED
            assert files(downloads) == ([] if work != "delete" else ["bundle.json", "bundle.raucb"])
            if work == "held":
                with pytest.raises(DiskError):
                    await downloads.held(of)

    asyncio.run(main())
