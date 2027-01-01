# SPDX-License-Identifier: MIT
"""The cloud module: capabilities offered by modules, calls, events and the link's status,
tested with the simulated cloud."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
from collections.abc import AsyncIterator, Mapping, Set
from functools import partial
from typing import Any

import jwt
import pytest
import waiting
from buses import QUEUE
from waiting import within

from ai_robot.adapters.sim.binding import SimBindingStore
from ai_robot.adapters.sim.cloud import SimCloud
from ai_robot.adapters.sim.display_power import SimDisplayPower
from ai_robot.adapters.sim.identity import SimIdentity
from ai_robot.adapters.sim.screen import SimScreen
from ai_robot.adapters.websocket.mcp import _tool
from ai_robot.core.bus import Bus
from ai_robot.core.capabilities import CapabilityHost
from ai_robot.core.config import ConfigError
from ai_robot.core.factory import create
from ai_robot.core.jose import JTI_BYTES, b64url_decode
from ai_robot.core.module import Module, ModuleContext, RobotInfo
from ai_robot.messages import (
    BatteryReport,
    BindingChanged,
    CapabilityCall,
    CapabilityCancelled,
    CapabilityOffered,
    CapabilityWithdrawn,
    CloudStatus,
    ConversationFromCloud,
    ConversationOffered,
    ConversationToCloud,
    LocaleChanged,
    MicrophonesChanged,
    PortOpened,
    RegistrationRequested,
    RegistrationSigned,
    RobotEvent,
    SettingChanged,
    SettingOffered,
    SettingPressed,
    SetupChanged,
    SetupOpenRequested,
    UpdateNoticed,
    UpdateRequested,
    UpdatesChanged,
)
from ai_robot.modules.cloud import (
    DROP_IN_OFF,
    DROP_IN_ON,
    DROP_IN_SETTING,
    REGISTRATION_TYPE,
    UNIDENTIFIED,
    UNIDENTIFIED_HELP,
    CloudModule,
    registration,
)
from ai_robot.modules.screen import (
    ScreenModule,
    capabilities,
    load_vocabulary,
    scene_capabilities,
)
from ai_robot.ports import (
    AudioFormat,
    BatteryStatus,
    Binding,
    Capability,
    ConversationAudio,
    ConversationEnd,
    ConversationRequest,
    ConversationStart,
    DeviceInfo,
    DropIn,
    EventKind,
    Install,
    InstallState,
    Refusal,
    ResponseEnd,
    ResponseStart,
    SafetyClass,
    SetupState,
    Speech,
    Trigger,
    UpdateAction,
    UpdateNotice,
    UpdateState,
    Voice,
)
from ai_robot.ports.cloud import INPUT_KEYWORDS

TIMEOUT = 2.0
BACKLOG = 1000  # config/base.toml's [modules.cloud] conversation_backlog

until = partial(waiting.until, timeout=TIMEOUT)


async def settle() -> None:
    """Let the modules handle what was just published."""
    for _ in range(10):
        await asyncio.sleep(0)


# The screen module's settings, as shipped in config/base.toml.
SCREEN = {
    "voice_rate": 25.0,
    "reaction_seconds": 3.0,
    "reaction_max_seconds": 30.0,
    "scene_max_seconds": 86400.0,
}
SLEEP = {"sleep_after": 5, "sleep_choices": [1, 2, 5, 10, 30]}

SWITCH = {
    "type": "object",
    "properties": {"on": {"type": "boolean"}},
    "required": ["on"],
    "additionalProperties": False,
}


def context(
    name: str, bus: Bus, ports: Mapping[str, Any], unopened: Set[str] = frozenset()
) -> ModuleContext:
    return ModuleContext(
        name=name,
        bus=bus,
        ports=dict(ports),
        robot=RobotInfo(display_name="Robot", kind="robot", model="concept-v0"),
        log=logging.getLogger(f"test.{name}"),
        unopened=unopened,
    )


class Lamp(Module):
    """A module with capabilities and an event, whose behaviour the tests choose."""

    def __init__(self, ctx: ModuleContext) -> None:
        super().__init__(ctx)
        self.host = CapabilityHost(self)
        self.calls: list[dict[str, Any]] = []
        self.behaviour = "ok"
        self.host.add(
            Capability(
                "lamp.set",
                "Turn the lamp on or off",
                SWITCH,
                SafetyClass.INFORMATIONAL,
                output_schema=SWITCH,
            ),
            self.set,
        )
        self.host.add(
            Capability("lamp.move", "Move the lamp", {"type": "object"}, SafetyClass.PHYSICAL),
            self.set,
        )
        self.host.add_event(EventKind("lamp.changed", "The lamp changed", SWITCH))

    async def start(self) -> None:
        self.host.offer()

    async def run(self) -> None:
        await self.host.serve()

    async def stop(self) -> None:
        self.host.close()

    async def set(self, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append(dict(arguments))
        if self.behaviour == "refuse":
            raise ValueError("too bright")
        if self.behaviour == "crash":
            raise RuntimeError("a bug")
        if self.behaviour == "bad":
            return {"on": "yes"}
        if self.behaviour == "slow":
            await asyncio.Event().wait()
        return {"on": arguments.get("on", False)}


def cloud_module(
    bus: Bus,
    cloud: SimCloud,
    timeout: float = TIMEOUT,
    store: SimBindingStore | None = None,
    identity: SimIdentity | None = None,
    locale: bool = True,
) -> CloudModule:
    """The cloud module, told the robot's ``locale`` as the system module tells it."""
    ports = {
        "cloud": cloud,
        "identity": identity or SimIdentity(),
        "binding": store or SimBindingStore(bound=True),
    }
    module = CloudModule(
        context("cloud", bus, ports),
        allowed_classes=["informational"],
        call_timeout=timeout,
        conversation_backlog=BACKLOG,
    )
    if locale:
        bus.publish(LocaleChanged(("vi",), "UTC"))
    return module


@contextlib.asynccontextmanager
async def running(*modules: Module) -> AsyncIterator[None]:
    """Run ``modules`` as the application does: their ports open first, but for those
    that it says did not."""
    ports = [
        port
        for module in modules
        for name, port in module._ports.items()
        if name not in module._unopened
    ]
    for port in ports:
        await port.open()
    for module in modules:
        await module.start()
    tasks = [asyncio.create_task(module.run()) for module in modules]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for module in reversed(modules):
            await module.stop()
        for port in reversed(ports):
            await port.close()


def lamp_robot(timeout: float = TIMEOUT) -> tuple[Bus, SimCloud, Lamp, CloudModule]:
    bus = Bus(QUEUE)
    cloud = SimCloud()
    lamp = Lamp(context("lamp", bus, {}))
    return bus, cloud, lamp, cloud_module(bus, cloud, timeout)


def test_the_cloud_sees_the_capabilities_its_owner_allows() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        statuses = bus.subscribe(CloudStatus)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert list(cloud.capabilities) == ["lamp.set"]  # lamp.move is physical
            assert list(cloud.event_kinds) == ["lamp.changed"]
            assert await within(statuses.get(), TIMEOUT) == CloudStatus(True)

    asyncio.run(main())


def test_a_call_runs_on_its_owner_and_returns_its_data() -> None:
    async def main() -> None:
        _, cloud, lamp, module = lamp_robot()
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert await cloud.call("lamp.set", {"on": True}) == ({"on": True}, None)
            assert lamp.calls == [{"on": True}]

    asyncio.run(main())


