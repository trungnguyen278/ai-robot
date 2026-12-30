# SPDX-License-Identifier: MIT
"""The link to ai-cloud over a WebSocket (platform/protocols/cloud/README.md), against a
fake cloud whose side each test plays. The fake checks every message the robot sends
against the protocol's schema, and its numbering."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any, ClassVar, cast

import pytest
import waiting
from aiohttp import WSMsgType
from examples import filled, unaccounted, update_state
from fake_cloud import TIMEOUT, CloudSide, FakeCloud, schema
from waiting import within

from ai_robot.adapters.sim.identity import SimIdentity
from ai_robot.adapters.websocket import cloud as link_module
from ai_robot.adapters.websocket import mcp as mcp_module
from ai_robot.adapters.websocket.cloud import REFUSALS, WebSocketCloud
from ai_robot.adapters.websocket.connection import (
    DROP_IN_SINCE,
    MAX_BYE,
    PROTOCOL,
    REQUESTS_SINCE,
    SETUP_SINCE,
    Connection,
    Ending,
    version,
)
from ai_robot.adapters.websocket.retry import retry_after
from ai_robot.adapters.websocket.session import MAX_MESSAGE
from ai_robot.core.config import platform_dir
from ai_robot.ports import (
    AudioFormat,
    CallCancelled,
    Capability,
    ConversationAudio,
    ConversationEnd,
    ConversationRequest,
    DeviceInfo,
    DropIn,
    DropInRequest,
    EventKind,
    Install,
    InstallError,
    InstallState,
    LinkStatus,
    Refusal,
    SafetyClass,
    SetupRequest,
    SetupState,
    ToolCall,
    Trigger,
    UpdateAction,
    UpdateNotice,
    UpdateRequest,
    UpdateState,
    WaitingFor,
)
from ai_robot.ports.updates import MAX_VERSION

SWITCH = {
    "type": "object",
    "properties": {"on": {"type": "boolean"}},
    "required": ["on"],
    "additionalProperties": False,
}
LAMP = Capability(
    "lamp.set", "Turn the lamp on or off", SWITCH, SafetyClass.INFORMATIONAL, output_schema=SWITCH
)
FAN = Capability("fan.set", "Turn the fan on or off", SWITCH, SafetyClass.PHYSICAL, version=2)
CHANGED = EventKind("lamp.changed", "The lamp changed", SWITCH)
TOUCHED = EventKind("screen.touched", "Someone touched the screen")
DEVICE = DeviceInfo(
    "robot", "concept-v0", ("vi", "en"), "Asia/Ho_Chi_Minh", {SafetyClass.INFORMATIONAL}
)
SESSION = "01a18085-942c-78a0-9282-31c8cede2442"
OTHER_SESSION = "01a18085-942c-78a0-9282-31c8cede2443"
FAILURES = 1100  # attempts in a row that fail: 2.0**1024 overflows a float
PING_INTERVAL = 25.0  # seconds, where a test must tell it from another wait

# The link's settings, quicker than shipped so that the tests take little time.
SETTINGS: dict[str, Any] = {
    "connect_timeout": 5.0,
    "hello_timeout": 1.0,
    "reconnect_first": 0.01,
    "reconnect_max": 0.05,
    "replay": 1000,
    "rate": 1000.0,
    "burst": 1000,
    "backlog": 500,
    "catalogue_ttl": 60.0,
    "waiting_events": 100,
    "start_timeout": 1.0,
    "end_timeout": 1.0,
    "agent_timeout": 1.0,
    "leave_timeout": 5.0,
    "assertion_lifetime": 45,  # not the shipped 60, to see that the setting is used
    "drop_report": 10.0,
    "most_warned": 4,  # not the shipped 32
    "permissions_again": 0.5,
    "ended_kept": 8,  # not the shipped 64
    "voice_frame_ms": 20,
}


@contextlib.asynccontextmanager
async def robot_and_cloud(
    known: bool = True, identity: SimIdentity | None = None, **settings: Any
) -> AsyncIterator[tuple[WebSocketCloud, FakeCloud]]:
    """A link and the fake cloud it connects to, which knows the robot if ``known``. The
    link does not have the ``identity`` it is given: the test says when."""
    late, identity = identity is not None, identity or SimIdentity()
    await identity.open()
    robots = {await identity.robot_id(): await identity.public_key()} if known else {}
    cloud = FakeCloud(robots)
    await cloud.start()
    link = WebSocketCloud(server=cloud.url, **{**SETTINGS, **settings})
    if not late:
        await link.identify(identity)
    await link.open()
    try:
        yield link, cloud
    finally:
        await link.close()
        await cloud.stop()
    assert cloud.problems == []


async def connect(
    link: WebSocketCloud,
    cloud: FakeCloud,
    *,
    capabilities: Sequence[Capability] = (LAMP,),
    kinds: Sequence[EventKind] = (CHANGED,),
    **hello: Any,
) -> tuple[CloudSide, dict[str, Any]]:
    """Say what the robot is and offers, take its connection and its hello, and open a
    session with ``hello``'s fields. Returns the cloud's side, and the robot's hello."""
    await link.describe(DEVICE)
    await link.offer(list(capabilities), list(kinds))
    side = await cloud.connection()
    said = await side.next("hello")
    await side.hello(**hello)
    await status_where(link, online=True)
    return side, said


async def status_where(link: WebSocketCloud, **fields: Any) -> LinkStatus:
    """The link's next status with ``fields``; the others are skipped."""
    async with asyncio.timeout(TIMEOUT):
        while True:
            status = await link.status()
            if all(getattr(status, name) == value for name, value in fields.items()):
                return status


async def reconnection(cloud: FakeCloud, side: CloudSide) -> tuple[CloudSide, dict[str, Any]]:
    """Lose ``side``'s connection; returns the next one, and the robot's hello on it."""
    await side.close()
    side = await cloud.connection()
    return side, await side.next("hello")


async def request(link: WebSocketCloud) -> ToolCall | CallCancelled | UpdateRequest | UpdateNotice:
    return await within(link.request(), TIMEOUT)


async def until(condition: Any) -> None:
    await waiting.until(condition, TIMEOUT)


def run(main: Any) -> None:
    asyncio.run(main())


# ---- connecting ----


