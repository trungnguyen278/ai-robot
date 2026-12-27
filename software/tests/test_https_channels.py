# SPDX-License-Identifier: MIT
"""The update channels' files over HTTPS (adapters/https/channels.py), from a publisher on
this computer (platform/protocols/updates/README.md, Reading the file)."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from fake_publisher import HOST, Answer, Authority, FakePublisher
from logs import of_the_test
from waiting import until, within

from ai_robot.adapters import create_adapter
from ai_robot.adapters.http import coded, https_get, https_session, read_body
from ai_robot.adapters.https.channels import HttpsUpdateChannels
from ai_robot.core.config import ConfigError
from ai_robot.core.data import read_json
from ai_robot.core.releases import LARGEST_FILE, ChannelFile
from ai_robot.ports.updates import FileUnread

TIMEOUT = 10.0  # seconds a read may take here, far above what it needs
PATH = "/v1/stable.json"
RELEASE = {
    "kind": "robot",
    "model": "concept-v0",
    "version": "0.8.0",
    "url": "https://updates.example/robot-0.8.0.raucb",
    "size": 700_000_000,
    "sha256": "0" * 64,
}


def body(*versions: str, channel: str = "stable") -> bytes:
    releases = [{**RELEASE, "version": version} for version in versions]
    return json.dumps({"channel": channel, "releases": releases}).encode()


def versions(file: ChannelFile | None) -> list[str] | None:
    return None if file is None else [release.version for release in file.releases]


def says(content: bytes = b"", status: int = 200, **headers: str) -> Answer:
    """An answer of ``content``; a header's name has ``_`` for each ``-``."""
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return lambda _: web.Response(body=content, status=status, headers=named)


@pytest.fixture
def authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Authority:
    """The one certificate authority that the robot trusts."""
    made = Authority(tmp_path)
    made.trust(monkeypatch)
    return made


