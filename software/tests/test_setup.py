# SPDX-License-Identifier: MIT
"""The setup module: when set-up opens and closes, the code on the screen, and a whole
session with an app, played through the simulated link."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import tomllib
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, TypeVar

import jwt
import pytest
from buses import QUEUE
from waiting import until, within

from ai_robot import software_version
from ai_robot.adapters.sim.binding import SimBindingStore
from ai_robot.adapters.sim.body import SimLights, SimPower
from ai_robot.adapters.sim.buttons import SimButtons
from ai_robot.adapters.sim.cloud import SimCloud
from ai_robot.adapters.sim.identity import SimIdentity
from ai_robot.adapters.sim.network import ADDRESS, SimNetwork
from ai_robot.adapters.sim.settings import SimSettingsStore
from ai_robot.adapters.sim.setup import SimSetupLink, SimSetupRecord
from ai_robot.adapters.sim.shutdown import SimShutdown
from ai_robot.adapters.sim.time_zone import SimTimeZone
from ai_robot.core.bus import Bus, Message, Subscription
from ai_robot.core.config import ConfigError, available_profiles, load_config, protocol_dir
from ai_robot.core.factory import create
from ai_robot.core.module import ModuleContext, RobotInfo
from ai_robot.core.setup_session import ATTEMPTS_MOST, JOIN_MOST, AppSession
from ai_robot.core.spake2plus import ExchangeError
from ai_robot.messages import (
    BindingChanged,
    LocaleApplied,
    LocaleChanged,
    LocaleRequested,
    RegistrationRequested,
    RegistrationSigned,
    SceneRequest,
    ScreenPriority,
    ScreenTouched,
    SettingOffered,
    SettingPressed,
    SettingsOpened,
    SetupChanged,
    SetupOpenRequested,
    SetupRequested,
)
from ai_robot.modules.cloud import CloudModule
from ai_robot.modules.settings import SettingsModule
from ai_robot.modules.setup import LINK_LENGTH, SCENE, Opened, SetupModule
from ai_robot.modules.system import SystemModule
from ai_robot.ports import Binding, SetupKept, SetupRequest
from ai_robot.ports.network import NetworkState, NetworkStatus
from ai_robot.ports.setup import LinkEvent

TIMEOUT = 5.0
M = TypeVar("M", bound=Message)
ROBOT = "6f1c2a9e-0d55-4c4b-9a43-1f0e8b2d7c11"
NAME = "Robot"
REGISTRATION = "eyJhbGciOiJFUzI1NiJ9.eyJub25jZSI6IngifQ.c2lnbmF0dXJl"
NETWORKS = [
    {"ssid": "Home", "security": "wpa2", "signal": 80, "password": "correct horse"},
    {"ssid": "Office", "security": "other", "signal": 60},
    {"ssid": "Café", "security": "open", "signal": 40},
]

# The module's settings as shipped, but with short times.
SETTINGS: dict[str, Any] = {
    "window": 30.0,
    "attempts": 3,
    "network_lost": 30.0,
    "idle": 30.0,
    "join_timeout": 5.0,
    "bind_timeout": 30.0,
    "note": 30.0,
    "link": "{setup}",
    "registration_timeout": 5.0,  # no more than join_timeout
    "configure_timeout": 5.0,
}


class Robot:
    """The module, its ports and the bus, and the cloud's part of set-up."""

    def __init__(
        self,
        networks: list[dict[str, Any]] = NETWORKS,
        link: SimSetupLink | None = None,
        *,
        connected: str = "",
        record: SimSetupRecord | None = None,
        **settings: Any,
    ) -> None:
        self.bus = Bus(QUEUE)
        self.link = link or SimSetupLink()
        self.network = SimNetwork(networks=networks, connected=connected)
        self.record = record or SimSetupRecord()
        ctx = ModuleContext(
            name="setup",
            bus=self.bus,
            ports={"setup_link": self.link, "network": self.network, "setup_record": self.record},
            robot=RobotInfo(display_name=NAME, kind="robot", model="concept-v0"),
            log=logging.getLogger("test"),
        )
        self.module = SetupModule(ctx, **{**SETTINGS, **settings})
        self.scenes = self.bus.subscribe(SceneRequest)
        self.requests = self.bus.subscribe(RegistrationRequested)
        self.signature: RegistrationSigned | None = None  # what the cloud answers, if anything
        self.answering = True  # whether the cloud and the system answer at all
        self.locale_requests = self.bus.subscribe(LocaleRequested)

    def bind(self, bound: bool, robot: str | None = ROBOT, *, held: bool = False) -> None:
        """Say what cloud says; ``robot`` None: the robot's identity did not open."""
        self.bus.publish(BindingChanged(robot, bound, held))

    async def scene(self) -> Mapping[str, Any] | None:
        """The data of the set-up scene the module asks for next; None when it withdraws."""
        request = await next_of(self.scenes)
        assert request.source == "setup"
        if request.scene is None:
            return None
        assert (request.scene, request.priority) == (SCENE, ScreenPriority.ALERT)
        # Set-up going on keeps the robot awake; a robot not set up may sleep.
        resting = ("closed", "held", "unavailable")
        assert request.keep_awake is (request.data["state"] not in resting)
        return request.data

    async def code_shown(self) -> Mapping[str, Any]:
        """The next set-up scene that shows a code."""
        return await self.until("code")

    async def until(self, state: str | None) -> Mapping[str, Any] | None:
        """The next set-up scene in ``state``; None: the next withdrawal."""
        while True:
            data = await self.scene()
            if (data and data["state"]) == state or (data is None and state is None):
                return data

    async def cloud(self) -> None:
        """Sign each registration, as the cloud module does."""
        while True:
            request = await self.requests.get()
            if not self.answering:
                continue
            if self.signature is not None:
                self.bus.publish(self.signature)
            else:
                self.bus.publish(RegistrationSigned(request.request, REGISTRATION))

    async def system(self) -> None:
        """Tell the robot's locale, and take what the app asks, as the system module does:
        any language, and a time zone that is not on Mars."""
        self.bus.publish(LocaleChanged(("vi",), "UTC"))
        while True:
            request = await self.locale_requests.get()
            if not self.answering:
                continue
            if request.time_zone is not None and request.time_zone.startswith("Mars/"):
                answer = LocaleApplied(request.request, ("vi",), "UTC", "time_zone", "no such zone")
            else:
                answer = LocaleApplied(
                    request.request, request.languages or ("vi",), request.time_zone or "UTC"
                )
            self.bus.publish(answer)


async def next_of(subscription: Subscription[M]) -> M:
    return await within(subscription.get(), TIMEOUT)


