# SPDX-License-Identifier: MIT
"""The update channels' files, from their publisher over HTTPS
(platform/protocols/updates/README.md, Reading the file)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.request import parse_http_list

import aiohttp

from ai_robot.adapters.http import (
    NotFollowed,
    coded,
    failure,
    https_get,
    https_session,
    https_url,
    read_body,
)
from ai_robot.core.checks import count, positive
from ai_robot.core.data import read_json
from ai_robot.core.releases import LARGEST_FILE, ChannelFile, checked
from ai_robot.ports.updates import FileUnread, UpdateChannels
from ai_robot.ports.updates import channels as channel_names

log = logging.getLogger(__name__)

# A tag that the robot can send back: RFC 9110's entity-tag, but for the bytes past ASCII
# that its etagc also allows (8.8.3, read 2026-12-26), which aiohttp reads from an answer
# but cannot always write in a request. It keeps no copy under another tag, as ai-cloud
# does: the next read asks for the whole file.
SENDABLE_TAG = re.compile(r'(?:W/)?"[!#-~]*"')
# What a number of seconds past it counts as: RFC 9111's "infinity (over 68 years)" (1.2.2).
ENDLESS = 2147483648.0


@dataclass(frozen=True, slots=True)
class Copy:
    """A channel's file as the robot last read it, and the tag that its host gave it."""

    tag: str
    file: ChannelFile


class HttpsUpdateChannels(UpdateChannels):
    """The channels that ``channels`` names, in that order, each with the address of its
    file, which its publisher serves.

    A read takes ``timeout`` seconds at most, and follows ``redirects`` redirects at most.
    It names the copy that the robot holds, if any, by the tag that its host gave it, and a
    ``304`` keeps that copy; the copies are in memory, so the first read after a start asks
    for the whole file. A file that the robot refuses leaves the copy it holds. What it
    logs or raises names the channel, a status, a rule or the type of an error, never an
    address or what a host sent."""

    def __init__(self, *, timeout: float, redirects: int, channels: Mapping[str, str]) -> None:
        self.timeout = positive("timeout", timeout)
        self.redirects = count("redirects", redirects)
        if not channels:
            raise ValueError("channels must name at least one channel, with its file's address")
        self._channels = channel_names(list(channels))
        for name, address in channels.items():
            try:
                https_url(address)
            except (NotFollowed, TypeError):  # TypeError: it is no string
                raise ValueError(f"channels.{name} must be an https:// address") from None
        self._addresses = dict(channels)
        self._copies: dict[str, Copy] = {}
        self._http: aiohttp.ClientSession | None = None

    @property
    def channels(self) -> tuple[str, ...]:
        return self._channels

    async def open(self) -> None:
        self._http = await https_session()

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    async def read(self, channel: str) -> ChannelFile | None:
        assert self._http is not None, "the adapter is not open"
        # As this read begins: another may take a newer copy while this one waits.
        copy = self._copies.get(channel)
        headers = {"Accept": "application/json"}
        if copy is not None:
            headers["If-None-Match"] = copy.tag
        address = self._addresses[channel]
        try:
            async with (
                asyncio.timeout(self.timeout),
                https_get(self._http, address, headers, redirects=self.redirects) as response,
            ):
                tag = _sendable(response.headers.get("ETag"))
                stale_in = _stale_in(
                    response.headers.getall("Cache-Control", ()), response.headers.get("Age", "")
                )
                if response.status == 304 and copy is not None:
                    return dataclasses.replace(copy.file, stale_in=stale_in)
                if response.status != 200:
                    raise FileUnread(f"its host answered {response.status}")
                if coded(response):
                    raise FileUnread("its host gave it in a content coding")
                body = await read_body(response, LARGEST_FILE)
            # In a thread: one of 4 MiB may take seconds to read and to check.
            file = await asyncio.to_thread(lambda: checked(read_json(body), channel))
        except TimeoutError:
            raise FileUnread(f"it took more than {self.timeout:g} s") from None
        except aiohttp.ClientError as error:
            raise FileUnread(failure(error)) from None
        except ValueError as error:
            log.warning("refused the %s channel's file: %s", channel, error)
            return None
        if tag is None:
            self._copies.pop(channel, None)
        else:
            self._copies[channel] = Copy(tag, file)
        return dataclasses.replace(file, stale_in=stale_in)


def _sendable(tag: str | None) -> str | None:
    return tag if tag is not None and SENDABLE_TAG.fullmatch(tag) else None


def _stale_in(cache_control: Iterable[str], age: str) -> float | None:
    """The seconds until an answer with these ``Cache-Control`` and ``Age`` fields goes
    stale in the caches between its publisher and the robot: its freshness lifetime less
    its age, as those caches, shared ones, count them (RFC 9111, 4.2.1 and 4.2.3, read
    2026-12-26), from its ``s-maxage``, else its ``max-age``. ``None`` if it has neither.

    A lifetime that is no number of seconds makes it stale, and an age that is none counts
    for nothing (the same, 4.2.1 and 5.1)."""
    directives: dict[str, str] = {}
    for member in parse_http_list(",".join(cache_control)):
        name, _, argument = member.partition("=")
        # The first of each name counts; an argument is a token, or the same in quotes.
        directives.setdefault(name.strip().lower(), argument.strip().strip('"'))
    lifetime = directives.get("s-maxage", directives.get("max-age"))
    if lifetime is None:
        return None
    return max(0.0, _seconds(lifetime) - _seconds(age.partition(",")[0].strip()))


def _seconds(text: str) -> float:
    """``text`` as RFC 9111's ``delta-seconds`` (1.2.2): 0 if it is not digits only.
    ``float`` reads any number of digits, where ``int`` takes 4,300 at most."""
    return min(float(text), ENDLESS) if text.isascii() and text.isdigit() else 0.0