def test_arguments_are_checked_before_the_owner_sees_them() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        calls = bus.subscribe(CapabilityCall)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            data, error = await cloud.call("lamp.set", {"on": "yes"})
            assert data is None
            assert error == "invalid arguments: on: must be of type boolean"
            assert (await cloud.call("lamp.set", {"on": True, "colour": "red"}))[1] is not None
            assert lamp.calls == [] and calls.pending == 0

    asyncio.run(main())


@pytest.mark.parametrize(
    ("behaviour", "error"),
    [("refuse", "too bright"), ("crash", "internal error"), ("bad", "internal error")],
)
def test_failures_of_the_owner_reach_the_cloud(
    behaviour: str, error: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def main() -> None:
        _, cloud, lamp, module = lamp_robot()
        lamp.behaviour = behaviour
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert await cloud.call("lamp.set", {"on": True}) == (None, error)
            # The module keeps serving after a failure.
            lamp.behaviour = "ok"
            assert await cloud.call("lamp.set", {"on": False}) == ({"on": False}, None)

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    if behaviour == "crash":
        assert "capability lamp.set failed" in caplog.text
    if behaviour == "bad":
        assert "lamp.set returned data that breaks its schema" in caplog.text


def test_a_capability_that_does_not_answer_times_out() -> None:
    async def main() -> None:
        _, cloud, lamp, module = lamp_robot(timeout=0.1)
        lamp.behaviour = "slow"
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert await cloud.call("lamp.set", {"on": True}) == (
                None,
                "lamp.set did not answer within 0.1 s",
            )

    asyncio.run(main())


def test_a_cancelled_call_gets_no_answer() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        lamp.behaviour = "slow"
        cancellations = bus.subscribe(CapabilityCancelled)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            call = cloud.begin("lamp.set", {"on": True})
            await until(lambda: lamp.calls)
            cloud.cancel(call)
            cancelled = await within(cancellations.get(), TIMEOUT)
            assert cancelled == CapabilityCancelled(call.id)
            assert module._calls == {}

    asyncio.run(main())


def test_events_reach_the_cloud_when_declared_and_valid(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        async with running(lamp, module):
            await until(lambda: cloud.online)
            lamp.host.emit("lamp.changed", {"on": True})
            bus.publish(RobotEvent("lamp.changed", {"on": "yes"}))  # breaks its schema
            bus.publish(RobotEvent("lamp.broken", {}))  # never offered
            await until(lambda: len(cloud.events) == 1)
            await asyncio.sleep(0.05)
            assert list(cloud.events) == [("lamp.changed", {"on": True})]
        with pytest.raises(ValueError, match=r"event 'lamp\.moved' was not declared"):
            lamp.host.emit("lamp.moved", {})

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert "event lamp.changed breaks its schema" in caplog.text
    assert "event lamp.broken was never offered" in caplog.text


def test_the_catalogue_follows_offers_and_withdrawals(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        extra = Capability("lamp.blink", "Blink", {"type": "object"}, SafetyClass.INFORMATIONAL)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            bus.publish(CapabilityOffered("lamp", extra))
            await until(lambda: "lamp.blink" in cloud.capabilities)
            bus.publish(CapabilityOffered("thief", extra))  # someone else's name: refused
            bus.publish(CapabilityWithdrawn("thief", "lamp.blink"))  # not the owner: ignored
            await asyncio.sleep(0.05)
            assert module.capabilities["lamp.blink"].owner == "lamp"
            bus.publish(CapabilityWithdrawn("lamp", "lamp.blink"))
            await until(lambda: "lamp.blink" not in cloud.capabilities)
            assert (await cloud.call("lamp.blink"))[1] == "unknown tool lamp.blink"

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "thief offers capability lamp.blink, which lamp already offers" in caplog.text


def test_capabilities_are_checked() -> None:
    assert (
        Capability("lamp.set", "Set", SWITCH, "informational").safety is SafetyClass.INFORMATIONAL
    )  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="version must be a whole number"):
        Capability("lamp.set", "Set", SWITCH, SafetyClass.INFORMATIONAL, version=True)
    with pytest.raises(ValueError, match="capability name must be"):
        Capability("lamp set", "Set", SWITCH, SafetyClass.INFORMATIONAL)
    with pytest.raises(ValueError, match="input_schema must describe an object"):
        Capability("lamp.set", "Set", {"type": "array"}, SafetyClass.INFORMATIONAL)
    with pytest.raises(ValueError, match="is not a valid JSON Schema"):
        Capability(
            "lamp.set", "Set", {"type": "object", "properties": 1}, SafetyClass.INFORMATIONAL
        )
    with pytest.raises(ValueError, match="'flying' is not a valid SafetyClass"):
        Capability("lamp.set", "Set", SWITCH, "flying")  # type: ignore[arg-type]


def test_a_tools_schema_is_made_of_what_models_read() -> None:
    """The list, by name: a keyword is added once Google's, OpenAI's and Anthropic's pages
    all say that their tool calls read it (ports/cloud.py has the pages)."""
    assert {
        "description",
        "type",
        "enum",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "anyOf",
    } == INPUT_KEYWORDS
    whole = {
        "scene": {
            "anyOf": [
                {"type": "object", "properties": {"a": {"type": "string", "enum": ["b"]}}},
                {"type": "array", "items": {"type": ["number", "null"]}},
            ],
            "description": "Which",
        }
    }
    schema = {"type": "object", "properties": whole, "required": ["scene"]}
    Capability("lamp.set", "Set", schema, SafetyClass.INFORMATIONAL)


@pytest.mark.parametrize(
    ("argument", "problem"),
    [
        ({"type": "number", "maximum": 3}, "what models do not read: maximum"),
        ({"type": "string", "pattern": "a", "maxLength": 3}, "not read: maxLength, pattern"),
        ({"const": "a"}, "not read: const"),
        ({"type": "string", "title": "X"}, "not read: title"),
        ({"oneOf": [{"type": "string"}]}, "not read: oneOf"),
        ({"allOf": [{"type": "string"}]}, "not read: allOf"),
        ({"type": "string", "anyOf": [{"enum": ["a"]}]}, "x: anyOf stands alone"),
        ({"type": ["string", "null"], "enum": ["a", None]}, "x: an enum has one type"),
        ({"enum": ["a"]}, "x: an enum has one type"),
        ({"type": "object", "additionalProperties": True}, "x: additionalProperties may only"),
        (True, "x must be an object"),
        ({"type": "object", "properties": {"y": {"minimum": 1}}}, "x, y holds .*: minimum"),
        ({"type": "array", "items": {"minimum": 1}}, "x, items holds .*: minimum"),
        ({"anyOf": [{"type": "null"}, {"minimum": 1}]}, "x, anyOf 1 holds .*: minimum"),
    ],
)
def test_a_tool_that_a_model_would_not_read_whole_is_refused(argument: Any, problem: str) -> None:
    schema = {"type": "object", "properties": {"x": argument}}
    with pytest.raises(ValueError, match=problem):
        Capability("lamp.set", "Set", schema, SafetyClass.INFORMATIONAL)


def test_a_tools_whole_schema_is_one_object() -> None:
    """Google ignores branches beside the arguments, and OpenAI refuses them."""
    schema = {**SWITCH, "anyOf": [{"type": "object"}]}
    with pytest.raises(ValueError, match=r"lamp\.set input_schema: anyOf stands alone"):
        Capability("lamp.set", "Set", schema, SafetyClass.INFORMATIONAL)


def test_a_tools_limits_are_a_schema_that_is_never_sent() -> None:
    limits = {"properties": {"on": {"maximum": 1}}}
    lamp = Capability("lamp.set", "Set", SWITCH, SafetyClass.INFORMATIONAL, limits=limits)
    limits["properties"]["on"]["maximum"] = 2
    assert lamp.limits == {"properties": {"on": {"maximum": 1}}}
    assert "maximum" not in json.dumps(_tool(lamp))
    with pytest.raises(ValueError, match=r"lamp\.set limits is not a valid JSON Schema"):
        Capability("lamp.set", "Set", SWITCH, SafetyClass.INFORMATIONAL, limits={"properties": 1})


# The audio of the module that holds conversations: 16 kHz mono, both ways.
AUDIO = ConversationAudio(AudioFormat(16000, 1), AudioFormat(16000, 1))


class Talker(Module):
    """A module that holds conversations, as voice does."""

    async def start(self) -> None:
        self.bus.publish(ConversationOffered(self.name, AUDIO))


def talking_robot() -> tuple[Bus, SimCloud, Talker, CloudModule]:
    bus = Bus(QUEUE)
    cloud = SimCloud()
    return bus, cloud, Talker(context("voice", bus, {})), cloud_module(bus, cloud)


def test_the_link_offers_conversations_once_a_module_holds_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        bus, cloud, talker, module = talking_robot()
        statuses = bus.subscribe(CloudStatus)
        async with running(talker, module):
            await until(lambda: cloud.online)
            assert cloud.conversing
            status = await within(statuses.get(), TIMEOUT)
            assert status == CloudStatus(True, conversations=True)
            bus.publish(ConversationOffered("rival", AUDIO))
            await until(lambda: "rival offers to hold conversations" in caplog.text)
            assert module.conversing is not None
            assert module.conversing.owner == "voice"

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())


def test_the_robots_part_reaches_the_cloud_in_order_with_its_context() -> None:
    async def main() -> None:
        bus, cloud, talker, module = talking_robot()
        async with running(talker, module):
            await until(lambda: cloud.online)
            bus.publish(ConversationToCloud(ConversationRequest("c1", Trigger.WAKE_WORD)))
            await until(lambda: cloud.heard)
            assert cloud.heard[0].context == {"battery": None, "charging": None}  # type: ignore[union-attr]
            bus.publish(BatteryReport(BatteryStatus(voltage=7.4, percent=63.0, charging=True)))
            await until(lambda: module.battery is not None)
            # Published at once, more than a bus queue holds by default: none is lost.
            parts = [
                ConversationRequest("c2", Trigger.TOUCH),
                *(Speech("c2", bytes([n % 256]) * 640) for n in range(300)),
                ConversationEnd("c2", "idle"),
            ]
            for part in parts:
                bus.publish(ConversationToCloud(part))
            await until(lambda: len(cloud.heard) == 1 + len(parts))
            assert list(cloud.heard)[1:] == [
                ConversationRequest("c2", Trigger.TOUCH, {"battery": 63.0, "charging": True}),
                *parts[1:],
            ]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("percent", "sent"),
    [(63.0, 63.0), (104.0, 100.0), (-2.0, 0.0), (math.nan, None), (None, None)],
)
def test_the_battery_in_the_context_is_always_valid(
    percent: float | None, sent: float | None
) -> None:
    _, _, _, module = talking_robot()
    module.battery = BatteryStatus(voltage=7.4, percent=percent, charging=False)
    assert module._context() == {"battery": sent, "charging": False}