@contextlib.asynccontextmanager
async def running(robot: Robot) -> AsyncIterator[None]:
    await robot.module.start()
    tasks = [
        asyncio.create_task(robot.module.run()),
        asyncio.create_task(robot.cloud()),
        asyncio.create_task(robot.system()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await robot.module.stop()


class App:
    """An app on the simulated link: connects, runs the exchange with the code it read
    on the screen, and sends requests."""

    def __init__(self, robot: Robot, peer: str = "phone") -> None:
        self.link = robot.link
        self.peer = peer

    def connect(self) -> None:
        self.link.connect(self.peer)

    async def receive(self) -> bytes:
        return await within(self.link.receive(self.peer), TIMEOUT)

    async def open(self, code: str) -> AppSession:
        """Connect, and run the exchange with ``code``."""
        self.connect()
        session = AppSession(code)
        self.link.deliver(self.peer, session.hello())
        self.link.deliver(self.peer, session.share(await self.receive()))
        self.link.deliver(self.peer, session.confirm(await self.receive()))
        return session

    async def ask(self, session: AppSession, kind: str, **fields: Any) -> dict[str, Any]:
        self.link.deliver(self.peer, session.request(kind, **fields))
        return session.read(await self.receive())

    async def refused(self, first: bytes) -> dict[str, Any]:
        """Send ``first``, and read the error the robot answers before it drops this app."""
        self.link.deliver(self.peer, first)
        error: dict[str, Any] = json.loads(await self.receive())
        await self.gone()
        with pytest.raises(ConnectionError):  # nothing came after the error
            await self.receive()
        return error

    async def gone(self) -> None:
        """Wait until the robot dropped this app."""
        for _ in range(100):
            if not self.link.connected(self.peer):
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"{self.peer} is still connected")


def test_an_unbound_robot_opens_set_up_and_shows_its_code() -> None:
    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(False)
            data = await robot.code_shown()
            assert len(data["code"]) == 8 and data["code"].isdigit()
            assert len(data["discriminator"]) == 4
            assert data["link"] == f"setup:2:{data['discriminator']}:{data['code']}"
            assert robot.link.offered and robot.link.advertised == NAME

    asyncio.run(main())


def test_a_bound_robot_keeps_set_up_closed() -> None:
    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            assert not robot.link.offered

    asyncio.run(main())


def test_a_robot_without_its_identity_says_it_cannot_be_set_up() -> None:
    """Out of service until its TPM answers: set-up does not open, on a tap or from the
    settings, and the screen says why; a set-up robot shows nothing
    (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7)."""

    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(False, robot=None)
            assert await robot.scene() == {"state": "unavailable"}
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            robot.bus.publish(SettingPressed("setup.start"))
            await asyncio.sleep(0.2)  # time to open, were it to
            assert not robot.link.offered and robot.scenes.pending == 0

    asyncio.run(main())


def test_a_set_up_robot_without_its_identity_says_why_set_up_does_not_open() -> None:
    """It shows nothing by itself; asked for set-up in its settings, it says for a few
    seconds that it cannot be set up, each time it is asked."""

    async def main() -> None:
        robot = Robot(note=0.2)
        async with running(robot):
            robot.bind(True, robot=None)
            assert await robot.scene() is None
            for _ in range(2):
                robot.bus.publish(SettingPressed("setup.start"))
                assert await robot.scene() == {"state": "unavailable"}
                since = asyncio.get_running_loop().time()
                assert await robot.scene() is None
                assert asyncio.get_running_loop().time() - since > 0.1
            assert not robot.link.offered

    asyncio.run(main())


def test_once_its_identity_opens_the_robot_can_be_set_up() -> None:
    """Not set up, it opens set-up by itself, as at start; set up, it stops saying that
    it cannot be, and opens set-up when asked."""

    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(False, robot=None)
            assert await robot.scene() == {"state": "unavailable"}
            robot.bind(False)
            assert (await robot.scene() or {})["state"] == "code"
            assert robot.link.offered
        robot = Robot()
        async with running(robot):
            robot.bind(True, robot=None)
            assert await robot.scene() is None
            robot.bus.publish(SettingPressed("setup.start"))
            assert await robot.scene() == {"state": "unavailable"}
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SettingPressed("setup.start"))
            assert (await robot.scene() or {})["state"] == "code"

    asyncio.run(main())


def test_a_whole_set_up() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            shown = await robot.code_shown()
            session = await app.open(shown["code"])
            assert (await robot.scene()) == {"state": "connected"}
            assert not robot.link.advertised  # while a session runs

            info = await app.ask(session, "info")
            assert info["device"] == {
                "id": ROBOT,
                "name": NAME,
                "kind": "robot",
                "model": "concept-v0",
                "software": software_version(),
                "languages": ["vi"],
                "time_zone": "UTC",
            }
            assert info["bound"] is False
            assert info["network"] == {"state": "disconnected"}

            networks = (await app.ask(session, "networks"))["networks"]
            assert [n.get("ssid") for n in networks] == ["Home", "Office", "Café"]
            assert networks[0] == {"ssid": "Home", "security": "wpa2", "signal": 80, "saved": False}

            joined = await app.ask(session, "join", ssid="Home", password="correct horse")
            assert joined["type"] == "joined"
            assert joined["network"] == {
                "state": "connected",
                "ssid": "Home",
                "address": ADDRESS,
                "internet": True,
            }

            challenge = "c" * 22
            answer = await app.ask(
                session, "register", challenge=challenge, server="https://cloud.example"
            )
            assert answer["registration"] == REGISTRATION
            asked = robot.requests  # the cloud got the request (and answered)
            assert asked.pending == 0

            configured = await app.ask(session, "configure", languages=["en", "vi"])
            assert (configured["languages"], configured["time_zone"]) == (["en", "vi"], "UTC")
            refused = await app.ask(session, "configure", time_zone="Mars/Olympus_Mons")
            assert (refused["type"], refused["code"]) == ("error", "time_zone")

            finished = await app.ask(session, "finish")
            assert finished["type"] == "finished"
            await app.gone()
            assert await robot.scene() == {"state": "connecting"}
            assert not robot.link.offered

            robot.bind(True)
            assert await robot.scene() is None

    asyncio.run(main())


def test_join_failures_are_answered_and_the_session_goes_on() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            for fields, code in [
                ({"ssid": "Home", "password": "wrong password"}, "wrong_password"),
                ({"ssid": "Nowhere", "password": "anything at all"}, "not_found"),
                ({"ssid": "Office"}, "network"),
                ({"ssid": "ồ" * 11}, "protocol"),  # 33 bytes
            ]:
                answer = await app.ask(session, "join", **fields)
                assert (answer["type"], answer["code"]) == ("error", code), answer
            assert (await app.ask(session, "join", ssid="Café"))["type"] == "joined"
            unknown = await app.ask(session, "dance")
            assert (unknown["type"], unknown["code"]) == ("error", "unknown")
            assert robot.link.connected(app.peer)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("kind", "fields", "call"),
    [("info", {}, "status"), ("networks", {}, "scan"), ("join", {"ssid": "Café"}, "join")],
)
def test_each_answer_comes_within_join_timeout_of_reading_its_request(
    kind: str, fields: dict[str, Any], call: str
) -> None:
    """Set-up 2.4: a network service that does not answer ends the request with
    ``network`` once ``join_timeout`` has passed since the robot read it; a join is given
    the time left, to undo a failed attempt within it."""
    limit = 0.3

    async def main() -> None:
        robot = Robot(join_timeout=limit, registration_timeout=limit, configure_timeout=limit)
        app = App(robot)
        given: list[float] = []

        async def hangs(*_: Any, timeout: float | None = None, **__: Any) -> Any:
            if timeout is not None:
                given.append(timeout)
            await asyncio.Event().wait()

        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            setattr(robot.network, call, hangs)
            began = asyncio.get_running_loop().time()
            answer = await app.ask(session, kind, **fields)
            took = asyncio.get_running_loop().time() - began
            assert (answer["type"], answer["code"]) == ("error", "network"), answer
            assert "in time" in answer["message"]  # not a failure of the service
            assert limit * 0.9 <= took < 2 * limit
            assert len(given) == (call == "join")
            assert all(limit * 0.9 < seconds <= limit for seconds in given)  # the time left
            assert robot.link.connected(app.peer)  # the session goes on

    asyncio.run(main())


def test_a_wrong_code_ends_the_session_and_brings_a_new_code() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            shown = await robot.code_shown()
            wrong = f"{(int(shown['code']) + 1) % 10**8:08d}"
            app.connect()
            session = AppSession(wrong)
            app.link.deliver(app.peer, session.hello())
            app.link.deliver(app.peer, session.share(await app.receive()))
            with pytest.raises(ExchangeError):
                session.confirm(await app.receive())
            app.link.disconnect(app.peer)  # the app gives up, as it should
            again = await robot.code_shown()
            assert again["code"] != shown["code"]
            assert again["discriminator"] == shown["discriminator"]
            assert robot.module.failures == 1 and robot.link.advertised == NAME

    asyncio.run(main())