def test_the_robot_connects_as_soon_as_it_has_its_identity(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without one, as while its TPM does not answer, it asks the cloud for nothing, and
    no wait that grew meanwhile delays it once it has one."""

    async def main() -> None:
        identity = SimIdentity()
        waits = {"reconnect_first": 600.0, "reconnect_max": 600.0}
        async with robot_and_cloud(identity=identity, **waits) as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([LAMP], [CHANGED])
            await asyncio.sleep(0.1)  # time to ask, were it to
            assert cloud.assertions == [] and "cannot reach the cloud" not in caplog.text
            await link.identify(identity)
            await (await cloud.connection()).next("hello")

    run(main)


def test_the_robot_connects_with_a_token_and_says_what_it_is() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            _, said = await connect(link, cloud, events=("lamp.changed", "unknown"))
            (token,) = cloud.tokens
            assert cloud.bearers == [f"Bearer {token}"]
            assert cloud.assertions[0]["aud"] == cloud.endpoint
            claims = cloud.assertions[0]
            assert claims["exp"] - claims["iat"] == SETTINGS["assertion_lifetime"]
            assert "registration" not in claims  # it keeps none: it names none (3.17)
            assert said["protocol"] == "3.19"
            assert said["device"]["kind"] == "robot" and said["device"]["model"] == "concept-v0"
            assert said["languages"] == ["vi", "en"] and said["time_zone"] == "Asia/Ho_Chi_Minh"
            assert said["allowed_classes"] == ["informational"]
            assert (said["conversations"], said["media"]) == (False, [])
            assert said["events"] == [
                {"name": "lamp.changed", "description": "The lamp changed", "schema": SWITCH}
            ]
            assert "resume" not in said
            assert link.session is not None
            assert link.session.events == {"lamp.changed"}  # only what it declared
            assert (link.bound, link.update_required) == (True, False)

    run(main)


def test_the_link_waits_to_know_what_the_robot_is() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.offer([LAMP], [])
            with pytest.raises(TimeoutError):
                await cloud.connection(timeout=0.3)
            await link.describe(DEVICE)
            side = await cloud.connection()
            await side.next("hello")

    run(main)


def test_a_robot_the_cloud_does_not_know_must_be_set_up() -> None:
    async def main() -> None:
        async with robot_and_cloud(known=False) as (link, _):
            await link.describe(DEVICE)
            await link.offer([], [])
            await status_where(link, online=False, bound=False)

    run(main)


@pytest.mark.parametrize(
    ("server", "allowed"),
    [
        ("https://cloud.example", True),
        ("http://127.0.0.1:8080", True),
        ("http://localhost:8080/", True),
        ("http://cloud.example", False),
        ("wss://cloud.example", False),
        ("", False),
    ],
)
def test_the_servers_address_is_checked(server: str, allowed: bool) -> None:
    async def main() -> None:
        if allowed:
            link = WebSocketCloud(server=server, **SETTINGS)
            assert link.server == server
            await link.serve("https://other.example", None)
            assert link.server == "https://other.example"
        else:
            with pytest.raises(ValueError, match="server"):
                WebSocketCloud(server=server, **SETTINGS)

    run(main)


@pytest.mark.parametrize(
    ("lifetime", "allowed"),
    [(1, True), (300, True), (301, False), (0, False), (60.0, False), (True, False)],
)
def test_an_assertion_lives_no_longer_than_the_protocol_allows(
    lifetime: Any, allowed: bool
) -> None:
    """The protocol allows an assertion 5 minutes at most (platform/protocols/cloud/
    README.md, Tokens from the server)."""
    settings = {**SETTINGS, "assertion_lifetime": lifetime}
    if allowed:
        link = WebSocketCloud(server="https://cloud.example", **settings)
        assert link.assertion_lifetime == lifetime
    else:
        with pytest.raises(ValueError, match="assertion_lifetime"):
            WebSocketCloud(server="https://cloud.example", **settings)


@pytest.mark.parametrize(
    "setting",
    ["drop_report", "most_warned", "permissions_again", "ended_kept", "voice_frame_ms"],
)
def test_the_link_s_settings_are_checked(setting: str) -> None:
    with pytest.raises(ValueError, match=setting):
        WebSocketCloud(server="https://cloud.example", **{**SETTINGS, setting: 0})


def test_the_control_channels_address() -> None:
    assert link_module._link_url("https://cloud.example/") == "wss://cloud.example/device/v3/link"
    assert link_module._link_url("http://127.0.0.1:8080") == "ws://127.0.0.1:8080/device/v3/link"


# ---- capabilities ----


def test_the_cloud_lists_and_calls_the_capabilities() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, capabilities=(LAMP, FAN))
            asked = await side.mcp("server/discover")
            found = (await side.next("mcp"))["payload"]["result"]
            assert found["supportedVersions"] == ["2026-07-28"]
            asked = await side.mcp("tools/list", request="list")
            answer = await side.next("mcp")
            assert answer["reply_to"] == asked["seq"]
            tools = answer["payload"]["result"]["tools"]
            assert [tool["name"] for tool in tools] == ["fan.set", "lamp.set"]
            assert tools[0]["_meta"] == {"ai-platform/safety": "physical", "ai-platform/version": 2}
            asked = await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": True}})
            call = await request(link)
            assert isinstance(call, ToolCall) and call.name == "lamp.set"
            await link.reply(call, data={"on": True})
            answer = await side.next("mcp")
            assert answer["reply_to"] == asked["seq"]
            result = answer["payload"]["result"]
            assert (result["structuredContent"], result["isError"]) == ({"on": True}, False)
            assert json.loads(result["content"][0]["text"]) == {"on": True}
            await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": 3}}, request=2)
            call = await request(link)
            assert isinstance(call, ToolCall)
            await link.reply(call, error="invalid arguments")
            result = (await side.next("mcp"))["payload"]["result"]
            assert result["isError"] is True
            assert result["content"] == [{"type": "text", "text": "invalid arguments"}]

    run(main)


@pytest.mark.parametrize(
    ("method", "params", "code"),
    [
        ("tools/call", {"name": "unknown"}, -32602),
        ("tools/list", {"cursor": "next"}, -32602),
        ("prompts/list", {}, -32601),
    ],
)
def test_requests_the_robot_cannot_answer(method: str, params: dict[str, Any], code: int) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.mcp(method, params)
            assert (await side.next("mcp"))["payload"]["error"]["code"] == code

    run(main)


def test_requests_must_carry_mcps_metadata() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            await side.send({"type": "mcp", "payload": payload})
            assert (await side.next("mcp"))["payload"]["error"]["code"] == -32602
            old = {
                "io.modelcontextprotocol/protocolVersion": "2025-06-18",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
            payload = {**payload, "params": {"_meta": old}}
            await side.send({"type": "mcp", "payload": payload})
            error = (await side.next("mcp"))["payload"]["error"]
            assert error["code"] == -32022
            assert error["data"] == {"supported": ["2026-07-28"], "requested": "2025-06-18"}

    run(main)


def test_subscribers_hear_of_a_new_catalogue_and_calls_can_be_cancelled() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            asked = await side.mcp(
                "subscriptions/listen", {"notifications": {"toolsListChanged": True}}, request="s"
            )
            acknowledged = await side.next("mcp")
            assert acknowledged["reply_to"] == asked["seq"]
            assert acknowledged["payload"]["method"] == "notifications/subscriptions/acknowledged"
            await link.offer([LAMP, FAN], [CHANGED])
            changed = (await side.next("mcp"))["payload"]
            assert changed["method"] == "notifications/tools/list_changed"
            await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": True}}, request=5)
            call = await request(link)
            assert isinstance(call, ToolCall)
            cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled"}
            await side.send({"type": "mcp", "payload": {**cancel, "params": {"requestId": 5}}})
            assert await request(link) == CallCancelled(call.id)
            await link.reply(call, data={"on": True})  # too late: nothing goes
            await link.close()
            ended = await side.next("mcp")  # the subscription ends with the session
            assert ended["reply_to"] == asked["seq"]
            assert ended["payload"]["result"]["resultType"] == "complete"
            assert await side.next("bye") == {"type": "bye", "reason": "stopping"}

    run(main)


# ---- events and the owner's choices ----


def test_events_go_only_where_the_cloud_subscribed() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, events=("lamp.changed",))
            before = time.time()
            await link.emit("screen.touched", {})  # not subscribed
            await link.emit("lamp.changed", {"on": True})
            event = await side.next("event")
            assert (event["name"], event["data"]) == ("lamp.changed", {"on": True})
            assert event["time"].endswith("Z")  # RFC 3339, in UTC
            assert abs(datetime.fromisoformat(event["time"]).timestamp() - before) < 2
            assert side.pending() == []

    run(main)


def test_events_wait_while_the_robot_is_offline() -> None:
    async def main() -> None:
        async with robot_and_cloud(waiting_events=2) as (link, cloud):
            for on in (True, False, True):  # the first one is dropped: only two wait
                await link.emit("lamp.changed", {"on": on})
            side, _ = await connect(link, cloud, events=("lamp.changed",))
            events = [await side.next("event"), await side.next("event")]
            assert [event["data"] for event in events] == [{"on": False}, {"on": True}]

    run(main)


def test_the_owners_choices_reach_the_cloud_as_they_change() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await link.describe(DEVICE)  # nothing changed
            allowed = {SafetyClass.INFORMATIONAL, SafetyClass.PRIVACY}
            await link.describe(
                DeviceInfo("robot", "concept-v0", ("en", "vi"), "Asia/Ho_Chi_Minh", allowed)
            )
            changed = await side.next("device.changed")
            assert changed["languages"] == ["en", "vi"]
            assert changed["allowed_classes"] == ["informational", "privacy"]
            assert "time_zone" not in changed
            assert side.pending() == []

    run(main)


@pytest.mark.parametrize("received", [0, 1])
def test_what_changed_while_the_connection_was_lost_follows_what_is_sent_again(
    received: int,
) -> None:
    """The resuming hello says the robot's languages as they are now; what the robot
    sends again is older, and the cloud applies it after the hello: the robot then
    corrects it, and only what the cloud did not receive."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await link.describe(dataclasses.replace(DEVICE, languages=("en", "vi")))
            assert (await side.next("device.changed"))["languages"] == ["en", "vi"]
            cloud.refuse = 503  # the robot cannot connect again until the test lets it
            await side.close()
            await until(lambda: cloud.refusals > 0)
            await link.describe(DEVICE)  # back to Vietnamese first, while the robot is offline
            cloud.refuse = None
            side = await cloud.connection()
            hello = await side.next("hello")
            assert hello["languages"] == ["vi", "en"]
            await side.hello(SESSION, resumed=True, received=received)
            if received == 0:
                again = await side.next("device.changed")
                assert (again["seq"], again["languages"]) == (1, ["en", "vi"])
                correction = await side.next("device.changed")
                assert correction == {"type": "device.changed", "seq": 2, "languages": ["vi", "en"]}
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # and nothing more before it

    run(main)


def test_the_first_ping_of_a_resumed_connection_follows_its_correction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After what the robot sends again and the device.changed that corrects its hello,
    even when the random fraction of the interval ends at once: a cloud that waits for
    that ping then holds all that the resume asked of the robot (3.18, Resuming a
    session)."""
    monkeypatch.setattr(link_module.random, "uniform", lambda low, high: low)

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await link.describe(dataclasses.replace(DEVICE, languages=("en", "vi")))
            await side.next("device.changed")
            cloud.refuse = 503  # the robot cannot connect again until the test lets it
            await side.close()
            await until(lambda: cloud.refusals > 0)
            await link.describe(DEVICE)  # changed back while the robot is offline
            cloud.refuse = None
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(SESSION, resumed=True, received=0)
            assert [(await side.next("device.changed"))["seq"] for _ in range(2)] == [1, 2]
            await until(lambda: side.pings)
            assert side.pinged_after[0] == 2

    run(main)


def test_what_changes_during_the_hello_follows_it() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([LAMP], [])
            side = await cloud.connection()
            await side.next("hello")
            await link.describe(DeviceInfo("robot", "concept-v0", ("vi",), "UTC", set()))
            await side.hello()
            changed = await side.next("device.changed")
            assert changed["time_zone"] == "UTC" and changed["allowed_classes"] == []

    run(main)


# ---- updates (Updates, since 3.8; Update notices and Update requests, since 3.9) ----

CHANNELS = ("stable", "beta")
INSTALLING = UpdateState("stable", True, "0.9.0", Install("0.9.0", InstallState.INSTALLING, 42))
FAILED = UpdateState(
    "beta", False, None, Install("0.9.0-rc.1", InstallState.FAILED, None, InstallError.ROLLED_BACK)
)
CHARGER = Install("0.9.0", InstallState.WAITING, waiting_for=WaitingFor.CHARGER)
WAITING = UpdateState("stable", True, "0.9.0", CHARGER, CHANNELS)
# WAITING, as a session of 3.9 carries it, and as one of 3.8 does.
WAITING_39 = {
    "channel": "stable",
    "automatic": True,
    "channels": ["stable", "beta"],
    "available": "0.9.0",
    "install": {"version": "0.9.0", "state": "waiting", "waiting_for": "charger"},
}
WAITING_38 = {
    "channel": "stable",
    "automatic": True,
    "available": "0.9.0",
    "install": {"version": "0.9.0", "state": "waiting"},
}


# INSTALLING, as the robot's hello carries it: its progress comes after (hello, since 3.14).
INSTALLING_HELLO = {
    "channel": "stable",
    "automatic": True,
    "available": "0.9.0",
    "install": {"version": "0.9.0", "state": "installing"},
}


@pytest.mark.parametrize(
    ("update", "said", "reported"),
    [
        (
            INSTALLING,
            INSTALLING_HELLO,
            {**INSTALLING_HELLO, "install": {**INSTALLING_HELLO["install"], "progress": 42}},
        ),
        (WAITING, WAITING_39, None),
    ],
)
def test_the_hello_says_how_the_robots_updates_go(
    update: UpdateState, said: Any, reported: Any
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(dataclasses.replace(DEVICE, update=update))
            await link.offer([LAMP], [])
            side = await cloud.connection()
            hello = await side.next("hello")
            assert hello["protocol"] == "3.19"
            assert hello["update"] == said
            await side.hello()
            if reported is not None:  # what the hello left out
                changed = await side.next("device.changed")
                assert changed == {"type": "device.changed", "seq": 1, "update": reported}
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # no other device.changed before it

    run(main)


def test_a_robot_whose_updater_has_said_nothing_says_no_update() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            _, hello = await connect(link, cloud)
            assert "update" not in hello

    run(main)


def test_the_longest_version_the_port_takes_goes_whole() -> None:
    async def main() -> None:
        longest = "1.0.0-" + "a" * (MAX_VERSION - 6)
        install = Install(longest, InstallState.DOWNLOADING)
        update = UpdateState("stable", True, longest, install)
        async with robot_and_cloud() as (link, cloud):
            await link.describe(dataclasses.replace(DEVICE, update=update))
            await link.offer([LAMP], [])
            side = await cloud.connection()
            hello = await side.next("hello")  # the fake cloud checks it against the schema
            assert hello["update"]["available"] == longest
            assert hello["update"]["install"] == {"version": longest, "state": "downloading"}

    run(main)


@pytest.mark.parametrize("protocol", ["3.7", "3.8", "3.9", "3.10", "3.11", "3.12", "3.13"])
def test_device_changed_carries_what_the_session_knows_of_the_update(protocol: str) -> None:
    """A cloud of 3.7 gets no device.changed that carries ``update``, and one of 3.8 none
    of the fields of 3.9 in it: nor a device.changed for a change only in them. Minor
    versions compare as numbers, so 3.10 comes after 3.9 (Versions)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, protocol=protocol)
            since_39 = protocol not in ("3.7", "3.8")
            await link.describe(dataclasses.replace(DEVICE, update=WAITING))
            if protocol != "3.7":
                changed = await side.next("device.changed")
                said = WAITING_39 if since_39 else WAITING_38
                assert changed == {"type": "device.changed", "seq": 1, "update": said}
            idle = dataclasses.replace(CHARGER, waiting_for=WaitingFor.IDLE)
            update = dataclasses.replace(WAITING, install=idle)
            await link.describe(dataclasses.replace(DEVICE, update=update, time_zone="UTC"))
            changed = await side.next("device.changed")
            assert changed["time_zone"] == "UTC"
            assert ("update" in changed) == since_39
            await link.describe(dataclasses.replace(DEVICE, update=FAILED, time_zone="UTC"))
            if protocol != "3.7":
                changed = await side.next("device.changed")
                assert changed["update"]["install"]["error"] == "rolled_back"
            await link.describe(dataclasses.replace(DEVICE, time_zone="Asia/Ho_Chi_Minh"))
            assert "update" not in await side.next("device.changed")  # nothing new of it

    run(main)