@pytest.fixture(autouse=True)
def quiet(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No log of a read names an address."""
    with caplog.at_level(logging.DEBUG, logger="ai_robot"):
        yield
    assert not [line for line in of_the_test(caplog) if HOST in line or PATH in line]


@contextlib.asynccontextmanager
async def opened(
    addresses: Mapping[str, str], *, timeout: float = TIMEOUT, redirects: int = 3
) -> AsyncIterator[HttpsUpdateChannels]:
    files = HttpsUpdateChannels(timeout=timeout, redirects=redirects, channels=addresses)
    await files.open()
    try:
        yield files
    finally:
        await files.close()


@contextlib.asynccontextmanager
async def published(
    authority: Authority, answer: Answer, path: str = PATH, **settings: Any
) -> AsyncIterator[tuple[FakePublisher, HttpsUpdateChannels]]:
    """A publisher that gives ``answer`` for its stable channel's file, and the robot's
    channels, which read that file at ``path``."""
    async with FakePublisher(authority.server()) as host:
        host.answers[PATH] = answer
        async with opened({"stable": host.url + path}, **settings) as files:
            yield host, files


def named(host: FakePublisher) -> list[str | None]:
    """The copy that each request named, if any."""
    return [headers.get("If-None-Match") for _, headers in host.requests]


async def unread(files: HttpsUpdateChannels) -> str:
    """Why the stable channel's file could not be read: a text that names no address."""
    with pytest.raises(FileUnread) as raised:
        await within(files.read("stable"), 2 * TIMEOUT)
    error = raised.value
    assert HOST not in str(error) and PATH not in str(error)
    # Nor does an error that a traceback would show with it.
    assert error.__cause__ is None and (error.__context__ is None or error.__suppress_context__)
    return str(error)


def test_each_channels_file_is_read(authority: Authority) -> None:
    async def main() -> None:
        async with FakePublisher(authority.server()) as host:
            host.answers = {
                PATH: says(body("0.8.0", "0.7.0"), ETag='"1"'),
                "/v1/beta.json": says(body("0.9.0-beta.1", channel="beta")),
            }
            addresses = {"beta": f"{host.url}/v1/beta.json", "stable": f"{host.url}{PATH}"}
            async with opened(addresses) as files:
                assert files.channels == ("beta", "stable")
                stable = await files.read("stable")
                assert stable is not None and stable.channel == "stable"
                assert versions(stable) == ["0.8.0", "0.7.0"]
                assert stable.releases[0].url == RELEASE["url"]
                # Each has a copy of its own.
                assert versions(await files.read("beta")) == ["0.9.0-beta.1"]
                assert versions(await files.read("stable")) == ["0.8.0", "0.7.0"]
        assert named(host) == [None, None, '"1"']

    asyncio.run(main())


def test_a_read_says_nothing_of_the_robot(authority: Authority) -> None:
    async def main() -> None:
        async with FakePublisher(authority.server("localhost")) as host:
            answer = says(body("0.8.0"), Set_Cookie="seen=1; Path=/", ETag='"1"')
            host.answers[PATH] = answer
            # By a name: a client's jar may take no cookie from a bare address.
            url = host.url.replace(HOST, "localhost")
            async with opened({"stable": url + PATH}) as files:
                await files.read("stable")
                await files.read("stable")
        first, second = (headers for _, headers in host.requests)
        assert first == {
            "Host": url.removeprefix("https://"),
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        assert second == {**first, "If-None-Match": '"1"'}  # and no cookie

    asyncio.run(main())


@pytest.mark.parametrize("wrong", ["authority", "host", "ended"])
def test_a_host_that_it_cannot_verify_is_not_read(
    wrong: str, authority: Authority, tmp_path: Path
) -> None:
    if wrong == "authority":
        tls = Authority(tmp_path, "Another authority").server()
    elif wrong == "host":
        tls = authority.server("updates.example")
    else:
        tls = authority.server(ended=True)

    async def main() -> None:
        async with FakePublisher(tls) as host:
            host.answers[PATH] = says(body("0.8.0"))
            async with opened({"stable": host.url + PATH}) as files:
                assert await unread(files) == "ClientConnectorCertificateError"
        assert host.requests == []

    asyncio.run(main())


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("full", [True, False])
def test_a_redirect_is_followed(authority: Authority, status: int, full: bool) -> None:
    async def main() -> None:
        async with published(authority, says()) as (host, files):
            moved = f"{host.url}/v1/moved" if full else "moved"
            host.answers[PATH] = says(status=status, Location=moved)
            host.answers["/v1/moved"] = says(body("0.8.0"), ETag='"1"')
            for _ in range(2):
                assert versions(await files.read("stable")) == ["0.8.0"]
        assert [path for path, _ in host.requests] == 2 * [PATH, "/v1/moved"]
        # Each host that it asks learns which copy the robot holds.
        assert named(host) == [None, None, '"1"', '"1"']

    asyncio.run(main())


def test_a_redirect_without_tls_is_not_followed(authority: Authority) -> None:
    async def main() -> None:
        async with published(authority, says()) as (host, files):
            host.answers[PATH] = says(status=302, Location=f"{host.plain_url}/v1/moved")
            host.answers["/v1/moved"] = says(body("0.8.0"))
            assert await unread(files) == "it leads to an address that is not https"
        assert [path for path, _ in host.requests] == [PATH] and host.plain == []

    asyncio.run(main())


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("https://updates.example:65536/", "it leads to what is no address"),
        ("https://[::1/", "it leads to what is no address"),
        ("https://updates..example/", "it leads to what is no address"),
        (f"https://{'a' * 64}.example/", "it leads to what is no address"),
        ("file:///v1/stable.json", "it leads to an address that is not https"),
    ],
)
def test_a_redirect_to_no_address_is_not_followed(
    authority: Authority, location: str, why: str
) -> None:
    async def main() -> None:
        async with published(authority, says(status=302, Location=location)) as (_, files):
            assert await unread(files) == why

    asyncio.run(main())


def test_only_so_many_redirects_are_followed(authority: Authority) -> None:
    async def main(path: str) -> None:
        async with published(authority, says(body("0.8.0")), path, redirects=3) as (host, files):
            for step in range(4):
                target = PATH if step == 3 else f"/{step + 1}"
                host.answers[f"/{step}"] = says(status=302, Location=target)
            if path == "/1":
                assert versions(await files.read("stable")) == ["0.8.0"]
            else:
                assert await unread(files) == "it redirects more than 3 times"

    asyncio.run(main("/1"))
    asyncio.run(main("/0"))


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (says(body("0.8.0"), 404), "its host answered 404"),
        (says(body("0.8.0"), 503), "its host answered 503"),
        (says(body("0.8.0"), 206), "its host answered 206"),
        (says(body("0.8.0"), 302), "its host answered 302"),  # to no other address
        (says(status=304), "its host answered 304"),  # to a robot that holds no copy
        (
            says(gzip.compress(body("0.8.0")), Content_Encoding="gzip"),
            "its host gave it in a content coding",
        ),
    ],
)
def test_an_answer_that_is_not_the_file_is_not_read(
    authority: Authority, answer: Answer, why: str
) -> None:
    async def main() -> None:
        async with published(authority, answer) as (_, files):
            assert await unread(files) == why

    asyncio.run(main())