def test_too_many_failures_close_set_up_until_a_tap() -> None:
    async def main() -> None:
        robot = Robot(attempts=2)
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            for _ in range(2):
                shown = await robot.code_shown()
                app.connect()
                session = AppSession(shown["code"])
                app.link.deliver(app.peer, session.hello())
                app.link.deliver(app.peer, session.share(await app.receive()))
                await app.receive()  # the robot's share
                bogus = {"type": "confirm", "seq": 3, "confirm": "A" * 43}
                app.link.deliver(app.peer, json.dumps(bogus).encode())
                error = json.loads(await app.receive())
                assert (error["type"], error["code"]) == ("error", "code")
                await app.gone()
            await robot.until("closed")
            assert not robot.link.offered
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            assert (await robot.code_shown())["state"] == "code"

    asyncio.run(main())


def test_one_app_at_a_time() -> None:
    async def main() -> None:
        robot = Robot()
        first, second = App(robot, "first"), App(robot, "second")
        async with running(robot):
            robot.bind(False)
            code = (await robot.code_shown())["code"]
            session = await first.open(code)
            second.connect()
            busy = await second.refused(AppSession(code).hello())  # its first message is busy
            assert busy == {
                "type": "error",
                "seq": 1,
                "reply_to": 1,
                "code": "busy",
                "message": busy["message"],
            }
            # The first app heard nothing of it, and its session goes on.
            assert (await first.ask(session, "info"))["type"] == "info"
            assert robot.link.connected("first") and not robot.link.advertised

    asyncio.run(main())


def test_the_session_is_the_first_hellos() -> None:
    async def main() -> None:
        robot = Robot()
        early, late = App(robot, "early"), App(robot, "late")
        async with running(robot):
            robot.bind(False)
            code = (await robot.code_shown())["code"]
            early.connect()  # connects first, but says hello second
            session = await late.open(code)
            assert (await robot.scene()) == {"state": "connected"}
            busy = await early.refused(AppSession(code).hello())
            assert (busy["code"], busy["reply_to"]) == ("busy", 1)
            assert (await late.ask(session, "finish"))["type"] == "finished"

    asyncio.run(main())


@pytest.mark.parametrize(
    ("first", "reply_to"),
    [
        (json.dumps({"type": "info", "seq": 1}).encode(), 1),  # not a hello
        (b"not json", None),
    ],
)
def test_a_second_app_that_does_not_say_hello_is_refused(
    first: bytes, reply_to: int | None
) -> None:
    async def main() -> None:
        robot = Robot()
        app, other = App(robot), App(robot, "other")
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            other.connect()
            error = await other.refused(first)
            assert (error["code"], error["seq"], error.get("reply_to")) == (
                "protocol",
                1,
                reply_to,
            )
            assert (await app.ask(session, "info"))["type"] == "info"

    asyncio.run(main())


def test_an_app_that_connects_once_set_up_has_closed_gets_no_message() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.link.offered = True  # it connected as set-up closed
            app.connect()
            # Its first write may hold a whole message: the robot ignores it.
            app.link.deliver(app.peer, AppSession("00000000").hello())
            await app.gone()
            with pytest.raises(ConnectionError):
                await app.receive()
            robot.link.offered = False
            robot.bind(False)  # and set-up still opens
            session = await app.open((await robot.code_shown())["code"])
            assert (await app.ask(session, "info"))["type"] == "info"

    asyncio.run(main())


def test_an_app_that_leaves_and_comes_back_is_served(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            code = (await robot.code_shown())["code"]
            app.connect()
            app.link.disconnect(app.peer)  # gone before its first message
            session = await app.open(code)
            assert (await app.ask(session, "info"))["type"] == "info"
            app.link.disconnect(app.peer)
            for _ in range(100):
                if not robot.module._inboxes:
                    break
                await asyncio.sleep(0.01)
            assert not robot.module._inboxes  # nothing is kept of an app that left

    with caplog.at_level(logging.INFO):
        asyncio.run(main())
    assert caplog.text.count("a set-up session ended: the app left") == 1  # once it had one


def test_an_app_connects_once_until_it_leaves() -> None:
    async def main() -> None:
        link = SimSetupLink()
        await link.start("robot")
        link.connect("app")
        with pytest.raises(ConnectionError):  # as a radio connects a device once
            link.connect("app")

    asyncio.run(main())


def test_what_the_robot_sent_before_dropping_an_app_can_still_be_read() -> None:
    async def main() -> None:
        link = SimSetupLink()
        await link.start("robot")
        link.connect("app")
        await link.send("app", b"busy")
        await link.drop("app")
        assert not link.connected("app")
        assert await link.receive("app") == b"busy"
        with pytest.raises(ConnectionError):
            await link.receive("app")

    asyncio.run(main())


class StuckLink(SimSetupLink):
    """A link that cannot stop offering the service, as when the Bluetooth adapter stops
    answering: the apps connected stay connected. It keeps the events the robot took."""

    def __init__(self) -> None:
        super().__init__()
        self.taken: list[LinkEvent] = []

    async def stop(self) -> None:
        raise ConnectionError("the adapter does not answer")

    async def event(self) -> LinkEvent:
        event = await super().event()
        self.taken.append(event)
        return event


def test_an_app_whose_hello_comes_once_set_up_has_closed_gets_no_message() -> None:
    async def main() -> None:
        link = StuckLink()
        robot = Robot(link=link)
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            code = (await robot.code_shown())["code"]
            app.connect()
            for _ in range(100):  # until the robot took the connection, set-up open
                if link.taken:
                    break
                await asyncio.sleep(0.01)
            robot.bind(True)
            await robot.until(None)
            app.link.deliver(app.peer, AppSession(code).hello())
            await app.gone()
            with pytest.raises(ConnectionError):
                await app.receive()

    asyncio.run(main())


def test_networks_without_a_name_are_left_out_and_names_with_a_nul_go_in_hex() -> None:
    nul = chr(0)
    hidden = [nul * 4, " ", nul]  # as hostapd and NetworkManager hide a network
    networks = [{"ssid": name, "security": "wpa2", "signal": 50} for name in hidden]
    networks.append({"ssid": f"A{nul}B", "security": "open", "signal": 40})
    networks.append({"ssid": "  ", "security": "open", "signal": 30})  # two spaces: a name

    async def main() -> None:
        robot = Robot(networks=networks)
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            found = (await app.ask(session, "networks"))["networks"]
            assert [n.get("ssid", n.get("ssid_hex")) for n in found] == ["410042", "  "]
            assert "ssid" not in found[0]

    asyncio.run(main())


def test_a_silent_session_ends_and_set_up_stays_open() -> None:
    async def main() -> None:
        robot = Robot(idle=0.2)
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            await robot.code_shown()
            app.connect()
            await app.gone()
            assert robot.link.offered and robot.link.advertised == NAME
            assert robot.module.failures == 0  # it never tried a code

    asyncio.run(main())


def test_a_session_that_goes_silent_ends() -> None:
    async def main() -> None:
        robot = Robot(idle=1.0)  # longer than the exchange takes on a slow computer
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            await app.open((await robot.code_shown())["code"])
            await until(lambda: not robot.link.connected(app.peer), TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("kind", "fields", "code"),
    [
        ("configure", {"languages": ["en"]}, "time_zone"),
        ("register", {"challenge": "c" * 22, "server": "https://cloud.example"}, "identity"),
    ],
)
def test_a_request_that_the_robot_does_not_answer_in_time_is_refused(
    kind: str, fields: dict[str, Any], code: str
) -> None:
    async def main() -> None:
        robot = Robot(registration_timeout=0.1, configure_timeout=0.1)
        robot.answering = False
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            refusal = await app.ask(session, kind, **fields)
            assert (refusal["type"], refusal["code"]) == ("error", code)

    asyncio.run(main())


def test_set_up_closes_when_its_time_is_up_and_a_tap_opens_it_again() -> None:
    async def main() -> None:
        robot = Robot(window=0.2)
        async with running(robot):
            robot.bind(False)
            first = await robot.code_shown()
            assert await robot.scene() == {"state": "closed"}
            assert not robot.link.offered
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            second = await robot.code_shown()
            drawn = (second["code"], second["discriminator"])
            assert drawn != (first["code"], first["discriminator"])

    asyncio.run(main())


def test_a_bound_robot_opens_set_up_when_asked_but_refuses_a_registration() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(ScreenTouched(0.5, 0.5))  # a bound robot does not open on a tap
            robot.bus.publish(SettingPressed("setup.start"))  # from the settings
            session = await app.open((await robot.code_shown())["code"])
            assert (await app.ask(session, "info"))["bound"] is True
            refusal = await app.ask(
                session, "register", challenge="c" * 22, server="https://cloud.example"
            )
            assert (refusal["type"], refusal["code"]) == ("error", "bound")
            assert (await app.ask(session, "finish"))["type"] == "finished"
            await app.gone()
            assert await robot.until(None) is None  # bound: nothing to show

    asyncio.run(main())


def test_two_presses_of_the_power_button_open_set_up_as_the_settings_do() -> None:
    """On a bound robot, as from its settings (docs/decisions/0033); on one without its
    identity, it says that it cannot be set up."""

    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SetupRequested())
            session = await app.open((await robot.code_shown())["code"])
            assert (await app.ask(session, "info"))["bound"] is True
            assert (await app.ask(session, "finish"))["type"] == "finished"
            await app.gone()
            assert await robot.until(None) is None

    asyncio.run(main())

    async def unidentified() -> None:
        robot = Robot(note=0.2)
        async with running(robot):
            robot.bind(True, robot=None)
            assert await robot.scene() is None
            robot.bus.publish(SetupRequested())
            assert await robot.scene() == {"state": "unavailable"}
            assert not robot.link.offered

    asyncio.run(unidentified())