def test_the_clouds_part_reaches_the_robot_in_order() -> None:
    async def main() -> None:
        bus, cloud, talker, module = talking_robot()
        heard = bus.subscribe(ConversationFromCloud, maxsize=10)
        received: list[Any] = []

        async def read() -> None:  # as the voice module reads them: one task, at once
            async for message in heard:
                received.append(message.part)

        async with running(talker, module):
            await until(lambda: cloud.online)
            reader = asyncio.create_task(read())
            # Many parts at once, far more than the queue holds: none is lost.
            answer = [
                ConversationStart("c1", listen=False),
                ResponseStart("c1", "a1", None, "vi"),
                *(Voice("c1", bytes([n % 256]) * 640) for n in range(500)),
                ResponseEnd("c1", "a1"),
            ]
            cloud.say(*answer)
            await until(lambda: len(received) == len(answer))
            reader.cancel()
            assert received == answer
            assert heard.dropped == 0

    asyncio.run(main())


def test_the_cloud_starts_what_the_robot_asks_for_and_learns_its_microphones() -> None:
    async def main() -> None:
        bus, cloud, talker, module = talking_robot()
        heard = bus.subscribe(ConversationFromCloud)
        async with running(talker, module):
            await until(lambda: cloud.online)
            bus.publish(ConversationToCloud(ConversationRequest("c1", Trigger.WAKE_WORD)))
            assert (await within(heard.get(), TIMEOUT)).part == ConversationStart("c1", listen=True)
            assert cloud.may_listen
            bus.publish(MicrophonesChanged(False))
            await until(lambda: not cloud.may_listen)

    asyncio.run(main())


def test_without_conversations_a_request_ends_at_once() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()  # no module holds conversations
        heard = bus.subscribe(ConversationFromCloud)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            bus.publish(ConversationToCloud(ConversationRequest("c1", Trigger.WAKE_WORD)))
            assert (await within(heard.get(), TIMEOUT)).part == ConversationEnd("c1", "unavailable")

    asyncio.run(main())


def test_settings_are_checked() -> None:
    ctx = context(
        "cloud",
        Bus(QUEUE),
        {"cloud": SimCloud(), "identity": SimIdentity(), "binding": SimBindingStore(bound=True)},
    )
    with pytest.raises(ConfigError, match=r"allowed_classes: unknown classes \['flying'\]"):
        create(
            CloudModule,
            "modules.cloud",
            ctx,
            allowed_classes=["flying"],
            call_timeout=1.0,
            conversation_backlog=BACKLOG,
        )
    with pytest.raises(ConfigError, match="call_timeout must be a positive number"):
        create(
            CloudModule,
            "modules.cloud",
            ctx,
            allowed_classes=[],
            call_timeout=0,
            conversation_backlog=BACKLOG,
        )
    for backlog in (0, 1.5, True):
        with pytest.raises(ConfigError, match="conversation_backlog must be"):
            create(
                CloudModule,
                "modules.cloud",
                ctx,
                allowed_classes=[],
                call_timeout=1.0,
                conversation_backlog=backlog,
            )


# ---- the screen's capabilities ----


def screen_robot() -> tuple[SimScreen, SimCloud, ScreenModule, CloudModule]:
    bus = Bus(QUEUE)
    screen = SimScreen()
    cloud = SimCloud()
    ports = {"screen": screen, "display_power": SimDisplayPower()}
    module = ScreenModule(
        context("screen", bus, ports), quiet_db=-50, loud_db=-10, **SCREEN, **SLEEP
    )
    return screen, cloud, module, cloud_module(bus, cloud)


