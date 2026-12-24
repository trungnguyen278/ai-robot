# SPDX-License-Identifier: MIT
"""Opening set-up over the link (platform/protocols/cloud/README.md, Opening set-up;
ai-platform ADR-0029): what the robot reports of its set-up, the request that opens it
from the app, the answers it takes, and the sessions too old to carry it."""

from __future__ import annotations

import dataclasses

import pytest
from fake_cloud import CloudSide, FakeCloud
from test_websocket_cloud import (
    DEVICE,
    EXAMPLE_AUDIO,
    EXAMPLE_DEVICE,
    Example,
    reconnection,
    request,
    robot_and_cloud,
    until,
)
from test_websocket_conversations import run, talking
from waiting import within

from ai_robot.adapters.websocket.cloud import SETUP_REFUSALS, WebSocketCloud
from ai_robot.ports import DeviceInfo, Refusal, SetupRequest, SetupState

CLOSED = dataclasses.replace(DEVICE, setup=SetupState(False))
OPEN = dataclasses.replace(DEVICE, setup=SetupState(True))


def test_the_setup_open_example_runs_as_it_says() -> None:
    """The robot reports its set-up closed; the app asks twice, and the robot answers each
    time that it is open, though it was already the second time; it closes, and the robot
    says so with nothing to answer."""

    async def main() -> None:
        example = Example("setup-open.json")
        async with robot_and_cloud() as (link, cloud):
            device = dataclasses.replace(EXAMPLE_DEVICE, setup=SetupState(False))
            await link.describe(device)
            await link.offer([], [], conversation=EXAMPLE_AUDIO)
            side = await cloud.connection()
            await example.robot(side, 0)
            await example.cloud(side, 1)
            await until(lambda: link.connection is not None)
            for step in (2, 4):
                await example.cloud(side, step)
                got = await request(link)
                assert got == SetupRequest(got.id)
                await link.answer(got, SetupState(True))
                await example.robot(side, step + 1)
                await link.describe(dataclasses.replace(device, setup=SetupState(True)))
            await link.describe(device)
            await example.robot(side, 6)
            assert side.pending() == []

    run(main)


@pytest.mark.parametrize(("device", "said"), [(CLOSED, {"open": False}), (OPEN, {"open": True})])
def test_the_hello_says_whether_set_up_is_open(device: DeviceInfo, said: dict[str, bool]) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            _, hello = await talking(link, cloud, device)
            assert hello["setup"] == said

    run(main)


def test_a_robot_that_does_not_open_set_up_on_request_says_nothing_of_it() -> None:
    """Its hello carries no ``setup``, and it answers ``setup.open`` with not_supported,
    without asking the robot (Opening set-up)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, hello = await talking(link, cloud, DEVICE)
            assert "setup" not in hello
            sent = await side.send({"type": "setup.open"})
            error = await side.next("error")
            assert (error["reply_to"], error["code"], error["message"]) == (
                sent["seq"],
                "not_supported",
                "the robot does not open set-up on request",
            )
            with pytest.raises(TimeoutError):
                await within(link.request(), 0.2)

    run(main)


@pytest.mark.parametrize(
    ("refusal", "code"), [(Refusal.NOT_SUPPORTED, "not_supported"), (Refusal.INTERNAL, "internal")]
)
def test_a_request_the_robot_cannot_take_is_refused(refusal: Refusal, code: str) -> None:
    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, CLOSED)
            sent = await side.send({"type": "setup.open"})
            await link.answer(await request(link), refusal)
            error = await side.next("error")
            assert (error["reply_to"], error["code"], error["message"]) == (
                sent["seq"],
                code,
                SETUP_REFUSALS[refusal],
            )

    run(main)


@pytest.mark.parametrize(("protocol", "reported"), [("3.16", True), ("3.15", False)])
def test_set_up_that_opens_reaches_a_cloud_of_3_16_only(protocol: str, reported: bool) -> None:
    """A session before 3.16 gets no ``setup`` in device.changed, nor a device.changed for
    a change only in it."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, CLOSED, protocol=protocol)
            await link.describe(OPEN)
            await link.describe(dataclasses.replace(OPEN, time_zone="Europe/Paris"))
            changed = await side.next("device.changed")
            if reported:
                assert changed == {"type": "device.changed", "seq": 1, "setup": {"open": True}}
                changed = await side.next("device.changed")
            assert "setup" not in changed
            assert changed["time_zone"] == "Europe/Paris"

    run(main)


async def resumed(link: WebSocketCloud, cloud: FakeCloud, side: CloudSide) -> CloudSide:
    """Lose ``side``'s connection while set-up opens; returns the resumed session's side,
    the cloud having received nothing of the robot's."""
    side, hello = await reconnection(cloud, side)
    assert hello["setup"] == {"open": False}  # before it opens
    await link.describe(OPEN)  # while down
    await side.hello(resumed=True, received=0)
    return side


def test_a_resumed_session_gets_set_up_as_it_is_now() -> None:
    """The correction that follows a resume carries ``setup``, in a session of 3.16
    (Resuming a session)."""

    async def main() -> None:
        async with robot_and_cloud() as (link, cloud):
            side, _ = await talking(link, cloud, CLOSED)
            await until(lambda: link.connection is not None)
            side = await resumed(link, cloud, side)
            changed = await side.next("device.changed")
            assert changed == {"type": "device.changed", "seq": 1, "setup": {"open": True}}

    run(main)