def test_a_registration_the_cloud_refuses() -> None:
    async def main() -> None:
        robot = Robot()
        robot.signature = RegistrationSigned("setup-1", error="server", detail="not https")
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            refusal = await app.ask(
                session, "register", challenge="c" * 22, server="https://cloud.example"
            )
            assert (refusal["type"], refusal["code"], refusal["message"]) == (
                "error",
                "server",
                "not https",
            )

    asyncio.run(main())


def test_the_screen_stops_saying_connecting_if_the_server_never_accepts() -> None:
    async def main() -> None:
        robot = Robot(bind_timeout=0.2)
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            await app.ask(session, "register", challenge="c" * 22, server="https://cloud.example")
            await app.ask(session, "finish")
            await robot.until("connecting")
            assert await robot.scene() == {"state": "closed"}

    asyncio.run(main())


def test_a_robot_that_loses_its_binding_opens_set_up() -> None:
    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bind(False)  # the server no longer knows it: revoked
            assert (await robot.code_shown())["state"] == "code"

    asyncio.run(main())


def test_a_robot_that_its_home_holds_says_so_and_opens_set_up_when_asked() -> None:
    """Held for its home: it does not open set-up by itself, but a tap opens it, so that a
    person of its home can set it up again; removed from its home, it opens by itself."""

    async def main() -> None:
        robot = Robot(window=0.2)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bind(False, held=True)
            assert await robot.scene() == {"state": "held"}
            assert not robot.link.offered
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            await robot.code_shown()
            assert await robot.scene() == {"state": "held"}  # its window is up
            robot.bind(False)  # a person of its home removed it
            await robot.code_shown()

    asyncio.run(main())


def test_a_robot_held_and_set_up_again_says_it_connects_before_it_is_held() -> None:
    """It registers while held. Its home holds it until the cloud relays the registration,
    within bind_timeout: until then the screen says that it connects."""

    async def main() -> None:
        robot = Robot(bind_timeout=0.2)
        app = App(robot)
        async with running(robot):
            robot.bind(False, held=True)
            assert await robot.scene() == {"state": "held"}
            robot.bus.publish(SettingPressed("setup.start"))
            session = await app.open((await robot.code_shown())["code"])
            assert (await app.ask(session, "info"))["bound"] is False
            server = "https://cloud.example"
            registered = await app.ask(session, "register", challenge="c" * 22, server=server)
            assert registered["registration"] == REGISTRATION
            await app.ask(session, "finish")
            await robot.until("connecting")
            assert await robot.scene() == {"state": "held"}

    asyncio.run(main())


@pytest.mark.parametrize("first", ["bound", "unbound"])
def test_set_up_that_someone_asked_for_stays_open_once_the_robot_is_held(first: str) -> None:
    """Asked for while bound, or since it opened by itself while the robot was not bound:
    the robot that learns that its home holds it keeps it for its window, as a tap keeps
    it (docs/decisions/0038, decision 2)."""

    async def main() -> None:
        robot = Robot()
        async with running(robot):
            robot.bind(first == "bound")
            if first == "bound":
                robot.bus.publish(SetupRequested())
            code = (await robot.code_shown())["code"]
            if first == "unbound":
                robot.bus.publish(SetupRequested())  # asked since it opened by itself
            await until(lambda: robot.module._why is Opened.ASKED, TIMEOUT)
            robot.bind(False, held=True)
            await stays(lambda: robot.link.offered and robot.module.is_open, 0.3)
            assert robot.module._secret is not None and robot.module._secret.code == code

    asyncio.run(main())


def test_set_up_whose_session_runs_stays_open_once_the_robot_is_held() -> None:
    async def main() -> None:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            robot.bind(False, held=True)
            await stays(lambda: robot.module.is_open, 0.3)
            assert (await app.ask(session, "info"))["bound"] is False

    asyncio.run(main())


def test_a_bind_timeout_within_the_wait_of_a_robot_held_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The screen says that the robot connects, after a registration, for bind_timeout:
    longer than a robot held waits to ask again, or a person of its home who set it up
    again could read that it is held (docs/decisions/0037, decision 7). Said once, at
    cloud's first word, naming the settings."""

    async def main(wait: float | None) -> None:
        robot = Robot(bind_timeout=1.0)
        async with running(robot):
            for _ in range(2):
                robot.bus.publish(BindingChanged(ROBOT, True, asks_again_within=wait))
            await until(lambda: robot.module.bound is True, TIMEOUT)
            await asyncio.sleep(0.05)

    for wait, logged in ((1.0, 1), (0.99, 0), (None, 0)):
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            asyncio.run(main(wait))
        said = [r for r in caplog.records if "bind_timeout must be longer" in r.getMessage()]
        assert len(said) == logged, wait
        assert not said or "reconnect_max" in said[0].getMessage()


def test_the_shipped_bind_timeout_outlasts_the_wait_of_a_robot_held(
    shipped_config: Path,
) -> None:
    """config/base.toml and each profile: what docs/decisions/0037's decision 7 rests on."""
    for profile in available_profiles(shipped_config):
        table = load_config(profile, shipped_config)
        bind = table["modules"]["setup"]["bind_timeout"]
        assert bind > table["ports"]["cloud"]["websocket"]["reconnect_max"], profile


def test_the_code_stays_out_of_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> str:
        robot = Robot()
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            code = (await robot.code_shown())["code"]
            session = await app.open(code)
            await app.ask(session, "join", ssid="Home", password="correct horse")
            await app.ask(session, "finish")
            await app.gone()
        return code

    with caplog.at_level(logging.DEBUG):
        code = asyncio.run(main())
    assert code not in caplog.text and "correct horse" not in caplog.text
    assert "Home" not in caplog.text