def test_the_cloud_can_show_an_expression_a_mood_and_a_scene() -> None:
    async def main() -> None:
        screen, cloud, module, link = screen_robot()
        async with running(module, link):
            await until(lambda: cloud.online)
            assert set(cloud.capabilities) == {
                "screen.show_expression",
                "screen.set_mood",
                "screen.clear_scene",
                "screen.show_clock",
                "screen.show_weather",
            }
            assert await cloud.call("screen.set_mood", {"expression": "sleepy"}) == (
                {"showing": "sleepy"},
                None,
            )
            reaction = {"expression": "happy", "seconds": 0.5, "tone": "rose"}
            assert await cloud.call("screen.show_expression", reaction) == (
                {"showing": "happy"},
                None,
            )
            assert (screen.state.expression, screen.state.tone) == ("happy", "rose")
            await until(lambda: screen.state.expression == "sleepy")  # the reaction ends
            weather = {"condition": "rain", "temperature": 18}
            shown = await cloud.call("screen.show_weather", {**weather, "seconds": 60})
            assert shown == ({"showing": "weather"}, None)
            assert dict(screen.state.scene_data) == weather  # not how long it shows
            assert await cloud.call("screen.clear_scene", {}) == ({"showing": None}, None)
            assert screen.state.scene is None
            brief = {"seconds": 0.5}
            assert await cloud.call("screen.show_clock", brief) == ({"showing": "clock"}, None)
            await until(lambda: screen.state.scene is None)
            assert await cloud.call("screen.show_clock", {}) == ({"showing": "clock"}, None)
            assert await cloud.call("screen.clear_scene", {}) == (
                {"showing": None},
                None,
            )
            assert await cloud.call("screen.set_mood", {"expression": None}) == (
                {"showing": "neutral"},
                None,
            )

    asyncio.run(main())


def screen_capabilities() -> dict[str, Capability]:
    """The screen's tools, by name, as shipped."""
    vocabulary = load_vocabulary()
    reaction = {key: SCREEN[key] for key in ("reaction_seconds", "reaction_max_seconds")}
    scenes = scene_capabilities(vocabulary, scene_max_seconds=SCREEN["scene_max_seconds"])
    offered = [*capabilities(vocabulary, **reaction), *scenes.values()]
    return {capability.name: capability for capability in offered}


def test_the_screens_capabilities_follow_the_vocabulary() -> None:
    vocabulary = load_vocabulary()
    offered = screen_capabilities()
    show = offered["screen.show_expression"].input_schema["properties"]
    mood = offered["screen.set_mood"].input_schema["properties"]
    assert list(show["expression"]["enum"]) == list(vocabulary["expressions"])
    assert list(show["tone"]["enum"]) == vocabulary["tones"]
    named, cleared = mood["expression"]["anyOf"]
    assert list(named["enum"]) == list(vocabulary["expressions"])
    assert cleared == {"type": "null"}
    scene = vocabulary["scenes"]["weather"]
    weather = offered["screen.show_weather"]
    assert list(weather.input_schema["properties"]) == [*scene["data"], "seconds"]
    assert list(weather.input_schema["required"]) == ["condition", "temperature"]
    sky = weather.input_schema["properties"]["condition"]
    assert list(sky["enum"]) == scene["data"]["condition"]["values"]


def test_the_cloud_is_offered_only_the_scenes_that_are_not_the_robots_own() -> None:
    """Listed by name: a scene offered to the cloud promises what the robot does. Drawn for
    it, a timer would never ring, and a battery would fill up with the robot unplugged."""
    scenes = load_vocabulary()["scenes"]
    offered = scene_capabilities({"scenes": scenes}, scene_max_seconds=60)
    assert list(offered) == ["clock", "weather"]
    assert sorted(set(scenes) - set(offered)) == ["charging", "drop_in", "reset", "setup", "timer"]
    for name, capability in offered.items():
        assert capability.name == f"screen.show_{name}"
        assert scenes[name]["description"] in capability.description
        assert "seconds" not in scenes[name]["data"]  # the tool's own argument
        assert set(scenes[name].get("required", [])) <= set(scenes[name]["data"])


def test_the_model_is_told_that_the_weather_is_never_an_estimate() -> None:
    told = screen_capabilities()["screen.show_weather"].description
    assert "real measurements, or a forecast, that the caller has, never an estimate" in told


def test_each_limit_is_told_in_its_arguments_description() -> None:
    """No model is sent the limits, which the robot checks."""
    told = {
        (name, argument): capability.input_schema["properties"][argument]["description"]
        for name, capability in screen_capabilities().items()
        if capability.limits is not None
        for argument in capability.limits["properties"]
    }
    assert told == {
        ("screen.show_expression", "seconds"): (
            "How long, in seconds: above 0, up to 30; 3 when missing"
        ),
        ("screen.show_clock", "seconds"): (
            "How long, in seconds: above 0, up to 86400; until replaced or cleared when missing"
        ),
        ("screen.show_weather", "seconds"): (
            "How long, in seconds: above 0, up to 86400; until replaced or cleared when missing"
        ),
        ("screen.show_weather", "place"): "The place's name (optional); up to 18 characters",
    }


RAIN = {"condition": "rain", "temperature": 18}


@pytest.mark.parametrize(
    ("name", "arguments", "problem"),
    [
        ("screen.show_weather", {**RAIN, "condition": "sunny"}, "condition: breaks enum ["),
        ("screen.show_weather", {"condition": "rain"}, "'temperature' is a required property"),
        ("screen.show_weather", {"temperature": 18}, "'condition' is a required property"),
        ("screen.show_weather", {**RAIN, "place": "x" * 19}, "place: breaks maxLength 18"),
        ("screen.show_weather", {**RAIN, "seconds": 0}, "seconds: breaks exclusiveMinimum 0"),
        ("screen.show_clock", {"seconds": 86401}, "seconds: breaks maximum 86400.0"),
        ("screen.show_clock", {"zone": "sunny"}, "breaks additionalProperties false"),
        (
            "screen.show_expression",
            {"expression": "happy", "seconds": 31},
            "seconds: breaks maximum 30.0",
        ),
    ],
)
def test_what_the_screen_cannot_show_is_refused(
    name: str, arguments: dict[str, Any], problem: str
) -> None:
    async def main() -> None:
        screen, cloud, module, link = screen_robot()
        async with running(module, link):
            await until(lambda: cloud.online)
            data, error = await cloud.call(name, arguments)
            assert data is None and error is not None
            assert error.startswith(f"invalid arguments: {problem}")
            assert "sunny" not in error
            assert (screen.state.scene, screen.state.expression) == (None, "neutral")

    asyncio.run(main())


@pytest.mark.parametrize("scene", ["setup", "timer", "charging", "reset", "drop_in"])
def test_the_cloud_cannot_show_a_scene_of_the_robots_own(scene: str) -> None:
    async def main() -> None:
        screen, cloud, module, link = screen_robot()
        async with running(module, link):
            await until(lambda: cloud.online)
            # Sent though the catalogue lacks it, which a cloud's MCP client would not do.
            call = cloud.begin(f"screen.show_{scene}", {})
            shown, error = await cloud.outcome(call, TIMEOUT)
            assert (shown, error) == (None, f"unknown capability screen.show_{scene}")
            assert screen.state.scene is None

    asyncio.run(main())


def test_a_tap_reaches_the_cloud() -> None:
    async def main() -> None:
        screen, cloud, module, link = screen_robot()
        async with running(module, link):
            await until(lambda: cloud.online)
            screen.tap(0.5, 0.25)
            await until(lambda: cloud.events)
            assert list(cloud.events) == [("screen.touched", {"x": 0.5, "y": 0.25})]

    asyncio.run(main())


# ---- set-up: the registration and the binding ----


class Unsigned(SimIdentity):
    """An identity whose key cannot sign, as a failing TPM."""

    async def sign(self, data: bytes) -> bytes:
        raise OSError("the TPM did not answer")


class Unsaved(SimBindingStore):
    """A binding that cannot be saved, as on a full disk."""

    async def save(self, binding: Binding) -> None:
        raise OSError("no space left on device")