@pytest.mark.parametrize("more", [{"Content_Encoding": "Identity"}, {"Location": "/"}])
def test_the_file_is_read_whatever_else_its_answer_says(
    authority: Authority, more: dict[str, str]
) -> None:
    """In no content coding, and at an address that it names, but does not redirect to."""

    async def main() -> None:
        async with published(authority, says(body("0.8.0"), **more)) as (_, files):
            assert versions(await files.read("stable")) == ["0.8.0"]

    asyncio.run(main())


def test_what_a_host_sends_comes_as_it_sent_it_for_as_long_as_it_takes(
    authority: Authority,
) -> None:
    async def main() -> None:
        sent = gzip.compress(body("0.8.0"))
        async with published(authority, says(sent, Content_Encoding="gzip")) as (host, _):
            http = await https_session()
            async with http, https_get(http, host.url + PATH, {}, redirects=1) as response:
                assert coded(response) and await read_body(response, len(sent)) == sent
                assert http.timeout == aiohttp.ClientTimeout()  # who asks sets the bound
        assert aiohttp.ClientTimeout() == aiohttp.ClientTimeout(total=None, sock_connect=None)

    asyncio.run(main())


def test_a_host_out_of_reach_is_not_read(authority: Authority) -> None:
    async def main() -> None:
        async with FakePublisher(authority.server()) as host:
            pass
        async with opened({"stable": host.url + PATH}) as files:  # nothing listens there now
            assert await unread(files) == "ClientConnectorError"

    asyncio.run(main())