def test_settings_are_checked() -> None:
    robot = Robot()
    ctx = ModuleContext(
        name="setup",
        bus=Bus(QUEUE),
        ports={"setup_link": robot.link, "network": robot.network, "setup_record": robot.record},
        robot=RobotInfo(display_name=NAME, kind="robot", model="concept-v0"),
        log=logging.getLogger("test"),
    )
    for change, message in [
        ({"window": 0}, "window must be a positive number"),
        ({"attempts": 0}, "attempts must be from 1 to 20"),
        ({"attempts": ATTEMPTS_MOST + 1}, "attempts must be from 1 to 20"),
        ({"idle": -1}, "idle must be a positive number"),
        ({"join_timeout": 0}, "join_timeout must be a positive number"),
        ({"join_timeout": JOIN_MOST + 1}, "join_timeout must be at most 60.0 s"),
        ({"registration_timeout": 5.5}, "registration_timeout must be at most join_timeout"),
        ({"configure_timeout": 5.5}, "configure_timeout must be at most join_timeout"),
        ({"bind_timeout": 0}, "bind_timeout must be a positive number"),
        ({"note": 0}, "note must be a positive number"),
        ({"registration_timeout": 0}, "registration_timeout must be a positive number"),
        ({"configure_timeout": 0}, "configure_timeout must be a positive number"),
        ({"link": "https://app.example/setup"}, "link must contain"),
        ({"link": "https://app.example/" + "x" * 230 + "#{setup}"}, "the screen takes 256"),
    ]:
        with pytest.raises(ConfigError, match=message):
            create(SetupModule, "modules.setup", ctx, **{**SETTINGS, **change})
    most = {"attempts": ATTEMPTS_MOST, "join_timeout": JOIN_MOST}  # the limits: allowed
    create(SetupModule, "modules.setup", ctx, **{**SETTINGS, **most})


def test_the_shipped_join_timeout_leaves_a_join_time_to_try() -> None:
    """config/base.toml: join_timeout within set-up 2.4's limit, and longer than what the
    networkmanager adapter keeps of it for undoing a failed join, which it would not try."""
    shipped = tomllib.loads(
        (Path(__file__).parents[1] / "config" / "base.toml").read_text(encoding="utf-8")
    )
    join = shipped["modules"]["setup"]["join_timeout"]
    assert shipped["ports"]["network"]["networkmanager"]["undo_timeout"] < join <= JOIN_MOST


def test_the_scene_is_in_the_protocol() -> None:
    vocabulary = json.loads(
        (protocol_dir() / "screen" / "vocabulary.json").read_text(encoding="utf-8")
    )
    scene = vocabulary["scenes"][SCENE]
    assert set(scene["data"]) == {"state", "code", "discriminator", "link"}
    assert scene["data"]["link"]["max_length"] == LINK_LENGTH
    assert scene["robot_only"] is True  # the cloud cannot show a code of its own
    states = {"code", "connected", "connecting", "closed", "unavailable", "held"}
    assert set(scene["data"]["state"]["values"]) == states


def test_set_up_end_to_end_with_the_cloud_module() -> None:
    """The setup module and the cloud module together: the app's registration is signed
    by the robot's key, and the robot is bound once its server accepts it."""

    async def main() -> None:
        robot = Robot()
        identity, store, cloud = SimIdentity(), SimBindingStore(bound=False), SimCloud()
        cloud.knows_robot = False  # a new robot
        module = CloudModule(
            ModuleContext(
                name="cloud",
                bus=robot.bus,
                ports={"cloud": cloud, "identity": identity, "binding": store},
                robot=RobotInfo(display_name=NAME, kind="robot", model="concept-v0"),
                log=logging.getLogger("test.cloud"),
            ),
            allowed_classes=["informational"],
            call_timeout=5.0,
            conversation_backlog=1000,
        )
        await identity.open()
        await robot.module.start()
        await module.start()
        robot.bus.publish(LocaleChanged(("vi",), "UTC"))  # as the system module tells it
        tasks = [asyncio.create_task(robot.module.run()), asyncio.create_task(module.run())]
        try:
            app = App(robot)
            session = await app.open((await robot.code_shown())["code"])
            info = await app.ask(session, "info")
            assert info["device"]["id"] == await identity.robot_id()
            answer = await app.ask(
                session, "register", challenge="c" * 22, server="https://cloud.example"
            )
            header = jwt.get_unverified_header(answer["registration"])
            assert header["jwk"] == dict(await identity.public_key())
            assert store.binding.server == cloud.server == "https://cloud.example"
            await app.ask(session, "finish")
            await robot.until("connecting")
            cloud.recognise()  # the app sent the registration: the server knows the robot
            assert await robot.until(None) is None
            jti = jwt.decode(answer["registration"], options={"verify_signature": False})["jti"]
            assert store.binding == Binding("https://cloud.example", True, registration=jti)
            assert cloud.registration == jti  # what its assertions name
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await module.stop()
            await robot.module.stop()

    asyncio.run(main())


@contextlib.asynccontextmanager
async def with_cloud(
    robot: Robot, store: SimBindingStore, cloud: SimCloud
) -> AsyncIterator[CloudModule]:
    """The setup module and the cloud module, started and run as the application does."""
    identity = SimIdentity()
    module = CloudModule(
        ModuleContext(
            name="cloud",
            bus=robot.bus,
            ports={"cloud": cloud, "identity": identity, "binding": store},
            robot=RobotInfo(display_name=NAME, kind="robot", model="concept-v0"),
            log=logging.getLogger("test.cloud"),
        ),
        allowed_classes=["informational"],
        call_timeout=5.0,
        conversation_backlog=1000,
    )
    await identity.open()
    await robot.module.start()
    await module.start()
    robot.bus.publish(LocaleChanged(("vi",), "UTC"))
    tasks = [asyncio.create_task(robot.module.run()), asyncio.create_task(module.run())]
    try:
        yield module
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await module.stop()
        await robot.module.stop()


def test_a_robot_held_before_its_restart_opens_no_set_up_at_its_start() -> None:
    """The cloud module starts as it does on the robot, with the binding that it kept: the
    screen says that the robot's home holds it, and set-up stays closed, until its home
    removes it (docs/decisions/0038, decision 1; docs/decisions/0037, decision 8)."""

    async def main() -> None:
        robot = Robot()
        store, cloud = SimBindingStore(bound=False), SimCloud()
        store.binding = Binding("https://cloud.example", False, registration="r", held=True)
        cloud.hold()  # its home still holds it
        async with with_cloud(robot, store, cloud):
            shown = []
            while (data := await robot.scene()) != {"state": "held"}:
                shown.append(data)
            assert all(data is None for data in shown)
            await stays(lambda: not robot.link.offered, 0.3)
            cloud.forget()  # a person of its home removed it
            await robot.code_shown()
            assert not store.binding.held

    asyncio.run(main())


def test_set_up_that_opened_before_the_robot_learnt_it_is_held_closes() -> None:
    """A binding that a release before kept says nothing of a hold: set-up opens at the
    robot's start, as for any robot not bound, and closes once the server says that its
    home holds it (docs/decisions/0038, decision 2). The hold is kept from then on."""

    async def main() -> None:
        robot = Robot()
        store, cloud = SimBindingStore(bound=False), SimCloud()
        store.binding = Binding("https://cloud.example", False, registration="r")
        cloud.knows_robot = False  # its first answer, as the binding says
        async with with_cloud(robot, store, cloud):
            await robot.code_shown()
            cloud.knows_robot = True
            cloud.hold()
            assert await robot.until("held") == {"state": "held"}
            assert not robot.link.offered
            assert store.binding.held

    asyncio.run(main())


