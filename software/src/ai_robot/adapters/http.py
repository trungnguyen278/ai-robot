# SPDX-License-Identifier: MIT
"""HTTP for the adapters that speak it, with aiohttp: an answer's body read within a bound
(``read_body``), and what a host publishes, such as an update channel's file, read over
HTTPS (``https_session``, ``https_get``).

A request for what a host publishes says nothing of the robot or its owner
(platform/protocols/updates/README.md, Reading the file: "a ``GET``, with no identifier and
no cookie"): it carries no cookie, which a host's answers would set, and no
``User-Agent``, where aiohttp gives its version and Python's. It asks for the file as it
is, without a content coding, so that what is read is bounded by the bytes that arrive: a
compressed body would grow as it is decoded, past what was counted. The host's certificate
is verified, and redirects are followed to ``https`` addresses only.
"""

from __future__ import annotations

import asyncio
import contextlib
import ssl
from collections.abc import AsyncIterator, Mapping

import aiohttp
from yarl import URL

# The statuses that redirect, with a Location: Fetch's "redirect status"
# (fetch.spec.whatwg.org, Statuses, read 2026-12-26).
REDIRECTS = frozenset({301, 302, 303, 307, 308})
IDENTITY = "identity"  # no content coding (RFC 9110, 12.5.3)


class NotFollowed(aiohttp.ClientError):
    """An address leads where ``https_get`` does not go. The message says why, and names
    no address."""


def https_url(address: str, base: URL | None = None) -> URL:
    """The ``https`` address that ``address`` names, read from ``base`` when it is one that
    ``base``'s host redirects to (RFC 9110, 10.2.2): ``NotFollowed`` if it names none."""
    try:
        url = URL(address) if base is None else base.join(URL(address))
        # As Python's resolver reads the host's name, whose error aiohttp lets out.
        (url.raw_host or "").encode("idna")
    except ValueError:  # such as a port past the last, or a name with an empty label
        raise NotFollowed("it leads to what is no address") from None
    if url.scheme != "https" or not url.host:
        raise NotFollowed("it leads to an address that is not https")
    return url


async def https_session() -> aiohttp.ClientSession:
    """A client for ``https_get``, whose connections serve those requests alone. It sets
    no time limit of its own, such as aiohttp's 5 minutes for a whole request: who asks
    bounds what it asks for."""
    # In a thread: it reads the system's CA certificates.
    context = await asyncio.to_thread(ssl.create_default_context)
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=context),
        cookie_jar=aiohttp.DummyCookieJar(),
        skip_auto_headers=("User-Agent",),
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(),
    )


@contextlib.asynccontextmanager
async def https_get(
    http: aiohttp.ClientSession, address: str, headers: Mapping[str, str], *, redirects: int
) -> AsyncIterator[aiohttp.ClientResponse]:
    """The answer to a ``GET`` of ``address``, with ``headers``, after ``redirects``
    redirects at most, each to an ``https`` address: ``NotFollowed`` otherwise."""
    url = https_url(address)
    for _ in range(redirects + 1):
        async with http.get(
            url, headers={"Accept-Encoding": IDENTITY, **headers}, allow_redirects=False
        ) as response:
            location = response.headers.get("Location")
            if response.status not in REDIRECTS or location is None:
                yield response
                return
            url = https_url(location, url)
    raise NotFollowed(f"it redirects more than {redirects} times")


def coded(response: aiohttp.ClientResponse) -> bool:
    """Whether the body came in a content coding, which ``https_get`` does not ask for:
    its bytes are not the file's then."""
    return response.headers.get("Content-Encoding", IDENTITY).lower() != IDENTITY


def failure(error: Exception) -> str:
    """What a log says of a request that failed: the type of ``error``, since aiohttp's
    messages, and the system's, name the host; the whole message of our own."""
    return str(error) if isinstance(error, NotFollowed) else type(error).__name__


async def read_body(response: aiohttp.ClientResponse, most: int) -> bytes:
    """The body of ``response``, unless it is longer than ``most`` bytes: ``ValueError``
    then, without reading the rest."""
    body = bytearray()
    while len(body) <= most:
        chunk = await response.content.read(most + 1 - len(body))
        if not chunk:
            return bytes(body)
        body += chunk
    raise ValueError(f"the answer is longer than {most} bytes")