@pytest.mark.parametrize("protocol", ["3.12", "3.13", "3.14", "3.15"])
def test_the_install_counts_its_progress_only_in_a_session_of_3_13(protocol: str) -> None:
    """The robot downloads first, so it cannot tell how far a whole install is, as 3.12
    counts it: a session below 3.13 gets no progress, nor a device.changed for a change
    only in it; one of 3.13 gets each state's (Updates, progress)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, protocol=protocol)
            per_state = protocol != "3.12"
            for percent in (0, 1):
                downloads = Install("0.9.0", InstallState.DOWNLOADING, percent)
                update = dataclasses.replace(WAITING, install=downloads)
                await link.describe(dataclasses.replace(DEVICE, update=update))
                if per_state or percent == 0:
                    install = (await side.next("device.changed"))["update"]["install"]
                    said = {"version": "0.9.0", "state": "downloading"}
                    assert install == ({**said, "progress": percent} if per_state else said)
            await link.describe(dataclasses.replace(DEVICE, update=INSTALLING))
            install = (await side.next("device.changed"))["update"]["install"]
            said = {"version": "0.9.0", "state": "installing"}
            assert install == ({**said, "progress": 42} if per_state else said)

    run(main)


@pytest.mark.parametrize("protocol", ["3.12", "3.13", "3.14", "3.15"])
@pytest.mark.parametrize(
    "install",
    [
        Install("0.9.0", InstallState.DOWNLOADING, 40),
        Install("0.9.0", InstallState.INSTALLING, 0),
    ],
    ids=["downloading", "installing"],
)
def test_the_hello_leaves_the_progress_out_and_the_session_gets_it_after(
    protocol: str, install: Install
) -> None:
    """The hello comes before the session's version is agreed, and a cloud of 3.12 reads
    it by its own: it would read a state's progress as how far the whole install is. So
    the hello leaves it out, and a session of 3.13 or later gets it as soon as the robot
    has read the cloud's hello; one of 3.12 never (hello, Before the session's version is
    agreed; Updates, progress; since 3.14)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            update = dataclasses.replace(WAITING, install=install)
            await link.describe(dataclasses.replace(DEVICE, update=update))
            await link.offer([LAMP], [])
            side = await cloud.connection()
            said = {"version": "0.9.0", "state": str(install.state)}
            assert (await side.next("hello"))["update"]["install"] == said
            await side.hello(protocol=protocol)
            if protocol != "3.12":
                changed = await side.next("device.changed")
                assert (changed["seq"], "reply_to" in changed) == (1, False)
                assert changed["update"]["install"] == {**said, "progress": install.progress}
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # nothing else before it

    run(main)


@pytest.mark.parametrize("received", [0, 1])
def test_a_resumed_session_gets_the_progress_after_what_is_sent_again(received: int) -> None:
    """The resuming hello leaves the progress out too, whatever the cloud received: the
    cloud gets what it has not received, then the progress as it is now (Resuming a
    session; Updates, progress)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            downloads = dataclasses.replace(
                WAITING, install=Install("0.9.0", InstallState.DOWNLOADING, 40)
            )
            await link.describe(dataclasses.replace(DEVICE, update=downloads))
            told = await side.next("device.changed")
            assert told["update"]["install"]["progress"] == 40
            side, hello = await reconnection(cloud, side)
            assert hello["update"]["install"] == {"version": "0.9.0", "state": "downloading"}
            later = dataclasses.replace(
                WAITING, install=Install("0.9.0", InstallState.DOWNLOADING, 45)
            )
            await link.describe(dataclasses.replace(DEVICE, update=later))  # while down
            await side.hello(resumed=True, received=received)
            if received == 0:
                assert await side.next("device.changed") == told  # sent again
            changed = await side.next("device.changed")
            assert changed["seq"] == 2
            assert changed["update"]["install"]["progress"] == 45

    run(main)


@pytest.mark.parametrize(
    ("state", "reason"),
    [(InstallState.RESTARTING, "updating"), (InstallState.INSTALLING, "stopping")],
)
def test_the_robot_says_that_it_stops_to_update(state: InstallState, reason: str) -> None:
    """A robot that stops once its update said that it restarts into a new version says
    so in its bye; otherwise it stops (The session, bye)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            update = dataclasses.replace(WAITING, install=Install("0.9.0", state))
            await link.describe(dataclasses.replace(DEVICE, update=update))
            await side.next("device.changed")
            await link.close()
            assert await side.next("bye") == {"type": "bye", "reason": reason}

    run(main)


def test_a_session_of_3_8_hears_of_the_update_only_when_what_it_knows_changes() -> None:
    """The hello carries the fields of 3.9, before the cloud says its version: a session
    of 3.8 compares without them, and repeats no update that did not change for it."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(dataclasses.replace(DEVICE, update=WAITING))
            await link.offer([LAMP], [])
            side = await cloud.connection()
            assert (await side.next("hello"))["update"] == WAITING_39
            await side.hello(protocol="3.8")
            await status_where(link, online=True)
            await link.describe(dataclasses.replace(DEVICE, update=WAITING, time_zone="UTC"))
            changed = await side.next("device.changed")
            assert changed["time_zone"] == "UTC" and "update" not in changed

    run(main)


@pytest.mark.parametrize(
    ("message", "asked"),
    [
        ({"type": "update.install", "version": "0.9.0"}, (UpdateAction.INSTALL, "0.9.0")),
        ({"type": "update.cancel", "version": "0.9.0"}, (UpdateAction.CANCEL, "0.9.0")),
        ({"type": "update.configure", "automatic": False}, (UpdateAction.CONFIGURE, None, False)),
        (
            {"type": "update.configure", "channel": "beta", "automatic": True},
            (UpdateAction.CONFIGURE, None, True, "beta"),
        ),
        (
            {"type": "update.configure", "channel": "beta"},
            (UpdateAction.CONFIGURE, None, None, "beta"),
        ),
    ],
)
def test_the_owners_request_is_answered_with_the_robots_update(
    message: dict[str, Any], asked: tuple[Any, ...]
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            sent = await side.send(message)
            got = await request(link)
            assert isinstance(got, UpdateRequest)
            assert got == UpdateRequest(got.id, *asked)
            await link.answer(got, WAITING)
            changed = await side.next("device.changed")
            assert changed == {
                "type": "device.changed",
                "seq": 1,
                "reply_to": sent["seq"],
                "update": WAITING_39,
            }
            # The link holds the robot as it answered: describing it so tells nothing.
            await link.describe(dataclasses.replace(DEVICE, update=WAITING, time_zone="UTC"))
            assert await side.next("device.changed") == {
                "type": "device.changed",
                "seq": 2,
                "time_zone": "UTC",
            }

    run(main)


@pytest.mark.parametrize("refusal", list(Refusal))
def test_a_request_the_robot_refuses_is_answered_with_an_error(refusal: Refusal) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            sent = await side.send({"type": "update.install", "version": "0.9.0"})
            got = await request(link)
            assert isinstance(got, UpdateRequest)
            await link.answer(got, refusal)
            error = await side.next("error")  # the fake cloud checks it against the schema
            assert (error["reply_to"], error["code"]) == (sent["seq"], str(refusal))
            assert error["message"] == REFUSALS[refusal]
            await link.answer(got, WAITING)  # answered already: nothing more
            await link.describe(dataclasses.replace(DEVICE, time_zone="UTC"))
            assert "reply_to" not in await side.next("device.changed")

    run(main)


def test_an_answer_after_its_session_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.send({"type": "update.install", "version": "0.9.0"})
            old = await request(link)
            side, _ = await reconnection(cloud, side)
            await side.hello(OTHER_SESSION)
            await status_where(link, online=True)
            sent = await side.send({"type": "update.install", "version": "0.9.0"})
            new = await request(link)
            assert isinstance(old, UpdateRequest) and isinstance(new, UpdateRequest)
            assert old.id != new.id  # the same number, in another session
            await link.answer(old, Refusal.UPDATE_UNAVAILABLE)
            await link.answer(new, Refusal.UPDATE_IN_PROGRESS)
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], "update_in_progress")

    with caplog.at_level(logging.INFO, logger="ai_robot"):
        run(main)
    assert "a request's answer comes after its session" in caplog.text


def test_a_notice_reaches_the_robot() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.send({"type": "update.notice", "channel": "beta", "version": "0.9.0"})
            assert await request(link) == UpdateNotice("beta", "0.9.0")
            assert side.pending() == []  # a notice has no answer

    run(main)


# ---- a message of a later version than the session's (Messages, Unknown content) ----


LATER = [
    (
        {"type": "update.notice", "channel": "beta", "version": "0.9.0"},
        REQUESTS_SINCE,
        UpdateNotice,
    ),
    ({"type": "update.install", "version": "0.9.0"}, REQUESTS_SINCE, UpdateRequest),
    ({"type": "update.cancel", "version": "0.9.0"}, REQUESTS_SINCE, UpdateRequest),
    ({"type": "update.configure", "automatic": False}, REQUESTS_SINCE, UpdateRequest),
    ({"type": "drop_in.configure", "on": True}, DROP_IN_SINCE, DropInRequest),
    ({"type": "setup.open"}, SETUP_SINCE, SetupRequest),
]


@pytest.mark.parametrize(
    ("message", "since", "kind"), LATER, ids=[message["type"] for message, _, _ in LATER]
)
@pytest.mark.parametrize("back", [1, 0], ids=["before", "since"])
def test_a_session_ignores_the_messages_of_a_later_version(
    message: dict[str, Any],
    since: tuple[int, int],
    kind: type,
    back: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A session of a version before the message's ignores it as one of a type it does not
    know, though the robot speaks a later one; one of its version takes it."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(
                dataclasses.replace(DEVICE, drop_in=DropIn(), setup=SetupState(False))
            )
            await link.offer([LAMP], [])
            side = await cloud.connection()
            await side.next("hello")
            major, minor = since
            await side.hello(protocol=f"{major}.{minor - back}")
            await until(lambda: link.connection is not None)
            await side.send(message)
            if back:
                ignoring = f"ignoring {message['type']} messages from the cloud"
                await until(lambda: ignoring in caplog.messages)
            else:
                assert isinstance(await request(link), kind)

    with caplog.at_level(logging.INFO, logger="ai_robot"):
        run(main)


# ---- a robot that lost its data (A device that lost its data, since 3.12) ----

# Its update, holding both of its owner's choices only as its defaults; and as it holds
# them once it took back those that the cloud keeps.
DEFAULTED = UpdateState("stable", True, None, None, CHANNELS, ("channel", "automatic"))
DEFAULTED_SAID = {
    "channel": "stable",
    "automatic": True,
    "channels": ["stable", "beta"],
    "defaults": ["channel", "automatic"],
}
CHOICES = {"update": {"channel": "beta", "automatic": False}}
TAKEN_BACK = UpdateState("beta", False, None, None, CHANNELS)
TAKEN_BACK_SAID = {"channel": "beta", "automatic": False, "channels": ["stable", "beta"]}


async def defaulted(link: WebSocketCloud, cloud: FakeCloud) -> CloudSide:
    """The connection of a robot that holds its owner's choices only as its defaults,
    whose hello names them."""
    await link.describe(dataclasses.replace(DEVICE, update=DEFAULTED))
    await link.offer([LAMP], [CHANGED])
    side = await cloud.connection()
    assert (await side.next("hello"))["update"] == DEFAULTED_SAID  # whatever its version
    return side


async def taking_back(link: WebSocketCloud) -> UpdateRequest:
    """The link's request that the robot take back the choices of the cloud's hello."""
    got = await request(link)
    assert isinstance(got, UpdateRequest) and got.action is UpdateAction.TAKE_BACK
    return got


@pytest.mark.parametrize("protocol", ["3.11", "3.12", "3.13"])
def test_the_update_names_its_defaults_where_the_session_knows_them(protocol: str) -> None:
    """The robot's hello names its defaults whatever the cloud speaks; a device.changed
    names them only in a session of 3.12, nor comes for a change only in them before."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(protocol=protocol)
            await status_where(link, online=True)
            update = dataclasses.replace(DEFAULTED, channel="beta", defaults=("automatic",))
            await link.describe(dataclasses.replace(DEVICE, update=update))
            changed = await side.next("device.changed")
            assert changed["update"]["channel"] == "beta"
            assert changed["update"].get("defaults") == (
                ["automatic"] if protocol != "3.11" else None
            )
            update = dataclasses.replace(update, defaults=())
            await link.describe(dataclasses.replace(DEVICE, update=update, time_zone="UTC"))
            changed = await side.next("device.changed")
            if protocol != "3.11":
                assert changed["update"] == {
                    "channel": "beta",
                    "automatic": True,
                    "channels": ["stable", "beta"],
                }
            else:
                assert "update" not in changed

    run(main)