async def signed(bus: Bus, server: str, request: str = "setup-1") -> RegistrationSigned:
    answers = bus.subscribe(RegistrationSigned)
    bus.publish(RegistrationRequested(request, "a-challenge-from-the-server", server))
    return await within(answers.get(), TIMEOUT)


def test_the_binding_is_announced_at_start() -> None:
    async def main() -> None:
        for bound in (True, False):
            bus = Bus(QUEUE)
            identity = SimIdentity()
            bindings = bus.subscribe(BindingChanged)
            store = SimBindingStore(bound=bound)
            module = cloud_module(bus, SimCloud(), store=store, identity=identity)
            await identity.open()
            await module.start()
            change = await within(bindings.get(), TIMEOUT)
            assert change == BindingChanged(await identity.robot_id(), bound)

    asyncio.run(main())


class Banded(SimCloud):
    """A link that asks again within a minute while the robot is held, as the websocket
    link's reconnect_max has it."""

    @property
    def asks_again_within(self) -> float:
        return 60.0


def test_a_hold_kept_is_announced_at_start_with_the_link_s_wait() -> None:
    """Its home held it before its restart: the other modules know it from the start, and
    how long the link waits to ask again (docs/decisions/0038)."""

    async def main() -> None:
        bus, identity = Bus(QUEUE), SimIdentity()
        bindings = bus.subscribe(BindingChanged)
        store = SimBindingStore(bound=False)
        store.binding = Binding("https://cloud.example", False, registration="r", held=True)
        module = cloud_module(bus, Banded(), store=store, identity=identity)
        await identity.open()
        await module.start()
        change = await within(bindings.get(), TIMEOUT)
        robot = await identity.robot_id()
        assert change == BindingChanged(robot, False, held=True, asks_again_within=60.0)
        assert module._account() == "Held by its home"

    asyncio.run(main())


def test_a_registration_is_a_jwt_signed_by_the_robots_key() -> None:
    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        cloud.knows_robot = False  # not set up yet
        identity = SimIdentity()
        store = SimBindingStore(bound=False)
        module = cloud_module(bus, cloud, store=store, identity=identity)
        async with running(module):
            answer = await signed(bus, "https://cloud.example")
            assert answer.error is None and answer.registration is not None
            header = jwt.get_unverified_header(answer.registration)
            assert header["typ"] == REGISTRATION_TYPE and header["alg"] == "ES256"
            assert header["jwk"] == dict(await identity.public_key())
            claims = jwt.decode(
                answer.registration,
                jwt.PyJWK(header["jwk"]).key,
                algorithms=["ES256"],
                audience="https://cloud.example",
            )
            robot = await identity.robot_id()
            assert (claims["iss"], claims["sub"]) == (robot, robot)
            assert claims["nonce"] == "a-challenge-from-the-server"
            assert len(b64url_decode(claims["jti"])) == JTI_BYTES
            assert "iat" not in claims and "exp" not in claims
            # From now on the robot asks the server it was registered with, and its
            # assertions name this registration (the cloud link 3.17).
            kept = Binding("https://cloud.example", False, registration=claims["jti"])
            assert store.binding == kept
            assert (cloud.server, cloud.registration) == ("https://cloud.example", claims["jti"])

    asyncio.run(main())


@pytest.mark.parametrize(
    ("bound", "server", "identity", "error"),
    [
        (False, "http://cloud.example", SimIdentity, "server"),
        (False, "ftp://cloud.example", SimIdentity, "server"),
        (True, "https://cloud.example", SimIdentity, "bound"),
        (False, "https://cloud.example", Unsigned, "identity"),
    ],
)
def test_registrations_the_robot_refuses(
    bound: bool, server: str, identity: type[SimIdentity], error: str
) -> None:
    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        cloud.knows_robot = bound
        store = SimBindingStore(bound=bound)
        module = cloud_module(bus, cloud, store=store, identity=identity())
        async with running(module):
            answer = await signed(bus, server)
            assert (answer.registration, answer.error) == (None, error)
            assert answer.detail
            assert store.binding == Binding(None, bound) and cloud.server is None

    asyncio.run(main())


def test_the_server_says_whether_the_robot_is_bound() -> None:
    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        cloud.knows_robot = False
        store = SimBindingStore(bound=False)
        bindings = bus.subscribe(BindingChanged)
        module = cloud_module(bus, cloud, store=store)
        async with running(module):
            assert not (await within(bindings.get(), TIMEOUT)).bound  # at start
            cloud.recognise()  # set up
            assert (await within(bindings.get(), TIMEOUT)).bound
            assert module.online
            assert store.binding.bound
            cloud.forget()  # revoked
            assert not (await within(bindings.get(), TIMEOUT)).bound
            assert not store.binding.bound
            cloud.recognise()
            assert (await within(bindings.get(), TIMEOUT)).bound

    asyncio.run(main())


def test_a_registration_shows_neither_its_token_nor_its_jti() -> None:
    """Its jti is a held robot's way back, never logged (SEC-5), so neither is in a repr."""

    async def main() -> None:
        identity = SimIdentity()
        await identity.open()
        signed = await registration(identity, "a-challenge", "https://cloud.example")
        assert signed.jti == jwt.decode(signed.token, options={"verify_signature": False})["jti"]
        assert signed.jti not in repr(signed) and signed.token not in repr(signed)

    asyncio.run(main())