@pytest.mark.parametrize("slow", ["head", "body", "redirects"])
def test_a_read_takes_no_longer_than_its_time(authority: Authority, slow: str) -> None:
    """A host may send a little at a time, for as long as it likes."""

    async def head(_: web.Request) -> web.StreamResponse:
        await asyncio.sleep(TIMEOUT)
        return web.Response(body=body("0.8.0"))

    async def trickle(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        with contextlib.suppress(ConnectionResetError):  # until the robot gives up
            while True:
                await response.write(b" ")
                await asyncio.sleep(0.01)
        return response

    async def redirect(_: web.Request) -> web.StreamResponse:
        await asyncio.sleep(0.1)
        return web.Response(status=302, headers={"Location": PATH})

    async def main() -> None:
        answer = {"head": head, "body": trickle, "redirects": redirect}[slow]
        async with published(authority, answer, timeout=0.5, redirects=1000) as (_, files):
            assert await within(unread(files), TIMEOUT / 2) == "it took more than 0.5 s"

    asyncio.run(main())


def padded(length: int) -> bytes:
    """A channel's file of ``length`` bytes: JSON may end with white space."""
    return body("0.8.0").ljust(length)


def test_a_file_is_read_and_checked_off_the_event_loop(
    authority: Authority, monkeypatch: pytest.MonkeyPatch
) -> None:
    began, end = threading.Event(), threading.Event()

    def slowly(text: bytes) -> Any:
        began.set()
        assert end.wait(TIMEOUT / 2), "the event loop waits for it"
        return read_json(text)

    monkeypatch.setattr("ai_robot.adapters.https.channels.read_json", slowly)

    async def main() -> None:
        async with published(authority, says(body("0.8.0"))) as (_, files):
            reads = asyncio.create_task(files.read("stable"))
            await until(began.is_set, TIMEOUT)
            end.set()
            assert versions(await reads) == ["0.8.0"]

    asyncio.run(main())


def test_a_file_of_the_largest_size_is_taken(authority: Authority) -> None:
    async def main() -> None:
        async with published(authority, says(padded(LARGEST_FILE))) as (_, files):
            assert versions(await files.read("stable")) == ["0.8.0"]

    asyncio.run(main())


REFUSED = {
    "too long": (padded(LARGEST_FILE + 1), "the answer is longer than 4194304 bytes"),
    "no JSON": (b"<html>", "the text is not JSON"),
    "a name twice": (b'{"channel": "stable", "channel": "stable", "releases": []}', "repeats"),
    "the schema": (body("0.8"), "the channel file breaks its schema: "),
    "another channel": (body("0.8.0", channel="beta"), "the channel file is another channel's"),
}


@pytest.mark.parametrize("why", REFUSED)
def test_a_file_that_it_refuses_leaves_the_copy_it_holds(
    authority: Authority, why: str, caplog: pytest.LogCaptureFixture
) -> None:
    content, said = REFUSED[why]

    async def main() -> None:
        async with published(authority, says(body("0.8.0"), ETag='"1"')) as (host, files):
            assert versions(await files.read("stable")) == ["0.8.0"]
            host.answers[PATH] = says(content, ETag='"2"')
            assert await files.read("stable") is None
            host.answers[PATH] = says(status=304)
            assert versions(await files.read("stable")) == ["0.8.0"]
        assert named(host) == [None, '"1"', '"1"']

    asyncio.run(main())
    (refusal,) = caplog.messages
    assert refusal.startswith("refused the stable channel's file: ") and said in refusal


def test_a_file_cut_short_is_unread_and_leaves_the_copy_it_holds(authority: Authority) -> None:
    """The host closes the connection before all that its answer said it would send."""

    async def cut(request: web.Request) -> web.StreamResponse:
        sent = body("0.9.0")
        response = web.StreamResponse(headers={"ETag": '"2"'})
        response.content_length = len(sent)
        response.force_close()
        await response.prepare(request)
        await response.write(sent[: len(sent) // 2])
        await response.write_eof()
        return response

    async def main() -> None:
        async with published(authority, says(body("0.8.0"), ETag='"1"')) as (host, files):
            assert versions(await files.read("stable")) == ["0.8.0"]
            host.answers[PATH] = cut
            assert await unread(files) == "ClientPayloadError"
            host.answers[PATH] = says(status=304)
            assert versions(await files.read("stable")) == ["0.8.0"]
        assert named(host) == [None, '"1"', '"1"']

    asyncio.run(main())


@pytest.mark.parametrize(
    ("tag", "sent"),
    [
        ('"1"', '"1"'),
        ('W/"1"', 'W/"1"'),
        ('""', '""'),
        ('"!#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~"',) * 2,
        (None, None),
        # What is no tag, or not one that it can send back, names no copy.
        ("1", None),
        ('"1', None),
        ('w/"1"', None),
        ('"1" "2"', None),
        ('"\u00e9"', None),
    ],
)
def test_a_read_names_the_copy_that_the_robot_holds(
    authority: Authority, tag: str | None, sent: str | None
) -> None:
    async def main() -> None:
        answer = says(body("0.8.0"), **({} if tag is None else {"ETag": tag}))
        async with published(authority, answer) as (host, files):
            for _ in range(2):
                assert versions(await files.read("stable")) == ["0.8.0"]
        assert named(host) == [None, sent]

    asyncio.run(main())


def test_a_copy_that_is_still_the_file_is_kept(authority: Authority) -> None:
    async def main() -> None:
        first = says(body("0.8.0"), ETag='"1"', Cache_Control="max-age=600")
        async with published(authority, first) as (host, files):
            file = await files.read("stable")
            assert file is not None and file.stale_in == 600.0
            # It is as fresh as the last answer says: one that says nothing, then another.
            host.answers[PATH] = says(status=304, ETag='"1"')
            assert await files.read("stable") == ChannelFile("stable", file.releases, None)
            host.answers[PATH] = says(status=304, Cache_Control="max-age=60")
            assert await files.read("stable") == ChannelFile("stable", file.releases, 60.0)
            # A newer copy takes its place, with a tag or without.
            host.answers[PATH] = says(body("0.9.0"), ETag='"2"')
            assert versions(await files.read("stable")) == ["0.9.0"]
            host.answers[PATH] = says(body("0.9.1"))
            for _ in range(2):
                assert versions(await files.read("stable")) == ["0.9.1"]
        assert named(host) == [None, '"1"', '"1"', '"1"', '"2"', None]

    asyncio.run(main())


def test_a_copy_still_the_file_is_the_one_that_the_read_named(authority: Authority) -> None:
    """Another read may take a newer copy, or drop the one it held, while this one waits."""

    async def main() -> None:
        gate = asyncio.Event()

        async def later(_: web.Request) -> web.StreamResponse:
            await gate.wait()
            return web.Response(status=304)

        async with published(authority, says(body("0.8.0"), ETag='"1"')) as (host, files):
            await files.read("stable")
            host.answers[PATH] = later
            waits = asyncio.create_task(files.read("stable"))
            await until(lambda: len(host.requests) == 2, TIMEOUT)
            host.answers[PATH] = says(body("0.9.0"))  # with no tag
            assert versions(await files.read("stable")) == ["0.9.0"]
            gate.set()
            assert versions(await within(waits, TIMEOUT)) == ["0.8.0"]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("cache_control", "age", "stale_in"),
    [
        (None, None, None),
        (None, "5", None),
        ("public", None, None),
        ("max-age=600", None, 600.0),
        ("max-age=600", "100", 500.0),
        ("max-age=600", "600", 0.0),
        ("max-age=600", "601", 0.0),
        ("max-age=0", None, 0.0),
        ("public, Max-Age=600", "0", 600.0),
        ('max-age="600"', None, 600.0),
        (" max-age = 600 ", None, 600.0),
        ('no-cache="a, max-age=5", max-age=600', None, 600.0),
        # A shared cache goes by s-maxage, wherever it stands.
        ("max-age=600, s-maxage=60", None, 60.0),
        ("s-maxage=60, max-age=600", "10", 50.0),
        # The first of a name counts.
        ("max-age=600, max-age=60", None, 600.0),
        # A lifetime that is no number of seconds is over.
        ("max-age", None, 0.0),
        ("max-age=-1", None, 0.0),
        ("max-age=1.5", None, 0.0),
        ("max-age=6e2", None, 0.0),
        ("max-age=\u0661", None, 0.0),
        # An age that is none counts for nothing; of a list, the first counts.
        ("max-age=600", "x", 600.0),
        ("max-age=600", "-5", 600.0),
        ("max-age=600", "100, 200", 500.0),
        # As many digits as a field holds.
        ("max-age=" + "9" * 5000, None, 2147483648.0),
        ("max-age=600", "9" * 5000, 0.0),
    ],
)
def test_a_copy_goes_stale_as_its_host_says(
    authority: Authority, cache_control: str | None, age: str | None, stale_in: float | None
) -> None:
    given = {"Cache_Control": cache_control, "Age": age}

    async def main() -> None:
        headers = {name: value for name, value in given.items() if value is not None}
        async with published(authority, says(body("0.8.0"), **headers)) as (_, files):
            file = await files.read("stable")
            assert file is not None and file.stale_in == stale_in

    asyncio.run(main())


def test_what_a_host_says_in_several_fields_is_one_list(authority: Authority) -> None:
    async def main() -> None:
        def answer(_: web.Request) -> web.StreamResponse:
            response = web.Response(body=body("0.8.0"), headers={"Cache-Control": "public"})
            response.headers.add("Cache-Control", "max-age=60")
            return response

        async with published(authority, answer) as (_, files):
            file = await files.read("stable")
            assert file is not None and file.stale_in == 60.0

    asyncio.run(main())


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda table: table.update(timeout=0.0), "timeout"),
        (lambda table: table.update(redirects=0), "redirects"),
        (lambda table: table.update(channels={}), "at least one channel"),
        (lambda table: table["channels"].update(Beta="https://updates.example/"), "name"),
        *(
            (lambda table, given=given: table["channels"].update(beta=given), "channels.beta must")
            for given in (
                "http://updates.example/v1/beta.json",
                "updates.example/v1/beta.json",
                "https:///v1/beta.json",
                "https://updates.example:65536/v1/beta.json",
                "",
                5,
            )
        ),
    ],
)
def test_only_settings_that_it_can_follow_are_taken(
    change: Callable[[dict[str, Any]], None], match: str
) -> None:
    settings: dict[str, Any] = {
        "adapter": "https",
        "timeout": 1.0,
        "redirects": 1,
        "channels": {"stable": "https://updates.example/v1/stable.json"},
    }
    create_adapter("update_channels", settings)
    change(settings)
    with pytest.raises(ConfigError, match=match) as raised:
        create_adapter("update_channels", settings)
    assert "updates.example" not in str(raised.value)