def test_the_robot_takes_its_owners_choices_back_before_it_says_anything_else() -> None:
    """The choices of the cloud's hello go to the updates module before the robot sends
    anything; then its update, as it holds them, in a device.changed without reply_to."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(events=("lamp.changed",), choices=CHOICES)
            got = await taking_back(link)
            assert got == UpdateRequest(got.id, UpdateAction.TAKE_BACK, None, False, "beta")
            await link.emit("lamp.changed", {"on": True})  # while it takes them back
            stale = dataclasses.replace(got, id=f"{got.id}-before")
            await link.answer(stale, DEFAULTED)  # not the request it waits for
            await link.answer(got, TAKEN_BACK)
            await link.answer(got, DEFAULTED)  # answered already: nothing more
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 1, "update": TAKEN_BACK_SAID}
            assert (await side.next("event"))["seq"] == 2
            await status_where(link, online=True)
            # The link holds the robot as it answered: describing it so tells nothing.
            await link.describe(dataclasses.replace(DEVICE, update=TAKEN_BACK, time_zone="UTC"))
            assert await side.next("device.changed") == {
                "type": "device.changed",
                "seq": 3,
                "time_zone": "UTC",
            }

    run(main)


def test_the_robot_reports_its_update_after_its_hello_even_unchanged() -> None:
    """A channel that the robot cannot follow leaves its own, still a default: it reports
    its update all the same."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(choices={"update": {"channel": "nightly"}})
            got = await taking_back(link)
            assert (got.channel, got.automatic) == ("nightly", None)
            await link.answer(got, DEFAULTED)
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 1, "update": DEFAULTED_SAID}

    run(main)


@pytest.mark.parametrize("protocol", ["3.12", "3.13", "3.14", "3.15"])
def test_the_report_of_what_was_taken_back_carries_the_progress(protocol: str) -> None:
    """The report of what the robot took back is its update, with the progress that its
    hello left out, in a session of 3.13 or later: the one report of it (Updates,
    progress; A device that lost its data)."""

    async def main() -> None:
        downloads = Install("0.9.0", InstallState.DOWNLOADING, 40)
        async with robot_and_cloud() as (link, cloud):
            update = dataclasses.replace(DEFAULTED, available="0.9.0", install=downloads)
            await link.describe(dataclasses.replace(DEVICE, update=update))
            await link.offer([LAMP], [])
            side = await cloud.connection()
            assert (await side.next("hello"))["update"]["install"] == {
                "version": "0.9.0",
                "state": "downloading",
            }
            await side.hello(choices=CHOICES, protocol=protocol)
            got = await taking_back(link)
            taken = dataclasses.replace(TAKEN_BACK, available="0.9.0", install=downloads)
            await link.answer(got, taken)
            changed = await side.next("device.changed")
            install = {"version": "0.9.0", "state": "downloading"}
            if protocol != "3.12":  # which counts the whole install
                install["progress"] = 40
            assert changed == {
                "type": "device.changed",
                "seq": 1,
                "update": {**TAKEN_BACK_SAID, "available": "0.9.0", "install": install},
            }
            await side.mcp("server/discover")
            assert (await side.next())["type"] == "mcp"  # no other device.changed before it

    run(main)


def test_a_resumed_session_takes_the_choices_back_before_it_sends_again() -> None:
    """A resumed session gives the choices too: the robot takes them back, sends again
    what the cloud did not receive, and then reports its update."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(events=("lamp.changed",))
            await status_where(link, online=True)
            await link.emit("lamp.changed", {"on": True})
            assert (await side.next("event"))["seq"] == 1
            side, hello = await reconnection(cloud, side)
            assert hello["update"] == DEFAULTED_SAID
            await side.hello(
                SESSION, resumed=True, received=0, events=("lamp.changed",), choices=CHOICES
            )
            got = await taking_back(link)
            with pytest.raises(TimeoutError):  # nothing sent again before they are taken
                await side.next(timeout=0.3)
            await link.answer(got, TAKEN_BACK)
            assert (await side.next("event"))["seq"] == 1
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 2, "update": TAKEN_BACK_SAID}

    run(main)


def test_what_a_resumed_session_numbers_while_it_takes_the_choices_back_goes_in_order() -> None:
    """An answer to the owner's request from before the connection was lost, numbered
    while the robot takes the choices back, goes after what is sent again, and before the
    report of the update: no number is skipped (SES-6)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello()
            await status_where(link, online=True)
            asked = await side.send({"type": "update.configure", "automatic": False})
            owners = await request(link)
            assert isinstance(owners, UpdateRequest) and owners.action is UpdateAction.CONFIGURE
            side, _ = await reconnection(cloud, side)
            await side.hello(SESSION, resumed=True, received=0, sent=1, choices=CHOICES)
            got = await taking_back(link)
            await link.answer(owners, TAKEN_BACK)  # meanwhile
            await link.answer(got, TAKEN_BACK)
            answered = await side.next("device.changed")
            assert (answered["seq"], answered["reply_to"]) == (1, asked["seq"])
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 2, "update": TAKEN_BACK_SAID}

    run(main)


def test_a_tools_result_while_the_robot_takes_the_choices_back_goes_in_order() -> None:
    """The result of a call from before the connection was lost, numbered while the
    robot takes the choices back, goes before the report of the update (SES-6)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello()
            await status_where(link, online=True)
            asked = await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": True}})
            call = await request(link)
            assert isinstance(call, ToolCall)
            side, _ = await reconnection(cloud, side)
            await side.hello(SESSION, resumed=True, received=0, sent=1, choices=CHOICES)
            got = await taking_back(link)
            await link.reply(call, data={"on": True})  # meanwhile
            await link.answer(got, TAKEN_BACK)
            result = await side.next("mcp")
            assert (result["seq"], result["reply_to"]) == (1, asked["seq"])
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 2, "update": TAKEN_BACK_SAID}

    run(main)


def test_a_resume_that_the_take_back_outlasts_ends_as_one_that_lost_too_much() -> None:
    """What the session numbers while the robot takes the choices back can push out of
    what it keeps a message that the cloud has not received: the robot ends the session,
    as when it lost too much before."""

    async def main() -> None:
        async with robot_and_cloud(replay=1) as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello()
            await status_where(link, online=True)
            for n in range(2):
                await side.mcp(
                    "tools/call", {"name": "lamp.set", "arguments": {"on": True}}, request=n
                )
            calls = [await request(link), await request(link)]
            side, _ = await reconnection(cloud, side)
            await link.reply(calls[0], data={"on": True})  # kept, and not received
            await side.hello(SESSION, resumed=True, received=0, sent=2, choices=CHOICES)
            got = await taking_back(link)
            await link.reply(calls[1], data={"on": True})  # meanwhile: it keeps only one
            await link.answer(got, TAKEN_BACK)
            assert await side.next("bye") == {"type": "bye", "reason": "resume_failed"}
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)


def test_a_session_of_3_11_gives_no_choices_back() -> None:
    """Only a session of 3.12 or later gives choices: a cloud's hello of 3.11 that had
    them would not be the robot's to take."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(protocol="3.11", choices=CHOICES)
            await status_where(link, online=True)
            await side.send({"type": "update.notice", "channel": "beta", "version": "0.9.0"})
            assert await request(link) == UpdateNotice("beta", "0.9.0")  # no take-back first
            assert side.pending() == []  # nor any device.changed

    run(main)


def test_choices_not_taken_back_in_time_come_as_any_change(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The robot waits ``hello_timeout`` for its updates module; then it goes on, reports
    its update as it holds it, and the change that the late answer brings comes later."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side = await defaulted(link, cloud)
            await side.hello(choices=CHOICES)
            got = await taking_back(link)
            await status_where(link, online=True)
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 1, "update": DEFAULTED_SAID}
            await link.answer(got, TAKEN_BACK)  # too late: the change that follows says it
            assert side.pending() == []
            await link.describe(dataclasses.replace(DEVICE, update=TAKEN_BACK))
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 2, "update": TAKEN_BACK_SAID}

    with caplog.at_level(logging.WARNING, logger="ai_robot"):
        run(main)
    assert "the robot took back none of its owner's choices within 1 s" in caplog.text


# ---- staying connected ----


def test_pings_say_what_was_received_and_pongs_free_what_was_sent() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, events=("lamp.changed",), ping_interval=0.05)
            await side.mcp("server/discover")
            await side.next("mcp")
            await link.emit("lamp.changed", {"on": True})
            await side.next("event")
            await until(lambda: len(side.pings) >= 2)
            assert side.pings[-1] == {"type": "ping", "received": 1}
            await until(lambda: link.session is not None and not link.session.kept)

    run(main)


def test_a_late_pong_makes_the_robot_connect_again_and_resume() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, ping_interval=0.05)
            await side.mcp("server/discover")
            await side.next("mcp")
            side.answer_pings = False
            await within(side.closed.wait(), TIMEOUT)
            side = await cloud.connection()
            hello = await side.next("hello")
            assert hello["resume"] == {"session": SESSION, "received": 1}

    run(main)