def test_set_up_gives_the_robot_its_first_settings_through_system_and_settings() -> None:
    """The setup, system and settings modules together: the languages the app offers are
    kept as the owner's choice, and the time zone is the system's."""

    async def main() -> None:
        robot = Robot()
        zone = SimTimeZone(zone="UTC")

        def context(name: str, ports: dict[str, Any]) -> ModuleContext:
            return ModuleContext(
                name=name,
                bus=robot.bus,
                ports=ports,
                robot=RobotInfo(display_name=NAME, kind="robot", model="concept-v0"),
                log=logging.getLogger(f"test.{name}"),
            )

        store = SimSettingsStore()
        system = SystemModule(
            context(
                "system",
                {
                    "power": SimPower(voltage=7.4, percent=50.0, charging=False),
                    "lights": SimLights(),
                    "time_zone": zone,
                    "buttons": SimButtons(),
                    "shutdown": SimShutdown(),
                },
            ),
            battery_interval=1.0,
            charging_scene_seconds=4.0,
            ready_color=[0, 40, 0],
            low_battery_percent=15.0,
            language_names={"vi": "Vietnamese", "en": "English"},
            languages=["vi"],
            double_press=0.3,
            refused_expression="confused",
            refused_seconds=2.0,
            refused_blockers=3,
        )
        settings = SettingsModule(context("settings", {"settings": store}))
        modules = [system, settings, robot.module]
        for module in modules:
            await module.start()
        tasks = [asyncio.create_task(module.run()) for module in modules]
        try:
            robot.bind(False)
            app = App(robot)
            session = await app.open((await robot.code_shown())["code"])
            info = await app.ask(session, "info")
            assert (info["device"]["languages"], info["device"]["time_zone"]) == (["vi"], "UTC")
            configured = await app.ask(
                session, "configure", languages=["fr", "en-GB", "vi"], time_zone="Asia/Ho_Chi_Minh"
            )
            assert (configured["languages"], configured["time_zone"]) == (
                ["en", "vi"],
                "Asia/Ho_Chi_Minh",
            )
            for _ in range(100):  # the languages go through the settings module
                info = await app.ask(session, "info")
                if info["device"]["languages"] == ["en", "vi"]:
                    break
                await asyncio.sleep(0.01)
            assert info["device"]["languages"] == ["en", "vi"]
            assert info["device"]["time_zone"] == await zone.current() == "Asia/Ho_Chi_Minh"
            assert store.values == {"system.languages": "en,vi"}  # kept, as a choice on the panel

            refused = await app.ask(session, "configure", time_zone="Mars/Olympus_Mons")
            assert (refused["type"], refused["code"]) == ("error", "time_zone")
            assert await zone.current() == "Asia/Ho_Chi_Minh"
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            for module in reversed(modules):
                await module.stop()

    asyncio.run(main())


class BrokenLink(SimSetupLink):
    """A link whose service cannot be offered, as with Bluetooth turned off."""

    def __init__(self) -> None:
        super().__init__()
        self.broken = True

    async def start(self, name: str) -> None:
        if self.broken:
            raise ConnectionError("org.bluez.GattManager1.RegisterApplication failed")
        await super().start(name)


class BrokenNetwork(SimNetwork):
    """A network whose service does not answer, as when NetworkManager is down."""

    async def scan(self) -> list:  # type: ignore[type-arg]
        raise ConnectionError("org.freedesktop.NetworkManager is not running")


def test_a_link_that_fails_does_not_stop_the_robot(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        robot = Robot()
        robot.link = link = BrokenLink()
        robot.module.link = link
        async with running(robot):
            robot.bind(False)
            assert await robot.until("closed") == {"state": "closed"}  # it says so
            assert not robot.module.is_open
            link.broken = False  # Bluetooth is back: a tap opens set-up
            robot.bus.publish(ScreenTouched(0.5, 0.5))
            assert (await robot.code_shown())["state"] == "code"

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "set-up cannot offer the set-up service: org.bluez" in caplog.text


def test_a_network_service_that_fails_is_an_error_for_the_app() -> None:
    async def main() -> None:
        robot = Robot()
        robot.module.network = BrokenNetwork(networks=NETWORKS, connected="")
        app = App(robot)
        async with running(robot):
            robot.bind(False)
            session = await app.open((await robot.code_shown())["code"])
            refusal = await app.ask(session, "networks")
            assert (refusal["type"], refusal["code"]) == ("error", "network")
            assert (await app.ask(session, "info"))["type"] == "info"  # the session goes on

    asyncio.run(main())


def test_the_settings_open_set_up_and_show_the_network() -> None:
    async def main() -> None:
        robot = Robot()
        offered = robot.bus.subscribe(SettingOffered)
        async with running(robot):
            lines: dict[str, Any] = {}

            async def read() -> None:
                while offered.pending:
                    setting = (await offered.get()).setting
                    lines[setting.name] = setting

            await read()
            assert lines["setup.start"].closes  # the settings make way for the code
            assert lines["setup.network"].value == "Not connected"
            await robot.network.join(
                b"Home", "correct horse", hidden=False, security=None, timeout=1
            )
            robot.bus.publish(SettingsOpened())  # read again when the settings open
            async with asyncio.timeout(TIMEOUT):
                while lines["setup.network"].value != "Home, connected":
                    setting = (await offered.get()).setting
                    lines[setting.name] = setting
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SettingPressed("setup.start"))
            assert (await robot.code_shown())["state"] == "code"

    asyncio.run(main())


class NetworkOn(SimNetwork):
    """The robot is on the network ``ssid``, by its bytes as they came from the air."""

    def __init__(self, ssid: bytes, internet: bool | None) -> None:
        super().__init__(networks=NETWORKS, connected="")
        self.on = NetworkStatus(NetworkState.CONNECTED, ssid, ADDRESS, internet)

    async def status(self) -> NetworkStatus:
        return self.on


@pytest.mark.parametrize(
    ("ssid", "internet", "shown"),
    [
        (b"Caf\xc3\xa9", True, "Café, connected"),
        (b"Caf\xc3\xa9", None, "Café, connected"),
        (b"Home", False, "Home, no Internet"),
        # What no text the robot sends may hold (ADR-0014) is left out, as the app does:
        (b"Ho\x00me", True, "Home, connected"),
        (b"\xff\x00Odd", True, "\N{REPLACEMENT CHARACTER}Odd, connected"),
        (b"\x00\x00", True, "Connected"),
        (b"\x00", False, "No Internet"),
    ],
)
def test_the_settings_show_a_networks_name_as_a_person_reads_it(
    ssid: bytes, internet: bool | None, shown: str
) -> None:
    async def main() -> None:
        robot = Robot()
        robot.module.network = NetworkOn(ssid, internet)
        offered = robot.bus.subscribe(SettingOffered)
        async with running(robot):
            robot.bus.publish(SettingsOpened())
            async with asyncio.timeout(TIMEOUT):
                while True:
                    setting = (await offered.get()).setting
                    if setting.name == "setup.network" and setting.value == shown:
                        break

    asyncio.run(main())


# ---- set-up 2.3: a lost network, and the app's request (ai-platform's ADR-0029) ----

LOST = 0.2  # network_lost, in the tests that wait for it


def lost_robot(**settings: Any) -> Robot:
    """A robot that starts on none of its networks, and opens set-up by itself soon."""
    return Robot(**{"network_lost": LOST, **settings})


async def join(robot: Robot) -> None:
    await robot.network.join(b"Home", "correct horse", hidden=False, security=None, timeout=1)


async def fail(app: App, code: str) -> None:
    """One failed attempt with ``code``: the app shares, then confirms with a bogus key."""
    app.connect()
    session = AppSession(code)
    app.link.deliver(app.peer, session.hello())
    app.link.deliver(app.peer, session.share(await app.receive()))
    await app.receive()  # the robot's share
    bogus = {"type": "confirm", "seq": 3, "confirm": "A" * 43}
    app.link.deliver(app.peer, json.dumps(bogus).encode())
    error = json.loads(await app.receive())
    assert (error["type"], error["code"]) == ("error", "code")
    await app.gone()