def test_a_robot_that_its_home_holds_keeps_its_server_and_registration(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Held, it is not bound, and says why; confirmed, it is bound again (Held for its
    home). Nothing names the registration but the link."""

    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        cloud.knows_robot = False
        identity = SimIdentity()
        store = SimBindingStore(bound=False)
        bindings = bus.subscribe(BindingChanged)
        module = cloud_module(bus, cloud, store=store, identity=identity)
        async with running(module):
            robot = await identity.robot_id()
            assert await within(bindings.get(), TIMEOUT) == BindingChanged(robot, False)
            answer = await signed(bus, "https://cloud.example")
            assert answer.registration is not None
            jti = jwt.decode(answer.registration, options={"verify_signature": False})["jti"]
            cloud.recognise()
            assert await within(bindings.get(), TIMEOUT) == BindingChanged(robot, True)
            with caplog.at_level(logging.DEBUG):
                cloud.hold()  # set up again by someone outside its home
                held = await within(bindings.get(), TIMEOUT)
            assert held == BindingChanged(robot, False, held=True)
            kept = Binding("https://cloud.example", False, registration=jti, held=True)
            assert store.binding == module.binding == kept  # the hold too (0038)
            assert module._account() == "Held by its home"
            assert not module.online
            assert "holds it" in caplog.text and jti not in caplog.text  # SEC-5
            again = await signed(bus, "https://cloud.example", "setup-2")  # set up again
            assert again.registration is not None
            jti = jwt.decode(again.registration, options={"verify_signature": False})["jti"]
            kept = Binding("https://cloud.example", False, registration=jti, held=True)
            assert store.binding == module.binding == kept  # held until the server answers
            cloud.hold(False)  # a person of its home confirmed it
            assert await within(bindings.get(), TIMEOUT) == BindingChanged(robot, True)
            assert store.binding == Binding("https://cloud.example", True, registration=jti)
            assert module._account() == "Set up"
            cloud.hold()
            assert (await within(bindings.get(), TIMEOUT)).held
            cloud.forget()  # then removed from its home: no longer held
            assert await within(bindings.get(), TIMEOUT) == BindingChanged(robot, False)
            assert not store.binding.held
            assert module._account() == "Not set up"

    asyncio.run(main())


def test_a_binding_that_cannot_be_saved_is_kept_in_memory(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        bindings = bus.subscribe(BindingChanged)
        module = cloud_module(bus, cloud, store=Unsaved(bound=False))
        async with running(module):
            await within(bindings.get(), TIMEOUT)
            assert (await within(bindings.get(), TIMEOUT)).bound
            assert module.binding.bound

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "cannot keep the robot's binding: no space left on device" in caplog.text


class LateStore(SimBindingStore):
    """A save of Drop In turned on lands only once ``go`` is set, as on a slow disk."""

    def __init__(self) -> None:
        super().__init__(bound=True)
        self.saving = asyncio.Event()
        self.go = asyncio.Event()

    async def save(self, binding: Binding) -> None:
        if binding.drop_in:
            self.saving.set()
            await self.go.wait()
        self.binding = binding


def test_the_binding_kept_is_the_last_one_changed() -> None:
    """Two saves at once land in the order they were asked: the owner's Drop In, then the
    server's word that it no longer knows the robot. The last to land is the binding in
    memory, not the older one."""

    async def main() -> None:
        bus, cloud, store = Bus(QUEUE), SimCloud(), LateStore()
        talker = DropInTalker(context("voice", bus, {}))
        module = cloud_module(bus, cloud, store=store)
        async with running(talker, module):
            await until(lambda: cloud.online)
            asked = cloud.configure_drop_in(True)
            await within(store.saving.wait(), TIMEOUT)  # Drop In on is being saved
            cloud.forget()
            await until(lambda: not module.binding.bound)
            store.go.set()
            await cloud.answered(asked)  # the Drop In's save has landed
            await until(lambda: store.binding == module.binding == Binding(None, False))

    asyncio.run(main())


class Landing(SimBindingStore):
    """Its saves, once begun, run to their end, as ones in a thread do: the first save
    once ``slow`` is set lands only once ``go`` is; ``landed`` is Drop In in each that has,
    in the order they landed."""

    def __init__(self, binding: Binding) -> None:
        super().__init__(bound=binding.bound)
        self.binding = binding
        self.slow = False
        self.saving = asyncio.Event()
        self.go = asyncio.Event()
        self.landed: list[bool | None] = []
        self._landing: set[asyncio.Future[None]] = set()

    async def save(self, binding: Binding) -> None:
        landing = asyncio.ensure_future(self._land(binding))
        self._landing.add(landing)
        await asyncio.shield(landing)

    async def _land(self, binding: Binding) -> None:
        if self.slow:
            self.slow = False
            self.saving.set()
            await self.go.wait()
        self.binding = binding
        self.landed.append(binding.drop_in)


def test_the_binding_s_last_change_lands_though_the_robot_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drop In turned off on the robot while another save lands, just before a stop: that
    change lands before the module has stopped, or Drop In would be on again at the next
    start."""

    async def main() -> None:
        bus, cloud = Bus(QUEUE), SimCloud()
        store = Landing(Binding(None, True, True))  # Drop In on, as the owner chose
        talker = DropInTalker(context("voice", bus, {}))
        module = cloud_module(bus, cloud, store=store)
        stop = module.stop
        at_stop: list[bool | None] = []  # what had landed once the module stopped

        async def stopping() -> None:  # its run cancelled already, as the app does
            store.go.set()  # the save under way lands
            await stop()
            at_stop.extend(store.landed)

        monkeypatch.setattr(module, "stop", stopping)
        async with running(talker, module):
            await until(lambda: cloud.online and module._drop_in_offered)
            store.slow = True
            cloud.configure_drop_in(True)  # the same, saved again
            await within(store.saving.wait(), TIMEOUT)  # Drop In on is being saved
            bus.publish(SettingPressed(DROP_IN_SETTING))  # then turned off on the robot
            await until(lambda: module.binding.drop_in is False)
        assert at_stop[-2:] == [True, False]  # the save under way, then the last change

    asyncio.run(main())


class Mute(SimIdentity):
    """The identity of a TPM that does not answer: it did not open, and fails whatever
    it is asked, which it records."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def _ask(self, what: str) -> None:
        self.asked.append(what)
        raise RuntimeError("the identity is not open")

    async def robot_id(self) -> str:
        self._ask("robot_id")
        return ""

    async def public_key(self) -> Mapping[str, str]:
        self._ask("public_key")
        return {}

    async def sign(self, data: bytes) -> bytes:
        self._ask("sign")
        return b""


def test_without_its_identity_the_robot_has_no_cloud_and_says_why() -> None:
    """The robot runs on, kept as it was: no set-up and no cloud, and About says why
    (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7)."""

    async def main() -> None:
        for bound in (True, False):
            bus, cloud = Bus(QUEUE), SimCloud()
            cloud.knows_robot = bound
            bindings = bus.subscribe(BindingChanged)
            offered = bus.subscribe(SettingOffered)
            store = SimBindingStore(bound=bound)
            identity = Mute()
            ports = {"cloud": cloud, "identity": identity, "binding": store}
            module = CloudModule(
                context("cloud", bus, ports, unopened={"identity"}),
                allowed_classes=["informational"],
                call_timeout=TIMEOUT,
                conversation_backlog=BACKLOG,
            )
            bus.publish(LocaleChanged(("vi",), "UTC"))
            async with running(module):
                assert await within(bindings.get(), TIMEOUT) == BindingChanged(None, bound)
                rows = {}
                while offered.pending:
                    setting = (await offered.get()).setting
                    rows[setting.name] = setting
                robot = rows["cloud.robot"]
                assert (robot.value, robot.help) == (UNIDENTIFIED, UNIDENTIFIED_HELP)
                assert cloud.identity is None  # the link cannot ask for its tokens
                answer = await signed(bus, "https://cloud.example")
                refusal = "bound" if bound else "identity"
                assert (answer.registration, answer.error) == (None, refusal)
                assert store.binding == Binding(None, bound) and cloud.server is None
                assert identity.asked == []  # the robot asks nothing of a part that did not open

    asyncio.run(main())


def test_once_its_identity_opens_the_robot_has_its_cloud_and_set_up() -> None:
    """No restart: About shows the identifier, the link has who the robot is, the other
    modules learn it, and a registration is signed."""

    async def main() -> None:
        for bound in (True, False):
            bus, cloud, identity = Bus(QUEUE), SimCloud(), SimIdentity()
            cloud.knows_robot = bound
            bindings = bus.subscribe(BindingChanged)
            offered = bus.subscribe(SettingOffered)
            store = SimBindingStore(bound=bound)
            ports = {"cloud": cloud, "identity": identity, "binding": store}
            module = CloudModule(
                context("cloud", bus, ports, unopened={"identity"}),
                allowed_classes=["informational"],
                call_timeout=TIMEOUT,
                conversation_backlog=BACKLOG,
            )
            async with running(module):
                assert await within(bindings.get(), TIMEOUT) == BindingChanged(None, bound)
                while offered.pending:
                    await offered.get()
                bus.publish(PortOpened("lights"))  # another module's
                await until(lambda module=module: not module.opened_ports.pending)
                await identity.open()
                bus.publish(PortOpened("identity"))
                robot = await identity.robot_id()
                assert await within(bindings.get(), TIMEOUT) == BindingChanged(robot, bound)
                row = (await within(offered.get(), TIMEOUT)).setting
                assert (row.name, row.value, row.help) == ("cloud.robot", robot, None)
                assert cloud.identity is identity
                if not bound:
                    answer = await signed(bus, "https://cloud.example")
                    assert answer.registration is not None and answer.error is None

    asyncio.run(main())


# ---- settings: what the cloud may do (SEC-9) ----


class RecordingCloud(SimCloud):
    """A simulated cloud that remembers every catalogue it was offered."""

    def __init__(self) -> None:
        super().__init__()
        self.catalogues: list[set[str]] = []

    async def offer(self, capabilities: Any, events: Any, *, conversation: Any = None) -> None:
        self.catalogues.append({capability.name for capability in capabilities})
        await super().offer(capabilities, events, conversation=conversation)


def test_the_owner_chooses_what_the_cloud_may_do() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        cloud = RecordingCloud()
        lamp = Lamp(context("lamp", bus, {}))
        module = cloud_module(bus, cloud)
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert set(cloud.capabilities) == {"lamp.set"}  # informational, as shipped
            bus.publish(SettingChanged("cloud.physical", True))
            await until(lambda: "lamp.move" in cloud.capabilities)
            assert cloud.device is not None
            assert cloud.device.allowed_classes == {SafetyClass.INFORMATIONAL, SafetyClass.PHYSICAL}
            bus.publish(SettingChanged("cloud.informational", False))
            await until(lambda: "lamp.set" not in cloud.capabilities)
            assert (await cloud.call("lamp.set", {"on": True}))[1] == "unknown tool lamp.set"

    asyncio.run(main())


def test_the_cloud_learns_what_the_robot_is_and_its_locale() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert cloud.device == DeviceInfo(
                "robot", "concept-v0", ("vi",), "UTC", {SafetyClass.INFORMATIONAL}
            )
            bus.publish(LocaleChanged(("en", "vi"), "Asia/Ho_Chi_Minh"))
            await until(lambda: cloud.device is not None and cloud.device.languages[0] == "en")
            assert cloud.device.time_zone == "Asia/Ho_Chi_Minh"

    asyncio.run(main())


def test_the_cloud_learns_how_the_robots_updates_go() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        described: list[DeviceInfo] = []
        describe = cloud.describe

        async def recording(device: DeviceInfo) -> None:
            described.append(device)
            await describe(device)

        cloud.describe = recording  # type: ignore[method-assign]
        stable = UpdateState("stable", True, "99.0.0")
        bus.publish(UpdatesChanged(stable))  # the updates module, which starts before
        async with running(lamp, module):
            await until(lambda: cloud.online)
            # The first session already says it: the link was never told less.
            assert [device.update for device in described] == [stable]
            beta = UpdateState("beta", True)
            bus.publish(UpdatesChanged(beta))
            await until(lambda: cloud.device is not None and cloud.device.update == beta)

    asyncio.run(main())


def test_the_modules_hear_when_the_cloud_requires_an_update() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        statuses = bus.subscribe(CloudStatus)
        cloud.require_update()  # before the robot connects: it stays offline
        async with running(lamp, module):
            required = CloudStatus(False, update_required=True)
            assert await within(statuses.get(), TIMEOUT) == required
            cloud.require_update(False)
            assert await within(statuses.get(), TIMEOUT) == CloudStatus(True)
            cloud.require_update(False)  # nothing changed
            cloud.require_update()
            assert await within(statuses.get(), TIMEOUT) == required

    asyncio.run(main())


STABLE = UpdateState("stable", True, "99.0.0")
OWNERS = UpdateState("stable", True, "99.0.0", Install("99.0.0", InstallState.WAITING))


def test_the_owners_update_requests_go_to_the_updates_module_and_back() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        requests = bus.subscribe(UpdateRequested)
        bus.publish(UpdatesChanged(STABLE))
        async with running(lamp, module):
            await until(lambda: cloud.online)
            asked = cloud.ask(UpdateAction.INSTALL, version="99.0.0")
            assert (await within(requests.get(), TIMEOUT)).request == asked
            bus.publish(UpdatesChanged(STABLE, answers="another"))  # not this one's answer
            bus.publish(UpdatesChanged(OWNERS, answers=asked.id))
            assert await cloud.answered(asked) == OWNERS
            await until(lambda: cloud.device is not None and cloud.device.update == OWNERS)
            refused = cloud.ask(UpdateAction.CANCEL, version="99.0.0")
            await within(requests.get(), TIMEOUT)
            bus.publish(UpdatesChanged(OWNERS, refused.id, Refusal.UPDATE_IN_PROGRESS))
            assert await cloud.answered(refused) == Refusal.UPDATE_IN_PROGRESS

    asyncio.run(main())


def test_a_robot_that_does_not_update_itself_refuses_its_owners_requests() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        requests = bus.subscribe(UpdateRequested)
        notices = bus.subscribe(UpdateNoticed)
        async with running(lamp, module):  # and no updates module
            await until(lambda: cloud.online)
            cloud.notify("stable", "99.0.0")
            asked = cloud.ask(UpdateAction.CONFIGURE, automatic=False)
            assert await cloud.answered(asked) == Refusal.NOT_SUPPORTED
            assert (requests.pending, notices.pending) == (0, 0)

    asyncio.run(main())


def test_the_cloud_s_notices_go_to_the_updates_module() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        notices = bus.subscribe(UpdateNoticed)
        bus.publish(UpdatesChanged(STABLE))
        async with running(lamp, module):
            await until(lambda: cloud.online)
            cloud.notify("stable", "99.0.0")
            noticed = await within(notices.get(), TIMEOUT)
            assert noticed.notice == UpdateNotice("stable", "99.0.0")

    asyncio.run(main())


def test_a_request_that_the_updates_module_leaves_unanswered_is_internal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot(timeout=0.05)
        bus.publish(UpdatesChanged(STABLE))
        async with running(lamp, module):
            await until(lambda: cloud.online)
            asked = cloud.ask(UpdateAction.INSTALL, version="99.0.0")
            assert await cloud.answered(asked) == Refusal.INTERNAL
            bus.publish(UpdatesChanged(OWNERS, answers=asked.id))  # too late: a change only
            await until(lambda: cloud.device is not None and cloud.device.update == OWNERS)
            assert await cloud.answered(asked) == Refusal.INTERNAL

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "the updates module did not answer within" in caplog.text


def test_the_first_session_says_whether_set_up_is_open_and_then_each_change() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        bus.publish(SetupChanged(False))  # as the setup module does when it starts
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert cloud.device is not None and cloud.device.setup == SetupState(False)
            bus.publish(SetupChanged(True))
            await until(lambda: cloud.device is not None and cloud.device.setup == SetupState(True))

    asyncio.run(main())


def test_the_app_s_requests_to_open_set_up_go_to_the_setup_module_and_back() -> None:
    """Its answer goes before the change it comes with, and the same when nothing changed:
    set-up already open."""

    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        requests = bus.subscribe(SetupOpenRequested)
        bus.publish(SetupChanged(False))
        async with running(lamp, module):
            await until(lambda: cloud.online)
            for _ in range(2):
                asked = cloud.open_setup()
                assert (await within(requests.get(), TIMEOUT)).request == asked
                bus.publish(SetupChanged(True, answers="another"))  # not this one's answer
                bus.publish(SetupChanged(True, answers=asked.id))
                assert await cloud.answered(asked) == SetupState(True)
                await until(lambda: cloud.device is not None and cloud.device.setup.open)

    asyncio.run(main())


def test_a_robot_whose_setup_module_does_not_run_refuses_to_open_set_up() -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot()
        requests = bus.subscribe(SetupOpenRequested)
        async with running(lamp, module):  # and no setup module
            await until(lambda: cloud.online)
            assert cloud.device is not None and cloud.device.setup is None
            asked = cloud.open_setup()
            assert await cloud.answered(asked) == Refusal.NOT_SUPPORTED
            assert requests.pending == 0

    asyncio.run(main())


def test_a_request_to_open_set_up_left_unanswered_is_internal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def main() -> None:
        bus, cloud, lamp, module = lamp_robot(timeout=0.05)
        bus.publish(SetupChanged(False))
        async with running(lamp, module):
            await until(lambda: cloud.online)
            asked = cloud.open_setup()
            assert await cloud.answered(asked) == Refusal.INTERNAL
            bus.publish(SetupChanged(True, answers=asked.id))  # too late: a change only
            await until(lambda: cloud.device is not None and cloud.device.setup.open)
            assert await cloud.answered(asked) == Refusal.INTERNAL

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert "the setup module did not answer within" in caplog.text


def test_no_session_opens_before_the_robot_knows_its_locale() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        cloud = SimCloud()
        lamp = Lamp(context("lamp", bus, {}))
        module = cloud_module(bus, cloud, locale=False)
        async with running(lamp, module):
            await asyncio.sleep(0.1)
            assert not cloud.online and cloud.device is None
            bus.publish(LocaleChanged(("vi",), "UTC"))  # the system module, starting late
            await until(lambda: cloud.online)

    asyncio.run(main())


def test_kept_choices_apply_before_the_cloud_sees_anything() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        cloud = RecordingCloud()
        lamp = Lamp(context("lamp", bus, {}))
        module = cloud_module(bus, cloud)
        bus.publish(SettingChanged("cloud.informational", False))  # as settings starts
        async with running(lamp, module):
            await until(lambda: cloud.online)
            assert all("lamp.set" not in catalogue for catalogue in cloud.catalogues)

    asyncio.run(main())


def test_the_settings_say_who_the_robot_is_and_whether_it_is_set_up() -> None:
    async def main() -> None:
        bus = Bus(QUEUE)
        cloud = SimCloud()
        cloud.knows_robot = False
        identity = SimIdentity()
        offered = bus.subscribe(SettingOffered)
        module = cloud_module(bus, cloud, store=SimBindingStore(bound=False), identity=identity)
        async with running(module):
            lines: dict[str, Any] = {}

            async def read() -> None:
                while offered.pending:
                    setting = (await offered.get()).setting
                    lines[setting.name] = setting.value

            await read()
            assert lines["cloud.robot"] == await identity.robot_id()
            assert lines["cloud.account"] == "Not set up"
            assert lines["cloud.physical"] is False and lines["cloud.informational"] is True
            cloud.recognise()
            await until(lambda: module.binding.bound)
            await until(lambda: offered.pending)  # told once the binding is saved
            await read()
            assert lines["cloud.account"] == "Set up"

    asyncio.run(main())


# ---- Drop In (ai-platform ADR-0027) ----


class DropInTalker(Module):
    """A module that holds conversations and Drop Ins, as voice does."""

    async def start(self) -> None:
        self.bus.publish(ConversationOffered(self.name, AUDIO, drop_in=True))


async def drop_in_row(offered: Any) -> Any:
    """The last line of ``cloud.drop_in`` that the module offered, of those pending."""
    rows = []
    while offered.pending:
        message = await offered.get()
        if message.setting.name == DROP_IN_SETTING:
            rows.append(message.setting)
    return rows[-1] if rows else None


def drop_in_robot(
    drop_in: bool | None = None,
) -> tuple[Bus, SimCloud, SimBindingStore, Module, CloudModule]:
    bus, cloud = Bus(QUEUE), SimCloud()
    store = SimBindingStore(bound=True)
    store.binding = Binding(None, True, drop_in)
    talker = DropInTalker(context("voice", bus, {}))
    return bus, cloud, store, talker, cloud_module(bus, cloud, store=store)


def test_a_robot_that_holds_drop_ins_reports_its_setting_off_by_default() -> None:
    async def main() -> None:
        bus, cloud, _, talker, module = drop_in_robot()
        offered = bus.subscribe(SettingOffered)
        async with running(talker, module):
            await until(lambda: cloud.online)
            assert cloud.device is not None and cloud.device.drop_in == DropIn()
            await settle()
            assert await drop_in_row(offered) == DROP_IN_OFF

    asyncio.run(main())


def test_the_owner_turns_drop_in_on_in_the_app_and_off_on_the_robot() -> None:
    async def main() -> None:
        bus, cloud, store, talker, module = drop_in_robot()
        offered = bus.subscribe(SettingOffered)
        async with running(talker, module):
            await until(lambda: cloud.online)
            asked = cloud.configure_drop_in(True)
            assert await cloud.answered(asked) == DropIn(on=True, default=False)
            assert store.binding.drop_in is True
            await until(lambda: cloud.device is not None and cloud.device.drop_in.on)
            assert await drop_in_row(offered) == DROP_IN_ON
            again = cloud.configure_drop_in(True)  # the same answer, though nothing changes
            assert await cloud.answered(again) == DropIn(on=True, default=False)
            bus.publish(SettingPressed(DROP_IN_SETTING))
            await until(lambda: store.binding.drop_in is False)
            await until(lambda: cloud.device is not None and not cloud.device.drop_in.on)
            assert cloud.device.drop_in == DropIn(on=False, default=False)
            assert await drop_in_row(offered) == DROP_IN_OFF
            bus.publish(SettingPressed(DROP_IN_SETTING))  # off already: nothing changes
            await settle()
            assert store.binding.drop_in is False

    asyncio.run(main())


@pytest.mark.parametrize(
    ("kept", "answer"),
    [
        (None, DropIn(on=True, default=False)),  # its default: it takes the owner's choice
        (False, DropIn(on=False, default=False)),  # turned off on the robot since: it stands
        (True, DropIn(on=True, default=False)),
    ],
)
def test_a_setting_given_back_is_taken_only_over_the_default(
    kept: bool | None, answer: DropIn
) -> None:
    async def main() -> None:
        _, cloud, store, talker, module = drop_in_robot(kept)
        async with running(talker, module):
            await until(lambda: cloud.online)
            asked = cloud.configure_drop_in(True, take_back=True)
            assert await cloud.answered(asked) == answer
            assert store.binding.drop_in is answer.on

    asyncio.run(main())


def test_a_robot_that_holds_no_drop_ins_takes_none() -> None:
    async def main() -> None:
        bus, cloud, talker, module = talking_robot()
        offered = bus.subscribe(SettingOffered)
        async with running(talker, module):
            await until(lambda: cloud.online)
            assert cloud.device is not None and cloud.device.drop_in is None
            asked = cloud.configure_drop_in(True)
            assert await cloud.answered(asked) == Refusal.NOT_SUPPORTED
            await settle()
            assert await drop_in_row(offered) is None

    asyncio.run(main())


def test_a_robot_revoked_forgets_its_drop_in_setting() -> None:
    async def main() -> None:
        bus, cloud, store, talker, module = drop_in_robot(True)
        bindings = bus.subscribe(BindingChanged)
        async with running(talker, module):
            await until(lambda: cloud.online)
            assert cloud.device is not None and cloud.device.drop_in == DropIn(True, False)
            await within(bindings.get(), TIMEOUT)
            cloud.forget()  # revoked: the setting goes with the registration
            assert not (await within(bindings.get(), TIMEOUT)).bound
            assert store.binding.drop_in is None
            cloud.recognise()
            assert (await within(bindings.get(), TIMEOUT)).bound
            await until(lambda: cloud.device is not None and cloud.device.drop_in == DropIn())

    asyncio.run(main())