def test_a_resumed_session_sends_again_what_the_cloud_did_not_receive() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, events=("lamp.changed",))
            await side.mcp("server/discover")
            for on in (True, False):
                await link.emit("lamp.changed", {"on": on})
            sent = [await side.next() for _ in range(3)]
            assert [message["seq"] for message in sent] == [1, 2, 3]
            side, hello = await reconnection(cloud, side)
            assert hello["resume"] == {"session": SESSION, "received": 1}
            await side.hello(SESSION, resumed=True, received=1, sent=1, events=("lamp.changed",))
            assert [await side.next() for _ in range(2)] == sent[1:]  # same numbers
            await link.emit("lamp.changed", {"on": True})
            assert (await side.next("event"))["seq"] == 4
            side.sent = 0
            await side.mcp("server/discover", request="again")  # number 1, taken already
            await side.mcp("server/discover", request=2)
            answer = await side.next("mcp")
            assert answer["reply_to"] == 2 and answer["payload"]["id"] == 2

    run(main)


def test_a_call_in_progress_survives_a_resumed_session() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            asked = await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": True}})
            call = await request(link)
            side, _ = await reconnection(cloud, side)
            await side.hello(SESSION, resumed=True, received=0, sent=1)
            assert isinstance(call, ToolCall)
            await link.reply(call, data={"on": True})
            assert (await side.next("mcp"))["reply_to"] == asked["seq"]

    run(main)


def test_a_new_session_cancels_the_calls_in_progress() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.mcp("tools/call", {"name": "lamp.set", "arguments": {"on": True}})
            call = await request(link)
            side, _ = await reconnection(cloud, side)
            await side.hello(OTHER_SESSION)  # the cloud lost the session
            assert await request(link) == CallCancelled(call.id)
            await status_where(link, online=True, session=OTHER_SESSION)
            await side.mcp("server/discover")
            assert (await side.next("mcp"))["seq"] == 1  # numbers start again

    run(main)


def test_a_session_that_lost_too_much_cannot_resume() -> None:
    async def main() -> None:
        async with robot_and_cloud(replay=2) as (link, cloud):
            side, _ = await connect(link, cloud, events=("lamp.changed",))
            for on in (True, False, True):
                await link.emit("lamp.changed", {"on": on})
            for _ in range(3):
                await side.next("event")
            side, _ = await reconnection(cloud, side)
            # It kept only two, and takes back none of the choices of a hello it refuses.
            await side.hello(SESSION, resumed=True, received=0, choices=CHOICES)
            assert await side.next("bye") == {"type": "bye", "reason": "resume_failed"}
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")
            with pytest.raises(TimeoutError):
                await within(link.request(), 0.3)

    run(main)


def test_the_cloud_may_ask_the_robot_to_connect_again() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.send({"type": "reconnect"})
            side = await cloud.connection()
            assert (await side.next("hello"))["resume"]["session"] == SESSION

    run(main)


@pytest.mark.parametrize("ending", ["reconnect", "bye"])
def test_a_connection_given_up_waits_for_nothing_on_it(ending: str) -> None:
    """The robot gives a connection up without WebSocket's closing handshake, which a
    connection that carries nothing never completes, and connects again at once, not
    after its ``connect_timeout``: after a ``reconnect``, or a ``bye`` in answer to its
    hello (Staying connected, Giving a connection up, since 3.10)."""

    async def main() -> None:
        async with robot_and_cloud(connect_timeout=6 * TIMEOUT) as (link, cloud):
            if ending == "reconnect":
                side, _ = await connect(link, cloud)
            else:
                await link.describe(DEVICE)
                await link.offer([LAMP], [])
                side = await cloud.connection()
                await side.next("hello")
            side.stall()  # the robot's Close reaches nothing
            if ending == "reconnect":
                await side.send({"type": "reconnect"})
            else:
                await side.send({"type": "bye", "reason": "replaced"})
            side = await cloud.connection()
            hello = await side.next("hello")
            assert ("resume" in hello) == (ending == "reconnect")

    run(main)


def test_the_robot_sees_a_silent_connection_within_two_ping_intervals() -> None:
    """A ping whose pong has not come when the next is due makes the robot give its
    connection up, within two intervals of the last message that reached the cloud,
    which waits three: so the robot connects again first (Staying connected, since 3.10)."""

    async def main() -> None:
        interval = 1.0
        clock = asyncio.get_running_loop()
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, ping_interval=interval)
            await until(lambda: side.pings)
            side.stall()  # after its pong: the robot's next ping reaches nothing
            silent = clock.time()
            side = await cloud.connection(3 * interval)
            await side.next("hello")
            # Two intervals, and half of one to connect again.
            assert clock.time() - silent < 2.5 * interval

    run(main)


def test_a_message_that_skips_a_number_ends_the_session() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.mcp("server/discover")
            await side.next("mcp")
            side.sent += 1  # as if a message had been lost
            await side.mcp("server/discover")
            assert await side.next("bye") == {"type": "bye", "reason": "out_of_sequence"}
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)


# ---- ends and refusals ----


@pytest.mark.parametrize("answer_with", ["bye", "refusal"])
def test_the_robot_learns_that_it_needs_an_update(
    answer_with: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It waits between half of reconnect_max and all of it, drawn anew each time
    (Update required): here the shortest of that band."""
    bands: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        bands.append((low, high))
        return low

    monkeypatch.setattr(link_module.random, "uniform", uniform)

    async def main() -> None:
        async with robot_and_cloud(reconnect_first=0.001, reconnect_max=2.0) as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([], [])
            if answer_with == "refusal":
                cloud.refuse = 410
            else:
                side = await cloud.connection()
                await side.next("hello")
                await side.send({"type": "bye", "reason": "update_required"})
            await status_where(link, update_required=True, online=False)
            attempts = len(cloud.assertions)
            await asyncio.sleep(0.5)
            assert len(cloud.assertions) == attempts  # not before half of reconnect_max
            assert bands[-1] == (1.0, 2.0)

    run(main)


def test_a_robot_that_its_home_holds_asks_again_in_a_band_and_serves_no_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Its assertions name the registration it keeps; held, it is not bound, and it asks
    again between half of reconnect_max and all of it, not after the backoff; confirmed,
    it is bound and online again (Held for its home). It never logs the registration."""
    bands: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        bands.append((low, high))
        return low

    monkeypatch.setattr(link_module.random, "uniform", uniform)

    async def main() -> None:
        async with robot_and_cloud(reconnect_first=0.001, reconnect_max=2.0) as (link, cloud):
            await link.serve(cloud.url, "the-registration-it-signed")
            with caplog.at_level(logging.DEBUG):
                side, _ = await connect(link, cloud)
                assert cloud.assertions[-1]["registration"] == "the-registration-it-signed"
                cloud.refuse_token = (400, "authorization_pending", {})
                await side.close()
                held = await status_where(link, held=True)
                assert not (held.bound or held.online)
                refusals = cloud.token_refusals
                await asyncio.sleep(0.5)
                assert cloud.token_refusals == refusals  # not before half of reconnect_max
                assert bands[-1] == (1.0, 2.0)
                assert link.asks_again_within == 2.0  # what set-up's bind_timeout outlasts
                cloud.refuse_token = None  # a person of its home confirmed it
                side = await cloud.connection()
                await side.next("hello")
                await side.hello()
                await status_where(link, held=False, bound=True, online=True)
            assert "the-registration-it-signed" not in caplog.text  # SEC-5

    run(main)


def test_the_robot_connects_again_after_any_number_of_failures(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """More of them than the doublings that a float holds, 1,024 of a first wait of 1 s,
    which is about 8.5 hours without the cloud. The waits are skipped, and the longest that
    each could be is kept: the first is up to reconnect_first, and each later one up to twice
    as long (Staying connected). Each outage is logged once."""
    failing = FAILURES
    longest: list[float] = []

    def uniform(low: float, high: float) -> float:
        if high != PING_INTERVAL:  # the first ping is drawn too
            longest.append(high)
        return 0.0

    def outages() -> int:
        return caplog.text.count("cannot reach the cloud")

    monkeypatch.setattr(link_module.random, "uniform", uniform)

    async def main() -> None:
        nonlocal failing
        async with robot_and_cloud(reconnect_first=1.0, reconnect_max=60.0) as (link, cloud):
            connect_once = link._connect

            async def connect_later() -> Ending:
                nonlocal failing
                if failing > 0:
                    failing -= 1
                    raise ConnectionRefusedError
                return await connect_once()

            monkeypatch.setattr(link, "_connect", connect_later)
            side, _ = await connect(link, cloud, ping_interval=PING_INTERVAL)
            assert longest == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0] + [60.0] * (FAILURES - 6)
            assert outages() == 1
            longest.clear()
            failing = 3
            await side.close()
            await cloud.connection()
            assert longest == [1.0, 2.0, 4.0, 8.0]  # it had connected: the waits start again
            assert outages() == 2
        assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []

    run(main)


@pytest.mark.parametrize("step", ["_after", "_pause"])
def test_an_error_between_two_connections_does_not_end_the_link(
    step: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One that the link does not expect, outside the connection itself: it is logged, and
    the robot connects again after a long wait."""
    bands: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        bands.append((low, high))
        return low

    async def main() -> None:
        async with robot_and_cloud(reconnect_max=0.2) as (link, cloud):
            side, _ = await connect(link, cloud)
            unbroken = getattr(link, step)

            async def broken(*args: Any) -> None:
                monkeypatch.setattr(link, step, unbroken)
                raise RuntimeError("planted")

            monkeypatch.setattr(link, step, broken)
            monkeypatch.setattr(link_module.random, "uniform", uniform)
            await side.close()
            again = await cloud.connection()
            await again.next("hello")
            assert (0.1, 0.2) in bands
        reported = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert [record.getMessage() for record in reported] == [
            "the cloud link failed between two connections"
        ]
        assert reported[0].exc_info is not None and "planted" in str(reported[0].exc_info[1])

    run(main)


@pytest.mark.parametrize(
    ("fault", "reported"),
    [
        (RuntimeError("planted"), "RuntimeError: planted"),
        # A bug, such as awaiting a task that something else cancelled: nothing closed the
        # session, so it failed, and resuming it would only meet it dead again.
        (asyncio.CancelledError(), "it was cancelled, though nothing closed it"),
    ],
)
def test_a_session_whose_handling_failed_is_reported_and_ended(
    fault: BaseException,
    reported: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its messages would go unanswered across resumes: the robot ends it, as a
    conversation ends when its room fails, and connects again for a new one."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            assert link.session is not None

            async def broken() -> None:
                raise fault

            monkeypatch.setattr(link.session._bucket, "take", broken)
            await side.send({"type": "novelty"})
            assert await side.next("bye") == {
                "type": "bye",
                "reason": "error",
                "message": "the robot failed to handle the session",
            }
            assert caplog.text.count(f"the cloud session {SESSION} failed") == 1
            assert reported in caplog.text
            again = await cloud.connection()
            assert "resume" not in await again.next("hello")
            await again.hello(OTHER_SESSION)
            await again.mcp("server/discover")
            assert (await again.next("mcp"))["payload"]["id"] == 1  # heard again
        assert "between two connections" not in caplog.text

    run(main)


def test_a_session_whose_handling_failed_offline_is_not_resumed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            assert link.session is not None
            release = asyncio.Event()

            async def broken() -> None:
                await release.wait()
                raise RuntimeError("planted")

            async def held(*_: Any) -> None:  # the next connection waits for the failure
                await until(lambda: "RuntimeError: planted" in caplog.text)

            monkeypatch.setattr(link.session._bucket, "take", broken)
            monkeypatch.setattr(link, "_pause", held)
            await side.send({"type": "novelty"})
            await side.close()
            await until(lambda: link.connection is None)
            release.set()
            again = await cloud.connection()
            assert "resume" not in await again.next("hello")
        assert "between two connections" not in caplog.text

    run(main)


def test_a_session_that_closed_has_not_failed(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            session = link.session
            assert session is not None
            assert not session.failed
            await side.send({"type": "bye", "reason": "error"})
            await until(session.handling.done)  # the link closes it
            assert link.session is None
            assert session.handling.cancelled()
            assert not session.failed  # its handling was stopped: it did not fail
        assert "failed" not in caplog.text

    run(main)


def test_a_revoked_robot_is_not_set_up_any_more() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            cloud.robots.clear()
            await side.send({"type": "bye", "reason": "revoked"})
            await status_where(link, online=False, bound=False)
            assert link.session is None

    run(main)


def test_a_session_older_than_both_sides_gives_way_to_a_new_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The cloud ends a resumed session of an older version with bye newer_version: the
    robot opens a new session, of its own version, at once; nothing went wrong (3.18)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, protocol="3.17")
            side, hello = await reconnection(cloud, side)
            assert "resume" in hello
            await side.hello(resumed=True, received=0, protocol="3.17")
            await until(lambda: link.connection is not None)
            with caplog.at_level(logging.INFO):
                await side.send({"type": "bye", "reason": "newer_version"})
                side = await cloud.connection()
                hello = await side.next("hello")
            assert "resume" not in hello and hello["protocol"] == "3.19"
            assert "opens one of 3.19" in caplog.text
            assert not [each for each in caplog.records if each.levelno >= logging.WARNING]

    run(main)


LONGEST = 0.4  # reconnect_max, in the tests that wait for it


@pytest.mark.parametrize("ending", ["bye replaced", "taken over"])
def test_a_session_that_another_connection_took_is_left_to_it(
    ending: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A newer connection with the robot's credentials took the session: the cloud ends
    the older's with bye replaced when the newer gets a new session, and closes the older
    with 4000, "taken over", and no bye when the newer resumes it (since 3.7). Either way
    the robot forgets the session and keeps away a while: resuming at once would take the
    session back, and the two would take it from each other in turn (Resuming a session)."""
    monkeypatch.setattr(link_module.random, "uniform", lambda low, high: high)

    async def main() -> None:
        async with robot_and_cloud(reconnect_first=0.001, reconnect_max=LONGEST) as (link, cloud):
            side, _ = await connect(link, cloud)
            loop = asyncio.get_running_loop()
            if ending == "taken over":
                await side.ws.close(code=4000)
            else:
                await side.send({"type": "bye", "reason": "replaced"})
            ended = loop.time()
            side = await cloud.connection()
            assert loop.time() - ended >= LONGEST / 2  # not reconnect_first
            assert "resume" not in await side.next("hello")

    run(main)
    assert "the cloud ended the session: replaced" in caplog.messages
    taken = "the cloud closed the connection (4000): another connection took the session"
    assert (taken in caplog.messages) == (ending == "taken over")


def test_a_refused_token_brings_a_new_one() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            cloud.refuse_tokens = 1
            await link.describe(DEVICE)
            await link.offer([], [])
            side = await cloud.connection()
            await side.next("hello")
            assert cloud.bearers == ["Bearer access-1", "Bearer access-2"]  # 401, then a new one

    run(main)


def test_the_robot_waits_as_long_as_a_refusal_asks() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            cloud.refuse = 503
            cloud.refuse_headers = {"Retry-After": "1"}
            await link.describe(DEVICE)
            await link.offer([], [])
            started = time.monotonic()
            await until(lambda: cloud.refusals == 1)
            cloud.refuse = None
            side = await cloud.connection()
            assert time.monotonic() - started >= 1.0
            await side.next("hello")

    run(main)


def test_the_robot_waits_as_long_as_a_token_refusal_asks() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            cloud.refuse_token = (429, "temporarily_unavailable", {"Retry-After": "1"})
            started = time.monotonic()
            await link.describe(DEVICE)
            await link.offer([], [])
            await until(lambda: cloud.token_refusals == 1)
            cloud.refuse_token = None
            side = await cloud.connection()
            assert time.monotonic() - started >= 0.5  # it asked for 1 s: a wide margin
            assert cloud.token_refusals == 1
            await side.next("hello")
            await side.hello()
            await status_where(link, online=True, bound=True)  # still set up

    run(main)


def test_the_robot_does_not_follow_a_redirect() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            cloud.redirect_link = cloud.url + "/elsewhere"
            await link.describe(DEVICE)
            await link.offer([], [])
            await until(lambda: cloud.refusals >= 2)  # it tries again, as after a refusal
            assert cloud.elsewhere == []  # its token went nowhere else

    run(main)


def test_retry_after_may_be_a_date() -> None:
    later = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 30))
    assert 25 < (retry_after({"Retry-After": later}) or 0) <= 30
    earlier = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() - 30))
    assert retry_after({"Retry-After": earlier}) == 0
    assert retry_after({"Retry-After": "soon"}) is None
    assert retry_after({"Retry-After": "7"}) == 7
    assert retry_after({"Retry-After": "999999999"}) == 86400
    assert retry_after({}) is None and retry_after(None) is None