async def stays(condition: Any, seconds: float) -> None:
    """``condition`` holds for ``seconds``."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        assert condition()
        await asyncio.sleep(0.02)


def test_a_bound_robot_on_none_of_its_networks_opens_set_up_by_itself() -> None:
    """Once ``network_lost`` has passed since it started, and says so to the cloud."""

    async def main() -> None:
        robot = lost_robot()
        changes = robot.bus.subscribe(SetupChanged)
        began = asyncio.get_running_loop().time()
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            await robot.code_shown()
            assert asyncio.get_running_loop().time() - began >= LOST
            assert [await next_of(changes), await next_of(changes)] == [
                SetupChanged(False),
                SetupChanged(True),
            ]

    asyncio.run(main())


def test_set_up_open_on_a_lost_network_is_the_unbound_robot_s_once_it_is_unbound() -> None:
    """Open on a lost network, then not bound: it is open as for any robot not bound,
    and closes once the robot learns that its home holds it (docs/decisions/0038)."""

    async def main() -> None:
        robot = lost_robot()
        async with running(robot):
            robot.bind(True)
            await robot.code_shown()
            assert robot.module._why is Opened.LOST
            robot.bind(False)
            await until(lambda: robot.module._why is Opened.UNBOUND, TIMEOUT)
            robot.bind(False, held=True)
            await until(lambda: not robot.module.is_open and not robot.link.offered, TIMEOUT)

    asyncio.run(main())


@pytest.mark.parametrize("bound", [False, None], ids=["unbound", "unknown"])
def test_only_a_robot_already_bound_opens_set_up_on_a_lost_network(bound: bool | None) -> None:
    """Unbound, set-up keeps its window; before cloud says, nothing opens."""

    async def main() -> None:
        robot = lost_robot(window=0.1)
        async with running(robot):
            if bound is False:
                robot.bind(False)
                await robot.code_shown()
                await robot.until("closed")
            await stays(lambda: not robot.link.offered, 3 * LOST)

    asyncio.run(main())


def test_a_robot_on_its_network_opens_nothing_until_it_has_lost_it_for_long_enough() -> None:
    async def main() -> None:
        robot = Robot(connected="Home", network_lost=LOST)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            await stays(lambda: not robot.link.offered, 2 * LOST)
            robot.network.lose()
            await asyncio.sleep(LOST / 2)
            await join(robot)  # back before network_lost
            await stays(lambda: not robot.link.offered, 2 * LOST)
            robot.network.lose()
            await robot.code_shown()

    asyncio.run(main())


def test_set_up_open_by_itself_outlasts_its_window_and_closes_once_the_network_is_back() -> None:
    async def main() -> None:
        robot = lost_robot(window=0.1)
        changes = robot.bus.subscribe(SetupChanged)
        async with running(robot):
            robot.bind(True)
            await robot.code_shown()
            await stays(lambda: robot.link.offered, 3 * 0.1)
            await join(robot)
            assert await robot.until(None) is None
            assert not robot.link.offered
            assert [change.open for change in (await drained(changes))] == [False, True, False]

    asyncio.run(main())


async def drained(subscription: Subscription[M]) -> list[M]:
    """What ``subscription`` holds now."""
    return [await subscription.get() for _ in range(subscription.pending)]


def test_a_request_s_window_outlasts_the_loss_and_the_network_s_return() -> None:
    """Its window does not close set-up while the robot is on none of its networks; once
    it is on one again, set-up closes only when the window is over."""

    async def main() -> None:
        robot = Robot(connected="Home", window=3 * LOST, network_lost=30.0)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SetupRequested())
            await robot.code_shown()
            robot.network.lose()
            await stays(lambda: robot.link.offered, 4 * LOST)  # past its window
            await join(robot)
            assert await robot.until(None) is None

    asyncio.run(main())


def test_a_session_that_runs_as_the_network_comes_back_goes_on() -> None:
    """Its person may be giving the robot another network; set-up closes once it ends."""

    async def main() -> None:
        robot = lost_robot()
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            session = await app.open((await robot.code_shown())["code"])
            joined = await app.ask(session, "join", ssid="Home", password="correct horse")
            assert joined["network"]["state"] == "connected"
            await stays(lambda: robot.link.offered, LOST)
            assert (await app.ask(session, "info"))["type"] == "info"  # it goes on
            robot.link.disconnect(app.peer)
            assert await robot.until(None) is None

    asyncio.run(main())


def test_failures_in_the_windows_opened_by_itself_count_together_and_last() -> None:
    """Across windows and restarts, until someone asks, which counts from zero again."""

    async def main() -> None:
        record = SimSetupRecord()
        robot = lost_robot(attempts=2, record=record)
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            await fail(app, (await robot.code_shown())["code"])
            assert record.kept == SetupKept(1)
            await join(robot)
            assert await robot.until(None) is None
            robot.network.lose()
            await fail(app, (await robot.code_shown())["code"])  # the second, in all
            assert await robot.until(None) is None  # set-up closes, while the loss lasts
            assert record.kept == SetupKept(2)
            await join(robot)
            robot.network.lose()
            await stays(lambda: not robot.link.offered, 3 * LOST)
        robot = lost_robot(attempts=2, record=record)  # started again
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            await stays(lambda: not robot.link.offered, 3 * LOST)
            robot.bus.publish(SetupRequested())  # someone asks
            await robot.code_shown()
            assert record.kept == SetupKept(0)

    asyncio.run(main())


class FullRecord(SimSetupRecord):
    """A record on a full disk: it loads what it has, and every save fails."""

    async def save(self, kept: SetupKept) -> None:
        raise OSError(28, "No space left on device")


class LateRecord(SimSetupRecord):
    """Its saves of a count above zero land only once let ``go``."""

    def __init__(self) -> None:
        super().__init__()
        self.saving = asyncio.Event()
        self.go = asyncio.Event()

    async def save(self, kept: SetupKept) -> None:
        if kept.failures:
            self.saving.set()
            await self.go.wait()
        self.kept = kept


def test_a_count_that_cannot_be_kept_is_logged_and_set_up_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        robot = Robot(connected="Home", record=FullRecord())
        robot.record.kept = SetupKept(1)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            with caplog.at_level(logging.ERROR):
                robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))  # counts from 0
                await robot.code_shown()
            assert "set-up cannot keep its count of failed attempts" in caplog.text
            assert robot.module.lost_failures == 0

    asyncio.run(main())


def test_the_count_kept_is_the_last_one_counted() -> None:
    """Two saves at once land in the order they were made: a failed attempt's, then an
    ask's from the app."""

    async def main() -> None:
        record = LateRecord()
        robot = lost_robot(attempts=2, record=record)
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            failing = asyncio.create_task(fail(app, (await robot.code_shown())["code"]))
            await within(record.saving.wait(), TIMEOUT)  # the count of 1 is being saved
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))
            await until(lambda: robot.module.lost_failures == 0, TIMEOUT)
            record.go.set()
            await within(failing, TIMEOUT)
            await until(lambda: record.kept == SetupKept(0), TIMEOUT)
            await stays(lambda: record.kept == SetupKept(0), LOST / 2)

    asyncio.run(main())


class LandingRecord(SimSetupRecord):
    """Its saves, once begun, run to their end, as ones in a thread do: one of a count
    above zero lands only once let ``go``; ``landed`` is the count in each that has, in
    the order they landed."""

    def __init__(self) -> None:
        super().__init__()
        self.saving = asyncio.Event()
        self.go = asyncio.Event()
        self.landed: list[int] = []
        self._landing: set[asyncio.Future[None]] = set()

    async def save(self, kept: SetupKept) -> None:
        landing = asyncio.ensure_future(self._land(kept))
        self._landing.add(landing)
        await asyncio.shield(landing)

    async def _land(self, kept: SetupKept) -> None:
        if kept.failures:
            self.saving.set()
            await self.go.wait()
        self.kept = kept
        self.landed.append(kept.failures)