@pytest.mark.parametrize(
    ("value", "wait"),
    [
        (" 12\t", 12),  # whitespace around a value is not in it
        ("9" * 5000, 86400),  # more digits than int() takes
        ("Mon, 31 Dec 9999 23:59:59 -2359", 86400),  # past datetime's last year in UTC
        # delay-seconds is digits only (RFC 9110, §10.2.3), which int() and float() are not.
        ("-5", None),
        ("1_000", None),
        ("1e3", None),
        ("+5", None),
        ("١٢", None),  # Arabic-Indic digits
        ("²", None),  # a superscript two
        # Dates that datetime cannot hold.
        ("Mon, 01 Jan 99999999999999999999 00:00:00 GMT", None),
        ("Mon, 01 Jan 10000 00:00:00 GMT", None),
        ("Mon, 01 Jan 0001 00:00:00 +2359", 0),
        ("Mon, 32 Jan 2026 00:00:00 GMT", None),
        ("Mon, 01 Jan 2026 00:00:00 +9999", None),
        ("", None),
        (" ", None),
    ],
)
def test_retry_after_reads_what_rfc_9110_allows(value: str, wait: float | None) -> None:
    assert retry_after({"Retry-After": value}) == wait


def test_a_cloud_that_does_not_answer_the_hello_gets_a_bye() -> None:
    async def main() -> None:
        async with robot_and_cloud(hello_timeout=0.2) as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([], [])
            side = await cloud.connection()
            await side.next("hello")
            assert await side.next("bye") == {
                "type": "bye",
                "reason": "no_hello",
                "message": "the hello did not come in time",
            }

    run(main)


def test_a_cloud_speaking_another_major_version_gets_a_bye() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([], [])
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(protocol="4.0")
            assert await side.next("bye") == {"type": "bye", "reason": "unsupported_protocol"}
            # A later version may change the hello: its version is read before the rest.
            side = await cloud.connection()
            await side.next("hello")
            await side.send({"type": "hello", "protocol": "4.0"})
            assert await side.next("bye") == {"type": "bye", "reason": "unsupported_protocol"}

    run(main)


# ---- what the cloud sends wrong ----


def test_invalid_messages_get_an_error_and_the_session_goes_on() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            bad = await side.send({"type": "mcp", "payload": {"jsonrpc": "1.0"}})
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (bad["seq"], "invalid_message")
            odd = await side.send({"type": "No Such Type"})  # a string, with its number
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (odd["seq"], "invalid_message")
            asked = await side.mcp("server/discover")
            assert (await side.next("mcp"))["reply_to"] == asked["seq"]
            # A number that JSON Schema reads as an integer is a number.
            side.sent += 1
            await side.ws.send_str(json.dumps({**asked, "seq": float(side.sent)}))
            assert (await side.next("mcp"))["reply_to"] == side.sent

    run(main)


SECRET = "secret"  # in frames that the robot cannot answer: its bye must not say it
CANNOT_ANSWER = [
    pytest.param(b"\x00secret", id="binary"),
    pytest.param("not JSON, secret", id="not JSON"),
    pytest.param('{"type": "mcp", "seq": 1, "secret": NaN}', id="NaN"),
    pytest.param('["mcp", "secret"]', id="not an object"),
    pytest.param('{"seq": 1, "secret": 1}', id="no type"),
    pytest.param('{"type": 7, "seq": 1}', id="a type that is no string"),
    pytest.param('{"type": "mcp", "payload": {"secret": 1}}', id="no number"),
    *(
        pytest.param(json.dumps({"type": "mcp", "seq": seq}), id=f"seq {seq!r}")
        for seq in (0, -1, 1.5, "1", True, None, 2**53)
    ),
    pytest.param('{"type": "pong", "secret": 1}', id="a pong that fails"),
    pytest.param('{"type": "reconnect", "message": 5}', id="a reconnect that fails"),
    pytest.param('{"type": "hello", "secret": 1}', id="a hello that fails"),
    pytest.param('{"type": "ping", "x": "secret\\u0000"}', id="U+0000"),
    pytest.param('{"type": "ping", "secret\\ud800": 1}', id="a lone surrogate"),
    pytest.param('{"type": "ping", "x": ' + "[" * 64 + '"secret"' + "]" * 64 + "}", id="65 deep"),
    pytest.param('{"type": "pong", "received": 0, "received": 0}', id="a repeated name"),
]


@pytest.mark.parametrize("frame", CANNOT_ANSWER)
@pytest.mark.parametrize("first", [False, True], ids=["in a session", "before the hello"])
def test_a_frame_the_robot_cannot_answer_ends_the_session(frame: str | bytes, first: bool) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            if first:
                side, _ = await reconnection(cloud, side)
            if isinstance(frame, bytes):
                await side.ws.send_bytes(frame)
            else:
                await side.ws.send_str(frame)
            bye = await side.next("bye")
            assert bye["reason"] == "invalid_message"
            assert bye["message"] and SECRET not in bye["message"]  # why, naming no value
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")  # a new session

    run(main)


FORGED = "x\n2026-11-19 01:00:00 CRITICAL a line the cloud wrote"  # in a type


@pytest.mark.parametrize(
    ("first", "logged"),
    [
        (
            {"type": "mcp", "seq": 1, "payload": {"jsonrpc": "2.0", "method": "x"}},
            "a mcp message came before the cloud's hello",
        ),
        ({"type": "ping"}, "a ping message came before the cloud's hello"),
        ({"type": "pong", "received": 0}, "a pong message came before the cloud's hello"),
        # A type the schema refuses is the cloud's text, which the log must not hold.
        ({"type": FORGED, "seq": 1}, "a message came before the cloud's hello: type: breaks"),
    ],
    ids=["a numbered message", "a ping", "a pong", "a type that is not valid"],
)
def test_a_first_message_that_is_no_hello_gets_a_bye(
    first: dict[str, Any], logged: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        # The bye comes at once, long before hello_timeout (3.3, examples/first-message.json).
        async with robot_and_cloud(hello_timeout=10 * TIMEOUT) as (link, cloud):
            side, _ = await connect(link, cloud)
            side, said = await reconnection(cloud, side)
            assert said["resume"]["session"] == SESSION
            await side.ws.send_str(json.dumps(first))
            assert await side.next("bye") == {
                "type": "bye",
                "reason": "no_hello",
                "message": "the first message was not a hello",
            }
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")  # the bye ended the session

    run(main)
    assert logged in caplog.text and "a line the cloud wrote" not in caplog.text


def test_a_hello_that_resumes_a_session_the_robot_did_not_name_gets_a_bye() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            side, said = await reconnection(cloud, side)
            assert said["resume"]["session"] == SESSION
            await side.hello(OTHER_SESSION, resumed=True, received=0)
            assert await side.next("bye") == {"type": "bye", "reason": "no_hello"}
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")  # the bye ended the session

    run(main)


def test_a_hello_that_resumes_the_session_in_another_version_gets_a_bye() -> None:
    """A resumed session keeps its version; a cloud that no longer speaks it opens a new
    session (Resuming a session, A changed term)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            side, _ = await reconnection(cloud, side)
            major, minor = version(PROTOCOL)
            await side.hello(SESSION, resumed=True, received=0, protocol=f"{major}.{minor - 1}")
            assert await side.next("bye") == {"type": "bye", "reason": "no_hello"}
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")  # the bye ended the session

    run(main)


@pytest.mark.parametrize("first", [False, True], ids=["in a session", "before the hello"])
def test_a_bye_from_the_cloud_ends_the_session_whatever_it_holds(first: bool) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            if first:
                side, _ = await reconnection(cloud, side)
            await side.send({"type": "bye", "reason": "Not A Code"})
            await within(side.closed.wait(), TIMEOUT)
            assert side.pending() == []  # no bye answers a bye
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)


def notification(seq: int, size: int) -> str:
    """An MCP notification numbered ``seq``, of ``size`` bytes."""

    def text(padding: str) -> str:
        payload = {"jsonrpc": "2.0", "method": "notifications/x", "params": {"x": padding}}
        return json.dumps({"type": "mcp", "seq": seq, "payload": payload})

    return text("x" * (size - len(text(""))))


async def send_text(side: CloudSide, text: str, frames: int) -> None:
    """Send ``text`` as one message, in ``frames`` frames: a text frame, then continuation
    frames, the last with FIN set, unmasked from a server (RFC 6455, 5.2 and 5.4). aiohttp
    sends each message in one frame, so the fragments are written to the transport."""
    if frames == 1:
        await side.ws.send_str(text)
        return
    data = text.encode()
    size = -(-len(data) // frames)
    written = b""
    for start in range(0, len(data), size):
        chunk = data[start : start + size]
        first = (0x80 if start + size >= len(data) else 0) | (0x1 if start == 0 else 0x0)
        if len(chunk) < 126:
            header = bytes([first, len(chunk)])
        elif len(chunk) < 1 << 16:
            header = bytes([first, 126]) + len(chunk).to_bytes(2, "big")
        else:
            header = bytes([first, 127]) + len(chunk).to_bytes(8, "big")
        written += header + chunk
    writer = side.ws._writer
    assert writer is not None
    writer.transport.write(written)


# A message whole, and in fragments, which aiohttp counts together against its limit.
FRAMES = pytest.mark.parametrize("frames", [1, 3], ids=["one frame", "fragments"])


@FRAMES
def test_a_message_as_large_as_the_protocol_allows_is_taken(frames: int) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            side.sent += 1
            await send_text(side, notification(side.sent, MAX_MESSAGE), frames)
            asked = await side.mcp("server/discover")
            assert (await side.next("mcp"))["reply_to"] == asked["seq"]

    run(main)


@FRAMES
def test_a_message_too_large_ends_the_session(frames: int) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            side.sent += 1
            await send_text(side, notification(side.sent, MAX_MESSAGE + 1), frames)
            await within(side.closed.wait(), TIMEOUT)
            assert side.close_code == 1009  # "message too big": no bye can follow
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)


def test_the_cloud_s_error_reaches_the_log_quoted(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            error = {"type": "error", "reply_to": 1, "code": "internal", "message": FORGED}
            await side.send(error)
            asked = await side.mcp("server/discover")
            assert (await side.next("mcp"))["reply_to"] == asked["seq"]

    run(main)
    assert f"the cloud reports internal about message 1: {FORGED!r}" in caplog.messages


def test_the_kinds_of_message_ignored_are_logged_once_up_to_most_warned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            for kind in [f"other.k{number}" for number in range(SETTINGS["most_warned"] + 1)] * 2:
                await side.send({"type": kind})
            asked = await side.mcp("server/discover")  # after them all: the session goes on
            assert (await side.next("mcp"))["reply_to"] == asked["seq"]

    with caplog.at_level(logging.INFO, logger="ai_robot.adapters.websocket.session"):
        run(main)
    ignored = [line for line in caplog.messages if line.startswith("ignoring other.k")]
    assert ignored == [
        f"ignoring other.k{number} messages from the cloud"
        for number in range(SETTINGS["most_warned"])
    ]


@pytest.mark.parametrize(
    ("code", "sent"),
    [
        (1002, "a frame past WebSocket's own rules"),  # since 3.6
        (1007, "text that is not UTF-8"),  # since 3.5
        (1008, "frames past the link's rules"),  # since 3.4
        (1009, "a message larger than it takes"),
    ],
)
def test_a_connection_the_cloud_closes_over_what_the_robot_sent_ends_the_session(
    code: int, sent: str, caplog: pytest.LogCaptureFixture
) -> None:
    """No bye can follow such a close, and a resumed session would get the same frames
    again (Messages: Validation, Sizes and Frames)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.ws.close(code=code)
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")
            assert f"the cloud closed the connection ({code}): the robot sent {sent}" in (
                caplog.messages
            )
            assert "the cloud ended the session: invalid_message" in caplog.text  # not the robot

    run(main)


@pytest.mark.parametrize("code", [1000, 1001, 1011])
def test_a_connection_the_cloud_closes_otherwise_resumes_the_session(code: int) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            await side.ws.close(code=code)
            side = await cloud.connection()
            assert (await side.next("hello"))["resume"]["session"] == SESSION

    run(main)


def test_text_that_is_not_utf_8_ends_the_session() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            # send_str() encodes what it sends: the writer sends these bytes as they are.
            writer = side.ws._writer
            assert writer is not None
            await writer.send_frame(b'{"type": "\xff"}', WSMsgType.TEXT)
            await within(side.closed.wait(), TIMEOUT)
            assert side.close_code == 1007  # aiohttp's, before any bye
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)


# Frames that break WebSocket's own rules, from a server: unmasked (RFC 6455, 5.2).
BROKEN_FRAMES = pytest.mark.parametrize(
    "frames",
    [
        bytes([0x80, 0]),  # a continuation that continues nothing (5.4)
        bytes([0x01, 1]) + b"{" + bytes([0x81, 2]) + b"{}",  # a message before the last's end
        bytes([0x80 | 0x20 | 0x1, 2]) + b"{}",  # a reserved bit that nothing negotiated (5.2)
        bytes([0x83, 0]),  # an opcode that RFC 6455 does not define (5.2)
        bytes([0x09, 0]),  # a control frame in fragments (5.5)
        bytes([0x89, 126]) + (126).to_bytes(2, "big") + b"x" * 126,  # one past 125 bytes (5.5)
    ],
    ids=[
        "continuing nothing",
        "interleaved",
        "reserved bit",
        "unknown opcode",
        "fragmented ping",
        "long ping",
    ],
)