def test_the_count_s_last_change_lands_though_the_robot_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ask from the app counts from zero while a failed attempt's count lands, just
    before a stop: zero lands before set-up has stopped, or the robot would count on from
    one."""

    async def main() -> None:
        record = LandingRecord()
        robot = lost_robot(attempts=2, record=record)
        app = App(robot)
        stop = robot.module.stop
        at_stop: list[int] = []  # what had landed once set-up stopped

        async def stopping() -> None:  # its run cancelled already, as the app does
            record.go.set()  # the save under way lands
            await stop()
            at_stop.extend(record.landed)

        monkeypatch.setattr(robot.module, "stop", stopping)
        async with running(robot):
            robot.bind(True)
            failing = asyncio.create_task(fail(app, (await robot.code_shown())["code"]))
            await within(record.saving.wait(), TIMEOUT)  # the count of 1 is being saved
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))
            await until(lambda: robot.module.lost_failures == 0, TIMEOUT)
        failing.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await failing
        assert at_stop[-2:] == [1, 0]  # the save under way, then the last count

    asyncio.run(main())


def test_failures_in_a_request_s_window_do_not_count_as_set_up_s_own() -> None:
    """A request's window spent while the loss lasts closes set-up, which opens by itself
    ``network_lost`` later, with none of them counted."""

    async def main() -> None:
        robot = Robot(connected="Home", attempts=1, network_lost=LOST)
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SetupRequested())
            code = (await robot.code_shown())["code"]
            robot.network.lose()
            await asyncio.sleep(LOST)  # long enough to have opened by itself, were it closed
            await fail(app, code)
            assert await robot.until(None) is None
            closed = asyncio.get_running_loop().time()
            await stays(lambda: not robot.link.offered, LOST / 2)  # counted from the close
            assert robot.record.kept == SetupKept(0)
            assert (await robot.code_shown())["code"] != code
            assert asyncio.get_running_loop().time() - closed >= LOST

    asyncio.run(main())


def test_finish_counts_from_zero_and_network_lost_again() -> None:
    async def main() -> None:
        robot = lost_robot()
        app = App(robot)
        async with running(robot):
            robot.bind(True)
            await fail(app, (await robot.code_shown())["code"])
            assert robot.record.kept == SetupKept(1)
            session = await app.open((await robot.code_shown())["code"])
            began = asyncio.get_running_loop().time()
            assert (await app.ask(session, "finish"))["type"] == "finished"
            assert await robot.until(None) is None
            await stays(lambda: not robot.link.offered, LOST / 2)  # counted from the finish
            assert robot.record.kept == SetupKept(0)
            await robot.code_shown()  # still lost: it opens by itself again
            assert asyncio.get_running_loop().time() - began >= LOST

    asyncio.run(main())


def test_set_up_that_cannot_open_by_itself_tries_again_after_network_lost() -> None:
    """Not at once: ``network_lost`` here outlasts a code's drawing several times."""

    async def main() -> None:
        lost = 1.0
        robot = lost_robot(network_lost=lost)
        robot.link = link = BrokenLink()
        robot.module.link = link
        starts = 0
        broken = link.start

        async def start(name: str) -> None:
            nonlocal starts
            starts += 1
            await broken(name)

        link.start = start  # type: ignore[method-assign]
        async with running(robot):
            robot.bind(True)
            await until(lambda: starts == 1, 5 * lost)
            await stays(lambda: starts == 1, lost / 2)
            await until(lambda: starts == 2, 5 * lost)
            link.broken = False
            await robot.code_shown()

    asyncio.run(main())


def test_a_network_back_while_set_up_fails_to_open_by_itself_keeps_it_closed() -> None:
    """The network comes back while the link fails to start: the loss is over, so set-up
    neither tries again nor, once the link works, opens by itself on the network."""

    async def main() -> None:
        lost = 0.5
        robot = lost_robot(network_lost=lost)
        robot.link = link = BrokenLink()
        robot.module.link = link
        starts = 0
        broken = link.start

        async def start(name: str) -> None:
            nonlocal starts
            starts += 1
            await join(robot)
            await until(lambda: robot.module.on_network is True, 5 * lost)
            await broken(name)

        link.start = start  # type: ignore[method-assign]
        async with running(robot):
            robot.bind(True)
            await until(lambda: starts == 1, 5 * lost)
            await stays(lambda: starts == 1, 3 * lost)  # no new try: the loss is over
            link.broken = False
            await stays(lambda: starts == 1 and not robot.module.is_open, 3 * lost)

    asyncio.run(main())


def test_the_app_opens_set_up_with_a_new_code_and_its_own_window() -> None:
    """A request while it is open keeps its code and its window, and has the same answer;
    either way, someone asked, so the count of failures starts again."""

    async def main() -> None:
        robot = Robot(connected="Home", record=SimSetupRecord())
        robot.record.kept = SetupKept(1)
        changes = robot.bus.subscribe(SetupChanged)
        async with running(robot):
            robot.bind(True)
            assert await robot.scene() is None
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))
            await robot.code_shown()
            deadline = robot.module._deadline
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:2")))
            await until(lambda: changes.pending == 3, TIMEOUT)
            assert (await drained(changes)) == [
                SetupChanged(False),
                SetupChanged(True, "1:1"),
                SetupChanged(True, "1:2"),
            ]
            assert robot.module._deadline == deadline
            assert robot.scenes.pending == 0  # the same code
            assert robot.record.kept == SetupKept(0)

    asyncio.run(main())


def test_the_app_s_request_keeps_set_up_open_by_itself_as_it_is() -> None:
    """Its code and its window, which is none: the network's return closes it."""

    async def main() -> None:
        robot = lost_robot()
        changes = robot.bus.subscribe(SetupChanged)
        async with running(robot):
            robot.bind(True)
            await robot.code_shown()
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))
            await until(lambda: changes.pending == 3, TIMEOUT)
            assert (await drained(changes))[2] == SetupChanged(True, "1:1")
            assert robot.scenes.pending == 0  # the same code
            await join(robot)
            await until(lambda: not robot.link.offered, TIMEOUT)

    asyncio.run(main())


def test_set_up_that_opens_by_itself_after_a_request_keeps_the_request_s_window() -> None:
    """A loss due while a request draws its code: the opening by itself waits for it, then
    leaves the window that someone asked for as it is."""

    async def main() -> None:
        robot = Robot(connected="Home")
        async with running(robot):
            robot.bind(True)
            await until(lambda: robot.module.robot_id is not None, TIMEOUT)
            await robot.module._open()
            assert robot.module.is_open
            await robot.module._open(why=Opened.LOST)
            assert robot.module._why is Opened.ASKED
            await stays(lambda: robot.link.offered, 2 * LOST)

    asyncio.run(main())


def test_the_app_s_request_that_cannot_open_set_up_says_it_is_closed() -> None:
    async def main() -> None:
        robot = Robot(connected="Home")
        robot.link = link = BrokenLink()
        robot.module.link = link
        changes = robot.bus.subscribe(SetupChanged)
        async with running(robot):
            robot.bind(True)
            robot.bus.publish(SetupOpenRequested(SetupRequest("1:1")))
            await until(lambda: changes.pending == 2, TIMEOUT)
            assert (await drained(changes)) == [SetupChanged(False), SetupChanged(False, "1:1")]

    asyncio.run(main())


class ConnectingNetwork(SimNetwork):
    """A network the robot tries to join, and has not joined."""

    def __init__(self) -> None:
        super().__init__(networks=NETWORKS, connected="")

    async def status(self) -> NetworkStatus:
        return NetworkStatus(NetworkState.CONNECTING)


def test_a_robot_still_connecting_is_on_none_of_its_networks() -> None:
    async def main() -> None:
        robot = lost_robot()
        robot.network = robot.module.network = ConnectingNetwork()
        async with running(robot):
            robot.bind(True)
            await robot.code_shown()

    asyncio.run(main())


class HintedNetwork(SimNetwork):
    """A network that may say it changed when it did not, as NetworkManager does for a
    state of its device that is no change of network; it counts the reads of its state."""

    def __init__(self) -> None:
        super().__init__(networks=NETWORKS, connected="")
        self.reads = 0

    async def status(self) -> NetworkStatus:
        self.reads += 1
        return await super().status()

    def hint(self) -> None:
        self._changed.set()


def test_a_change_that_changes_nothing_leaves_the_loss_counted_from_its_start() -> None:
    async def main() -> None:
        robot = lost_robot()
        robot.network = robot.module.network = network = HintedNetwork()
        async with running(robot):
            robot.bind(True)
            since = robot.module._lost_since
            assert since is not None
            reads = network.reads
            await asyncio.sleep(0.05)  # the clock moves on
            network.hint()
            await until(lambda: network.reads > reads, TIMEOUT)
            assert robot.module._lost_since == since
            await robot.code_shown()

    asyncio.run(main())