@BROKEN_FRAMES
def test_a_frame_past_websocket_s_own_rules_ends_the_session(
    frames: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    """aiohttp closes with 1002 as it reads the frame, before the robot sees it, and no
    bye can follow: the session ends, as after a 1007 (Messages: Validation, since 3.6)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud)
            writer = side.ws._writer
            assert writer is not None
            writer.transport.write(frames)
            await within(side.closed.wait(), TIMEOUT)
            assert side.close_code == 1002  # aiohttp's, before any bye
            side = await cloud.connection()
            assert "resume" not in await side.next("hello")

    run(main)
    assert "the cloud sent a frame that the robot cannot read (1002)" in caplog.messages


def test_what_the_cloud_cannot_hold_is_not_sent() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await connect(link, cloud, capabilities=(FAN,), events=("lamp.changed",))
            for data in ({"x": "\x00"}, {"x": "\ud800"}, {"x": "x" * (1 << 20)}):
                await link.emit("lamp.changed", data)
                call_fan = {"name": "fan.set", "arguments": {"on": True}}
                asked = await side.mcp("tools/call", call_fan)
                call = await request(link)
                assert isinstance(call, ToolCall)
                await link.reply(call, data=data)
                answer = await side.next("mcp")  # no event came before it
                assert answer["reply_to"] == asked["seq"]
                result = answer["payload"]["result"]
                assert result["isError"] is True
                assert result["content"] == [{"type": "text", "text": mcp_module.UNSENDABLE}]

    run(main)


def test_a_bye_s_message_fits_the_protocol() -> None:
    class Socket:
        closed = False
        sent: ClassVar[list[str]] = []

        async def send_str(self, text: str) -> None:
            self.sent.append(text)

        async def close(self) -> None:
            self.closed = True

    async def main() -> None:
        socket = Socket()
        connection = Connection(cast(Any, socket), schema("from_device"), TIMEOUT)
        ending = Ending(greeted=True, reason="invalid_message", message="ồ" * (MAX_BYE + 1))
        assert await connection.end(ending) is ending
        (said,) = socket.sent
        bye = json.loads(said)
        assert bye["message"] == "ồ" * MAX_BYE  # characters, not bytes
        assert schema("from_device").problem(bye) is None and socket.closed

    run(main)


def test_too_many_messages_are_dropped() -> None:
    async def main() -> None:
        async with robot_and_cloud(rate=1.0, burst=1, backlog=1) as (link, cloud):
            side, _ = await connect(link, cloud)
            for request_id in range(5):
                await side.mcp("server/discover", request=request_id)
            while (message := await side.next())["type"] != "error":
                assert message["type"] == "mcp"  # the answers to those it took
            assert message["code"] == "rate_limited"

    run(main)


def test_a_robot_that_offers_no_conversations_holds_none() -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            await link.describe(DEVICE)
            await link.offer([LAMP], [])
            side = await cloud.connection()
            said = await side.next("hello")
            assert (said["conversations"], said["media"]) == (False, [])
            await side.hello(conversations=True)
            assert (await status_where(link, online=True)).conversations is False
            start = {
                "type": "conversation.start",
                "conversation": "01a18086-9160-765a-a90f-9dd0604d45f2",
                "listen": False,
                "media": {"livekit": {"url": "wss://media.example", "token": "t"}},
            }
            sent = await side.send(start)
            error = await side.next("error")
            assert (error["reply_to"], error["code"]) == (sent["seq"], "not_allowed")
            end = {"type": "conversation.end", "conversation": start["conversation"]}
            await side.send({**end, "reason": "done"})
            assert (await side.next("error"))["code"] == "unknown_conversation"
            await link.converse(ConversationRequest("c1", Trigger.WAKE_WORD))
            assert await within(link.conversation(), TIMEOUT) == ConversationEnd(
                "c1", "unavailable"
            )
            await link.listening(False)
            assert link.may_listen is False

    run(main)


# ---- the examples (platform/protocols/cloud/examples/) ----

HERE = "test_websocket_cloud.py::"
REPLAYED = {
    "drop-in.json": "test_websocket_drop_in.py::test_the_drop_in_example_runs_as_it_says",
    "setup-open.json": "test_websocket_setup.py::test_the_setup_open_example_runs_as_it_says",
    "fallback.json": HERE + "test_the_fallback_example_runs_as_it_says",
    "lost-data.json": HERE + "test_the_lost_data_example_runs_as_it_says",
    "resume-older-drop-in.json": (
        "test_websocket_drop_in.py::test_the_resume_older_drop_in_example_runs_as_it_says"
    ),
    "resume-older-version.json": HERE + "test_the_resume_older_version_example_runs_as_it_says",
    "room-closed.json": (
        "test_conversation_examples.py::test_the_room_closed_example_runs_as_it_says"
    ),
    "turns.json": "test_conversation_examples.py::test_the_turns_example_runs_as_it_says",
    "update.json": HERE + "test_the_update_example_runs_as_it_says",
    "update-hello.json": HERE + "test_the_update_hello_example_runs_as_it_says",
}
# The examples of 3.11 or before, which the link took before its tests replayed examples.
APART = (
    "Of 3.11 or before: this file's tests play each of its exchanges apart, with the robot's "
    "own sessions and numbers, and none replays it whole."
)
CONVERSATIONS = (
    "Of 3.11 or before, with a conversation: test_websocket_conversations.py plays each of "
    "its exchanges apart, and none replays it whole."
)
LEFT_OUT = {
    "conversation.json": CONVERSATIONS,
    "errors.json": APART,
    "first-message.json": APART,
    "leave.json": APART,
    "reminder.json": CONVERSATIONS,
    "resume-after-idle.json": CONVERSATIONS,
    "resume-in-conversation.json": CONVERSATIONS,
    "resume.json": APART,
    "session.json": APART,
    "takeover.json": APART,
    "update-requests.json": APART,
    "update-required.json": APART,
}
# What the examples' robot is, and offers: no events, and its conversations over LiveKit.
EXAMPLE_DEVICE = DeviceInfo(
    "robot",
    "concept-v0",
    ("vi", "en"),
    "Asia/Ho_Chi_Minh",
    {SafetyClass.INFORMATIONAL, SafetyClass.SYSTEM},
)
EXAMPLE_AUDIO = ConversationAudio(AudioFormat(16000, 1), AudioFormat(16000, 1))


def test_every_cloud_link_example_is_replayed() -> None:
    assert unaccounted("cloud", REPLAYED, LEFT_OUT) == []


class Example:
    """A cloud link example, as the robot plays its part: the cloud's messages as it says
    them, and the robot's, but for what the robot makes anew, its hello's time and its
    software's version; with the reports that its notes leave out (``filled``)."""

    def __init__(self, name: str) -> None:
        path = platform_dir() / "cloud" / "examples" / name
        self.steps = filled(json.loads(path.read_text(encoding="utf-8"))["messages"])

    def message(self, index: int, side: str) -> dict[str, Any]:
        step = self.steps[index]
        assert step["from"] == side, step
        message: dict[str, Any] = step["message"]
        return message

    async def cloud(self, side: CloudSide, index: int) -> None:
        """The cloud's message ``index``, sent as the example has it."""
        message = self.message(index, "cloud")
        if message["type"] == "hello" and message["resumed"]:
            side.received = message["received"]  # the fake counts on from it
        await side.send(message)

    async def robot(self, side: CloudSide, index: int, said: dict[str, Any] | None = None) -> None:
        """The robot's message ``index``: the next that it sends, or what it ``said``."""
        expected = self.message(index, "device")
        if said is None:
            said = await side.next(expected["type"])
        if expected["type"] == "hello":
            # The device of an example of an older minor version speaks that one, which
            # is all that its hello changes: the cloud's hello sets the session's.
            assert version(expected["protocol"]) <= version(PROTOCOL)
            expected = {**made_anew(expected), "protocol": PROTOCOL}
            said = made_anew(said)
        assert said == expected


def made_anew(hello: dict[str, Any]) -> dict[str, Any]:
    """A hello without what each robot makes anew."""
    device = {name: value for name, value in hello["device"].items() if name != "software"}
    return {**{name: value for name, value in hello.items() if name != "time"}, "device": device}


async def example_robot(link: WebSocketCloud, update: UpdateState) -> None:
    await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=update))
    await link.offer([], [], conversation=EXAMPLE_AUDIO)


def test_the_lost_data_example_runs_as_it_says() -> None:
    """Its robot holds both choices only as its defaults; the cloud's hello gives them back,
    and the robot, which its owner has not changed since, takes both."""

    async def main() -> None:
        example = Example("lost-data.json")
        async with robot_and_cloud() as (link, cloud):
            await example_robot(link, DEFAULTED)
            side = await cloud.connection()
            await example.robot(side, 0)
            await example.cloud(side, 1)
            got = await taking_back(link)
            assert got == UpdateRequest(got.id, UpdateAction.TAKE_BACK, None, False, "beta")
            await link.answer(got, TAKEN_BACK)
            await example.robot(side, 2)

    run(main)


def test_the_fallback_example_runs_as_it_says() -> None:
    """Its robot went back from 0.8.0 to 0.7.2, as shipped: its owner asks for 0.8.0 again,
    and the install that waits takes the failure's place."""

    async def main() -> None:
        example = Example("fallback.json")
        left = Install("0.8.0", InstallState.FAILED, error=InstallError.ROLLED_BACK)
        async with robot_and_cloud() as (link, cloud):
            await example_robot(
                link, dataclasses.replace(DEFAULTED, available="0.8.0", install=left)
            )
            side = await cloud.connection()
            await example.robot(side, 0)
            await example.cloud(side, 1)
            await status_where(link, online=True)
            await example.cloud(side, 2)
            got = await request(link)
            assert got == UpdateRequest(got.id, UpdateAction.INSTALL, "0.8.0")
            waits = Install("0.8.0", InstallState.WAITING, waiting_for=WaitingFor.CHARGER)
            await link.answer(got, dataclasses.replace(DEFAULTED, available="0.8.0", install=waits))
            await example.robot(side, 3)

    run(main)


def test_the_resume_older_version_example_runs_as_it_says() -> None:
    """Its robot began the session with a cloud of 3.11, and holds its channel only as its
    default: its hello of 3.12 names it, and its report in the session, of 3.11, does not.
    The session's first 12 messages of the robot and 7 of the cloud, before the example
    begins, are a lamp's time zone changing and the cloud's notices."""

    async def main() -> None:
        example = Example("resume-older-version.json")
        resuming = example.message(0, "device")["resume"]
        update = UpdateState("stable", False, None, None, CHANNELS, ("channel",))
        async with robot_and_cloud() as (link, cloud):
            await example_robot(link, update)
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(resuming["session"], protocol="3.11")
            await status_where(link, online=True)
            for _ in range(resuming["received"]):
                await side.send({"type": "update.notice", "channel": "stable", "version": "0.9.0"})
                assert isinstance(await request(link), UpdateNotice)
            for zone in ["UTC", "Asia/Ho_Chi_Minh"] * 6:
                await link.describe(
                    dataclasses.replace(EXAMPLE_DEVICE, update=update, time_zone=zone)
                )
                await side.next("device.changed")
            side, hello = await reconnection(cloud, side)
            await example.robot(side, 0, hello)
            await example.cloud(side, 1)
            await status_where(link, online=True)
            offered = dataclasses.replace(update, available="0.9.1")
            await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=offered))
            await example.robot(side, 2)

    run(main)


def test_the_update_example_runs_as_it_says() -> None:
    """Its robot, in a session of 3.13, waits for its charger, downloads its update, pauses
    off its charger and goes on from what it holds, writes the update, and restarts into
    it, as its bye says: each percent of each state. Its next session, a new one, names
    the new version (Updates)."""

    async def main() -> None:
        example = Example("update.json")
        reports = [index for index, step in enumerate(example.steps) if step["from"] == "device"]
        async with robot_and_cloud() as (link, cloud):
            await example_robot(link, update_state(example.message(0, "device")["update"]))
            side = await cloud.connection()
            await example.robot(side, 0)
            await example.cloud(side, 1)
            await status_where(link, online=True)
            changed = [
                i for i in reports if example.steps[i]["message"]["type"] == "device.changed"
            ]
            assert len(changed) == 206  # each percent of the notes' "and so on"
            for index in changed:
                update = update_state(example.message(index, "device")["update"])
                await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=update))
                await example.robot(side, index)
            await link.close()
            bye = changed[-1] + 1
            await example.robot(side, bye)
        async with robot_and_cloud() as (link, cloud):
            await example_robot(link, update_state(example.message(bye + 1, "device")["update"]))
            side = await cloud.connection()
            await example.robot(side, bye + 1)
            await example.cloud(side, bye + 2)
            await status_where(link, online=True)

    run(main)


def test_the_update_hello_example_runs_as_it_says() -> None:
    """Its robot downloads its update, 40 percent of it, when its connection is lost: its
    hello leaves the progress out, and the new session, of 3.14, gets it after the cloud's
    hello, then each percent, up to the 55 that the notes skip to. The connection is lost
    again, and the next session, of 3.12, gets no progress, nor a report for it, until the
    install's next state (hello, Before the session's version is agreed; Updates)."""

    async def main() -> None:
        example = Example("update-hello.json")
        first = example.message(0, "device")
        downloads = update_state(first["update"])

        def at(percent: int) -> UpdateState:
            assert downloads.install is not None
            install = dataclasses.replace(downloads.install, progress=percent)
            return dataclasses.replace(downloads, install=install)

        async with robot_and_cloud() as (link, cloud):
            # The session that the robot held when the example begins, in which the cloud
            # had sent it nothing numbered.
            await example_robot(link, at(40))
            side = await cloud.connection()
            await side.next("hello")
            await side.hello(first["resume"]["session"])
            await status_where(link, online=True)
            await side.next("device.changed")
            side, hello = await reconnection(cloud, side)
            await example.robot(side, 0, hello)
            await example.cloud(side, 1)
            await status_where(link, online=True)
            await example.robot(side, 2)
            await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=at(41)))
            await example.robot(side, 3)
            for percent in range(42, 56):  # the notes' "and so on, up to 55"
                await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=at(percent)))
                changed = await side.next("device.changed")
                assert changed["update"]["install"]["progress"] == percent
            side, hello = await reconnection(cloud, side)
            await example.robot(side, 4, hello)
            await example.cloud(side, 5)
            await status_where(link, online=True)
            installs = update_state(example.message(6, "device")["update"])
            await link.describe(dataclasses.replace(EXAMPLE_DEVICE, update=installs))
            await example.robot(side, 6)

    run(main)
