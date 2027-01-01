# SPDX-License-Identifier: MIT
"""Cloud: the robot's link to ai-cloud."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields, replace
from typing import Any, TypeVar

from ai_robot.core.bus import Message, Subscription
from ai_robot.core.checks import count, positive
from ai_robot.core.data import Schema
from ai_robot.core.jose import b64url, b64url_json, jwt_id
from ai_robot.core.module import Module, ModuleContext
from ai_robot.core.saves import Saves
from ai_robot.core.settings import SettingsHost
from ai_robot.core.tasks import start_task
from ai_robot.messages import (
    BatteryReport,
    BindingChanged,
    CapabilityCall,
    CapabilityCancelled,
    CapabilityOffered,
    CapabilityResult,
    CapabilityWithdrawn,
    CloudStatus,
    ConversationFromCloud,
    ConversationOffered,
    ConversationToCloud,
    EventOffered,
    HomeLeft,
    LocaleChanged,
    MicrophonesChanged,
    PortOpened,
    RegistrationRequested,
    RegistrationSigned,
    ResetStage,
    Resetting,
    RobotEvent,
    Setting,
    SettingKind,
    SettingSection,
    SetupChanged,
    SetupOpenRequested,
    UpdateNoticed,
    UpdateRequested,
    UpdatesChanged,
)
from ai_robot.ports.binding import Binding, BindingStore
from ai_robot.ports.body import BatteryStatus
from ai_robot.ports.cloud import (
    CallCancelled,
    Capability,
    Cloud,
    ConversationRequest,
    DeviceInfo,
    DropIn,
    DropInRequest,
    EventKind,
    SafetyClass,
    SetupRequest,
    SetupState,
    ToolCall,
    check_url,
)
from ai_robot.ports.identity import Identity
from ai_robot.ports.updates import Refusal, UpdateNotice, UpdateRequest, UpdateState

M = TypeVar("M", bound=Message)

# Fixed by the protocol (platform/protocols/setup/README.md, The registration).
REGISTRATION_TYPE = "device-registration+jwt"

# What the settings say of a robot whose identity did not open, in the row of its
# identifier (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7).
UNIDENTIFIED = "Unavailable"
UNIDENTIFIED_HELP = (
    "A part inside the robot is not responding, so it cannot reach the cloud. "
    "Turn it off, then on again; if this keeps happening, it needs service"
)

# How the settings show each safety class (docs/decisions/0016): its title, and what is
# asked before the owner allows it.
CLASS_SETTINGS: dict[SafetyClass, tuple[str, str | None]] = {
    SafetyClass.INFORMATIONAL: ("Show things and play sounds", None),
    SafetyClass.PRIVACY: (
        "Use the camera, start conversations",
        "Let the cloud use the camera and start conversations?",
    ),
    SafetyClass.PHYSICAL: ("Move the robot", "Let the cloud move the robot?"),
    SafetyClass.SYSTEM: (
        "Restart, update, change settings",
        "Let the cloud restart and update the robot?",
    ),
}


# How the settings show the robot's Drop In setting, in the section of the classes:
# its owner turns it on in the app, and the robot only turns it off (ADR-0027,
# decision 1; platform/protocols/cloud/README.md, Drop In, Its setting).
DROP_IN_SETTING = "cloud.drop_in"
DROP_IN_ON = Setting(
    DROP_IN_SETTING,
    SettingKind.ACTION,
    SettingSection.CLOUD,
    "Turn off Drop In",
    help="People of the home can drop in from the app, to talk through the robot",
    confirm="Turn off Drop In?",
    confirm_lines=("Only the home's owner can turn it on again, in the app.",),
    confirm_label="Turn off",
)
DROP_IN_OFF = Setting(
    DROP_IN_SETTING,
    SettingKind.INFO,
    SettingSection.CLOUD,
    "Drop In",
    "Off",
    help="The home's owner can turn it on in the app",
)


@dataclass(frozen=True, slots=True)
class Registration:
    """A registration the robot signed: ``token``, the JWT that the app relays, and
    ``jti``, its identifier, which the robot keeps for its assertions (platform/protocols/
    setup/README.md, The registration). Neither is logged, nor shown in a ``repr``
    (SEC-5): a held robot's way back rests on the ``jti``."""

    token: str = field(repr=False)
    jti: str = field(repr=False)


async def registration(identity: Identity, challenge: str, server: str) -> Registration:
    """The robot's registration with ``server`` for ``challenge``: a JWT signed with
    ES256 by its key, which carries the public key (platform/protocols/setup/README.md)."""
    robot = await identity.robot_id()
    header = {"alg": "ES256", "typ": REGISTRATION_TYPE, "jwk": dict(await identity.public_key())}
    jti = jwt_id()
    claims = {
        "iss": robot,
        "sub": robot,
        "aud": server,
        "nonce": challenge,
        "jti": jti,
    }
    signed = f"{b64url_json(header)}.{b64url_json(claims)}"
    return Registration(f"{signed}.{b64url(await identity.sign(signed.encode('ascii')))}", jti)


@dataclass(frozen=True, slots=True)
class Offer:
    """A capability in the catalogue, with its owner and its compiled schemas."""

    owner: str
    capability: Capability
    inputs: Schema
    limits: Schema | None
    outputs: Schema | None


class CloudModule(Module):
    """Connects the robot to the cloud (platform/protocols/cloud/README.md).

    - Capabilities: modules offer them on the bus (``CapabilityOffered``). The cloud
      sees those whose safety class the robot's owner allows (``allowed_classes``), a
      setting the cloud cannot change (requirements SEC-9). This module checks each
      call's arguments against the capability's input schema, hands the call to the
      capability's owner (``CapabilityCall``) and returns the owner's
      ``CapabilityResult``, or an error after ``call_timeout`` seconds.
    - Events: modules declare them (``EventOffered``) and publish them (``RobotEvent``);
      the link sends those the cloud subscribed to.
    - Conversations: once a module offers to hold them (``ConversationOffered``), the
      link offers them too. This module carries the module's part
      (``ConversationToCloud``) to the link, with the robot's context in each request,
      and the cloud's part back (``ConversationFromCloud``). It tells the link whether
      the microphones are on (``MicrophonesChanged``): while they are off, the cloud
      cannot open a conversation to listen.
    - Drop In: if the module that holds conversations holds Drop Ins too, the robot
      takes them while its owner's setting is on, which goes with its registration in
      the binding. The cloud turns it on or off (``drop_in.configure``) and gives it
      back after a loss of data; the settings only turn it off (``cloud.drop_in``).
    - What the robot is: its kind and model, its languages and time zone, which the
      system module tells (``LocaleChanged``), the classes its owner allows, and its
      updates, which the updates module tells (``UpdatesChanged``). The link says them to
      the cloud, and what changes.
    - Updates: the owner's requests, which the cloud relays, go to the updates module
      (``UpdateRequested``), whose answer the link sends in the order of the changes it
      tells with it; a robot that reports no updates refuses them (``not_supported``),
      and one whose updates module does not answer within ``call_timeout`` answers
      ``internal``. The owner's choices that the cloud's hello gives back go the same way,
      before the link sends anything else (``UpdateAction.TAKE_BACK``; A device that lost
      its data). The cloud's notices of a release go to it too (``UpdateNoticed``).
    - Opening set-up: whether set-up is open, which the setup module tells
      (``SetupChanged``), is part of what the robot is. The app's requests to open it,
      which the cloud relays, go to the setup module (``SetupOpenRequested``) the same
      way as update requests, with the same timeout; a robot whose setup module does not
      run reports nothing of it and refuses them (``not_supported``).
    - ``CloudStatus`` tells the other modules when a session opens and closes, whether
      it has conversations, and whether the cloud requires an update.
    - The robot's ``identity`` proves who it is when the link asks the server for its
      tokens (docs/decisions/0010-device-identity.md). If it does not open, as when the
      TPM does not answer, the robot runs without the cloud and without set-up, and its
      settings say why (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7), until
      it opens (``PortOpened``).
    - Set-up: this module signs the robot's registration (``RegistrationRequested``,
      ``RegistrationSigned``), then asks the server it names for the robot's tokens. The
      robot is bound once that server accepts it, and unbound when the server no longer
      knows it; ``binding`` keeps that across restarts, and ``BindingChanged`` tells the
      other modules (platform/protocols/setup/README.md). ``binding`` also keeps the
      ``jti`` of the registration that the robot signed last, which its assertions name;
      a server that holds the robot for its home, for a registration that its home did
      not bind, leaves it unbound and held, with its server and that ``jti``, until a
      person of the home sets it up again or confirms it (platform/protocols/cloud/
      README.md, Held for its home). ``binding`` keeps the hold too, as it keeps that the
      robot is bound, so that set-up knows it from the robot's start
      (docs/decisions/0038-a-held-robot-keeps-its-hold.md). Its saves run one at a time,
      in the order asked, so that the last to land is the binding in memory, and the last
      lands before the module stops.
    - Settings (docs/decisions/0016): one switch for each safety class, which the owner
      changes at the robot only (SEC-9). The owner's choices apply before the first
      session; ``allowed_classes`` is what they are as shipped.
    - A factory reset (``Resetting``, docs/decisions/0023-factory-reset.md): the link
      takes the robot out of its home, and ``HomeLeft`` says whether it could. The
      binding, which the reset erases, is no longer kept from then on.
    """

    owns = ("cloud", "identity", "binding")
    optional = ("identity",)

    def __init__(
        self,
        ctx: ModuleContext,
        *,
        allowed_classes: list[str],
        call_timeout: float,
        conversation_backlog: int,
    ) -> None:
        super().__init__(ctx)
        known = {safety.value for safety in SafetyClass}
        unknown = sorted(set(allowed_classes) - known)
        if unknown:
            raise ValueError(
                f"allowed_classes: unknown classes {unknown} (known: {', '.join(sorted(known))})"
            )
        self.allowed = frozenset(SafetyClass(name) for name in allowed_classes)
        self.call_timeout = positive("call_timeout", call_timeout)
        self.settings = SettingsHost(self)
        for safety, (title, confirm) in CLASS_SETTINGS.items():
            self.settings.add(
                Setting(
                    f"cloud.{safety.value}",
                    SettingKind.VALUE,
                    SettingSection.CLOUD,
                    title,
                    safety in self.allowed,
                    schema={"type": "boolean"},
                    confirm=confirm,
                ),
                self._allower(safety),
            )
        self._offering = False  # whether the link has had the catalogue yet
        self.link = self.port("cloud", Cloud)
        self.identity = self.port("identity", Identity)
        self.store = self.port("binding", BindingStore)
        self.binding = Binding()
        self._saves = Saves(self, "the robot's binding")  # one at a time, in order
        self.robot_id: str | None = None  # none until its identity opens
        self.capabilities: dict[str, Offer] = {}  # by name
        self.events: dict[str, tuple[EventKind, Schema]] = {}
        self.conversing: ConversationOffered | None = None  # the module that holds them
        self.battery: BatteryStatus | None = None
        self.locale: LocaleChanged | None = None  # the robot's languages and time zone
        self.update: UpdateState | None = None  # the robot's updates, once told
        self.setup: SetupState | None = None  # whether set-up is open, once told
        self.online = False
        self.update_required = False
        self._calls: dict[str, asyncio.Task[None]] = {}  # call id -> the task answering it
        self._results: dict[str, asyncio.Future[CapabilityResult]] = {}
        # The requests that the updates or setup module has not answered yet, by id.
        self._asked: dict[str, tuple[UpdateRequest | SetupRequest, asyncio.Future[None]]] = {}
        self._asking: set[asyncio.Task[None]] = set()  # the tasks that hand them over
        self._warned: set[str] = set()
        self.subscriptions: list[Subscription[Any]] = []
        self.offers = self._subscribe(CapabilityOffered)
        self.withdrawals = self._subscribe(CapabilityWithdrawn)
        self.event_offers = self._subscribe(EventOffered)
        self.robot_events = self._subscribe(RobotEvent)
        self.results = self._subscribe(CapabilityResult)
        self.conversation_offers = self._subscribe(ConversationOffered)
        self.said = self._subscribe(
            ConversationToCloud, maxsize=count("conversation_backlog", conversation_backlog)
        )
        self.batteries = self._subscribe(BatteryReport)
        self.registrations = self._subscribe(RegistrationRequested)
        self.locales = self._subscribe(LocaleChanged)
        self.updates = self._subscribe(UpdatesChanged)
        self.setups = self._subscribe(SetupChanged)
        self.microphones = self._subscribe(MicrophonesChanged)
        self.resets = self._subscribe(Resetting)
        self.opened_ports = self._subscribe(PortOpened)
        self._drop_in_offered = False  # whether the settings show cloud.drop_in

    def _subscribe(self, kind: type[M], maxsize: int | None = None) -> Subscription[M]:
        subscription = self.bus.subscribe(kind, maxsize=maxsize)
        self.subscriptions.append(subscription)
        return subscription

    async def start(self) -> None:
        self._saves.begin()
        if self.opened("identity"):
            self.robot_id = await self.identity.robot_id()
        else:
            self.log.error("the robot has no identity, so no cloud and no set-up, until it opens")
        self.binding = await self.store.load()
        about = SettingKind.INFO, SettingSection.ABOUT
        self.settings.add(Setting("cloud.account", *about, "Owner's account", self._account()))
        if self.robot_id is not None:
            self.settings.add(Setting("cloud.robot", *about, "Identifier", self.robot_id))
            await self.link.identify(self.identity)
        else:
            self.settings.add(
                Setting("cloud.robot", *about, "Identifier", UNIDENTIFIED, help=UNIDENTIFIED_HELP)
            )
        self.settings.offer()
        if self.binding.server is not None:
            try:
                await self.link.serve(self.binding.server, self.binding.registration)
            except ValueError as error:
                self.log.error("the robot's server cannot be used: %s", error)
        self._tell_binding()

    async def run(self) -> None:
        # The owner's choices first: the cloud sees only the classes they allow (SEC-9).
        await self.settings.apply_pending()
        # Take what the modules offered while they started, and the robot's locale,
        # updates and set-up if the system, updates and setup modules have said them, so
        # that the first session already lists it all; the link connects once it knows.
        while self.locales.pending:
            self.locale = await self.locales.get()
        while self.updates.pending:
            self.update = (await self.updates.get()).update
        while self.setups.pending:
            self.setup = SetupState((await self.setups.get()).open)
        while self.conversation_offers.pending:  # whether it takes Drop Ins, described
            self._on_conversation_offer(await self.conversation_offers.get())
        await self._describe()
        while self.offers.pending:
            self._on_offer(await self.offers.get())
        while self.event_offers.pending:
            self._on_event_offer(await self.event_offers.get())
        await self._offer()
        self._offering = True
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._follow(self.offers, self._changed(self._on_offer)))
            tasks.create_task(self._follow(self.withdrawals, self._changed(self._on_withdrawal)))
            tasks.create_task(self._follow(self.event_offers, self._changed(self._on_event_offer)))
            tasks.create_task(self._follow(self.conversation_offers, self._conversations))
            tasks.create_task(self._follow(self.robot_events, self._on_robot_event))
            tasks.create_task(self._follow(self.results, self._on_result))
            tasks.create_task(self._follow(self.batteries, self._on_battery))
            tasks.create_task(self._follow(self.said, self._say))
            tasks.create_task(self._follow(self.registrations, self._register))
            tasks.create_task(self._follow(self.locales, self._on_locale))
            tasks.create_task(self._follow(self.updates, self._on_update))
            tasks.create_task(self._follow(self.setups, self._on_setup))
            tasks.create_task(self._follow(self.microphones, self._on_microphones))
            tasks.create_task(self._follow(self.resets, self._on_reset))
            tasks.create_task(self._follow(self.opened_ports, self._on_port_opened))
            tasks.create_task(self._saves.serve())
            tasks.create_task(self.settings.serve())
            tasks.create_task(self._serve_calls())
            tasks.create_task(self._hear())
            tasks.create_task(self._follow_status())

    async def stop(self) -> None:
        for task in [*self._calls.values(), *self._asking]:
            task.cancel()
        for subscription in self.subscriptions:
            subscription.close()
        self.settings.close()
        await self._saves.close()  # the binding's last change lands, as a Drop In turned off

    @staticmethod
    async def _follow(
        subscription: Subscription[M], handle: Callable[[M], Awaitable[None]]
    ) -> None:
        async for message in subscription:
            await handle(message)

    def _changed(self, update: Callable[[M], None]) -> Callable[[M], Awaitable[None]]:
        """``update``, then tell the link what the robot offers now."""

        async def handle(message: M) -> None:
            update(message)
            await self._offer()

        return handle

    # ---- settings ----

    def _allower(self, safety: SafetyClass) -> Callable[[bool], Awaitable[None]]:
        """What applies the owner's switch for ``safety``."""

        async def allow(on: bool) -> None:
            allowed = self.allowed | {safety} if on else self.allowed - {safety}
            if allowed == self.allowed:
                return
            self.allowed = allowed
            self.log.info("the owner %s the cloud %s", "allows" if on else "forbids", safety)
            if self._offering:  # the cloud learns it at once, and sees the new catalogue
                await self._describe()
                await self._offer()

        return allow

    def _account(self) -> str:
        if self.binding.bound:
            return "Set up"
        return "Held by its home" if self.binding.held else "Not set up"

    # ---- the catalogue ----

    def _on_offer(self, message: CapabilityOffered) -> None:
        capability = message.capability
        current = self.capabilities.get(capability.name)
        if current is not None and current.owner != message.owner:
            self.log.error(
                "%s offers capability %s, which %s already offers; ignored",
                message.owner,
                capability.name,
                current.owner,
            )
            return
        limits = capability.limits
        outputs = capability.output_schema
        self.capabilities[capability.name] = Offer(
            message.owner,
            capability,
            Schema(f"{capability.name} input_schema", capability.input_schema),
            None if limits is None else Schema(f"{capability.name} limits", limits),
            None if outputs is None else Schema(f"{capability.name} output_schema", outputs),
        )
        if capability.safety not in self.allowed:
            self.log.info(
                "capability %s (%s) is kept from the cloud: allowed_classes",
                capability.name,
                capability.safety,
            )

    def _on_withdrawal(self, message: CapabilityWithdrawn) -> None:
        current = self.capabilities.get(message.name)
        if current is not None and current.owner == message.owner:
            del self.capabilities[message.name]

    def _on_event_offer(self, message: EventOffered) -> None:
        kind = message.kind
        self.events[kind.name] = (kind, Schema(f"{kind.name} schema", kind.schema))

    def _on_conversation_offer(self, message: ConversationOffered) -> None:
        if self.conversing is not None and self.conversing.owner != message.owner:
            self.log.error(
                "%s offers to hold conversations, which %s already does; ignored",
                message.owner,
                self.conversing.owner,
            )
            return
        self.conversing = message
        if message.drop_in and not self._drop_in_offered:
            self._drop_in_offered = True
            self.settings.add(DROP_IN_ON, self._turn_off_drop_in)
            self._show_drop_in()
            self.settings.offer()

    async def _conversations(self, message: ConversationOffered) -> None:
        self._on_conversation_offer(message)
        await self._offer()
        await self._describe()  # whether it takes Drop Ins

    # ---- Drop In ----

    def _drop_in(self) -> DropIn | None:
        """The robot's Drop In setting, if it takes Drop Ins: off, as its default, until
        its owner chooses."""
        if self.conversing is None or not self.conversing.drop_in:
            return None
        chosen = self.binding.drop_in
        return DropIn(on=chosen is True, default=chosen is None)

    def _show_drop_in(self) -> None:
        setting = self._drop_in()
        if setting is None or not self._drop_in_offered:
            return
        row = DROP_IN_ON if setting.on else DROP_IN_OFF
        shown = {each.name: getattr(row, each.name) for each in fields(row) if each.name != "name"}
        self.settings.change(DROP_IN_SETTING, **shown)

    async def _turn_off_drop_in(self, _: object) -> None:
        """The owner turned Drop In off on the robot, which ends one under way."""
        setting = self._drop_in()
        if setting is not None and setting.on:
            self.log.info("Drop In turned off on the robot")
            await self._set_drop_in(False)

    async def _on_drop_in(self, request: DropInRequest) -> None:
        """The cloud sets the robot's Drop In setting (``drop_in.configure``), or gives
        it back after a loss of data, which the robot takes only while it holds its
        default: one turned off on the robot since stands (Drop In, Its setting)."""
        setting = self._drop_in()
        if setting is None:
            await self.link.answer(request, Refusal.NOT_SUPPORTED)
        elif request.take_back and not setting.default:
            await self.link.answer(request, setting)
        else:
            self.log.info("the cloud turns Drop In %s", "on" if request.on else "off")
            await self._set_drop_in(request.on, answering=request)

    async def _set_drop_in(self, on: bool, answering: DropInRequest | None = None) -> None:
        self.binding = replace(self.binding, drop_in=on)
        await self._keep()
        self._show_drop_in()
        setting = self._drop_in()
        if answering is not None and setting is not None:
            await self.link.answer(answering, setting)
        await self._describe()  # which ends a Drop In under way, if it is off

    async def _on_locale(self, message: LocaleChanged) -> None:
        self.locale = message
        await self._describe()

    async def _on_update(self, message: UpdatesChanged) -> None:
        self.update = message.update
        await self._answered(message.answers, message.refused or message.update)
        await self._describe()

    async def _on_setup(self, message: SetupChanged) -> None:
        self.setup = SetupState(message.open)
        await self._answered(message.answers, self.setup)
        await self._describe()

    async def _answered(self, answers: str | None, answer: UpdateState | SetupState) -> None:
        """Send ``answer`` to the request that ``answers`` names, if it still waits for
        one: before the changes it comes with, so that the cloud gets it first."""
        asked = None if answers is None else self._asked.pop(answers, None)
        if asked is not None:
            request, answered = asked
            await self.link.answer(request, answer)
            if not answered.done():  # its wait may have ended meanwhile
                answered.set_result(None)

    async def _ask(self, request: UpdateRequest | SetupRequest) -> None:
        """Hand the owner's ``request`` to the module that holds it, the updates module or
        setup, whose answer comes with the changes it tells (``_on_update``,
        ``_on_setup``)."""
        if isinstance(request, SetupRequest):
            held, asking, holder = self.setup, SetupOpenRequested(request), "setup"
        else:
            held, asking, holder = self.update, UpdateRequested(request), "updates"
        if held is None:
            await self.link.answer(request, Refusal.NOT_SUPPORTED)
            return
        answered = asyncio.get_running_loop().create_future()
        self._asked[request.id] = request, answered
        try:
            self.bus.publish(asking)
            async with asyncio.timeout(self.call_timeout):
                await answered
        except TimeoutError:
            self.log.error("the %s module did not answer within %g s", holder, self.call_timeout)
            if self._asked.pop(request.id, None) is not None:
                await self.link.answer(request, Refusal.INTERNAL)
        finally:
            self._asked.pop(request.id, None)

    async def _describe(self) -> None:
        """Tell the link what the robot is, once the system module has said its locale."""
        if self.locale is None:
            return
        await self.link.describe(
            DeviceInfo(
                self.robot.kind,
                self.robot.model,
                self.locale.languages,
                self.locale.time_zone,
                self.allowed,
                self.update,
                drop_in=self._drop_in(),
                setup=self.setup,
            )
        )

    async def _offer(self) -> None:
        await self.link.offer(
            [
                offer.capability
                for _, offer in sorted(self.capabilities.items())
                if offer.capability.safety in self.allowed
            ],
            [kind for _, (kind, _) in sorted(self.events.items())],
            conversation=None if self.conversing is None else self.conversing.audio,
        )

    # ---- calls ----

    async def _serve_calls(self) -> None:
        while True:
            request = await self.link.request()
            if isinstance(request, UpdateNotice):
                if self.update is not None:  # only a robot that updates itself reads it
                    self.bus.publish(UpdateNoticed(request))
                continue
            if isinstance(request, DropInRequest):
                await self._on_drop_in(request)
                continue
            if isinstance(request, UpdateRequest | SetupRequest):
                task = start_task(self._ask(request), "a request from the app", self.log)
                self._asking.add(task)
                task.add_done_callback(self._asking.discard)
                continue
            if isinstance(request, CallCancelled):
                task = self._calls.pop(request.id, None)
                if task is not None:
                    task.cancel()
                    self.bus.publish(CapabilityCancelled(request.id))
                continue
            task = start_task(self._answer(request), f"the call of {request.name!r}", self.log)
            self._calls[request.id] = task
            task.add_done_callback(lambda done, call=request.id: self._forget(call, done))

    def _forget(self, call: str, task: asyncio.Task[None]) -> None:
        if self._calls.get(call) is task:
            del self._calls[call]

    async def _answer(self, call: ToolCall) -> None:
        offer = self.capabilities.get(call.name)
        if offer is None or offer.capability.safety not in self.allowed:
            await self.link.reply(call, error=f"unknown capability {call.name}")
            return
        problem = offer.inputs.problem(call.arguments)
        if problem is None and offer.limits is not None:
            problem = offer.limits.problem(call.arguments)
        if problem is not None:
            await self.link.reply(call, error=f"invalid arguments: {problem}")
            return
        result = asyncio.get_running_loop().create_future()
        self._results[call.id] = result
        try:
            self.bus.publish(CapabilityCall(call.id, call.name, call.arguments))
            async with asyncio.timeout(self.call_timeout):
                outcome = await result
        except TimeoutError:
            await self.link.reply(
                call, error=f"{call.name} did not answer within {self.call_timeout:g} s"
            )
            return
        finally:
            self._results.pop(call.id, None)
        if outcome.error is not None:
            await self.link.reply(call, error=outcome.error)
            return
        if offer.outputs is not None:
            problem = offer.outputs.problem(outcome.data)
            if problem is not None:
                self.log.error("%s returned data that breaks its schema: %s", call.name, problem)
                await self.link.reply(call, error="internal error")
                return
        await self.link.reply(call, data=outcome.data)

    async def _on_result(self, message: CapabilityResult) -> None:
        result = self._results.get(message.call)
        if result is not None and not result.done():
            result.set_result(message)

    # ---- events and status ----

    async def _on_robot_event(self, message: RobotEvent) -> None:
        entry = self.events.get(message.name)
        if entry is None:
            self._warn_once(message.name, "event %s was never offered; dropped", message.name)
            return
        problem = entry[1].problem(message.data)
        if problem is not None:
            self._warn_once(
                message.name, "event %s breaks its schema (%s); dropped", message.name, problem
            )
            return
        await self.link.emit(message.name, message.data)

    def _warn_once(self, key: str, text: str, *args: object) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self.log.warning(text, *args)

    async def _follow_status(self) -> None:
        while True:
            status = await self.link.status()
            said = (status.bound, status.held)
            if status.bound is not None and said != (self.binding.bound, self.binding.held):
                await self._bind(status.bound, status.held)
            if (status.online, status.update_required) == (self.online, self.update_required):
                continue
            if status.online != self.online:
                if status.online:
                    events = ", ".join(sorted(status.events)) or "none"
                    self.log.info("cloud session %s open; events: %s", status.session, events)
                else:
                    self.log.info("cloud session closed")
            self.online, self.update_required = status.online, status.update_required
            self.bus.publish(CloudStatus(status.online, status.conversations, self.update_required))

    # ---- the identity ----

    async def _on_port_opened(self, message: PortOpened) -> None:
        """The robot's identity opened, after it did not when the robot started: the robot
        goes on as if it had. So too during a reset, which can then leave the home."""
        if message.port != "identity":
            return
        self.robot_id = await self.identity.robot_id()
        self.log.info("the robot has its identity: it can have the cloud and set-up")
        self.settings.change("cloud.robot", value=self.robot_id, help=None)
        await self.link.identify(self.identity)
        self._tell_binding()

    # ---- set-up ----

    async def _keep(self) -> None:
        """Save the binding. If it cannot be saved, the robot goes on with it in memory.

        Saves run one at a time, in the order they were asked, each of the binding as it is
        once its turn comes, so that the last to land is the binding in memory; one whose
        caller is cancelled, as at a stop, runs all the same. None begins once a factory
        reset began (``Saves``)."""
        await self._saves.run(self._save)

    async def _save(self) -> None:
        try:
            await self.store.save(self.binding)
        except OSError as error:
            self.log.error("cannot keep the robot's binding: %s", error)

    async def _bind(self, bound: bool, held: bool) -> None:
        """The server said that it accepts the robot, no longer knows it, or that its home
        holds it: not bound then, keeping its server and its registration, so that a person
        of that home at hand can set it up again, or confirm it (Held for its home)."""
        # The Drop In setting goes with the registration: one that the server no longer
        # knows starts from its default, off (Drop In, Its setting).
        drop_in = self.binding.drop_in if bound else None
        self.binding = replace(self.binding, bound=bound, drop_in=drop_in, held=held)
        await self._keep()
        self._show_drop_in()
        await self._describe()
        self.settings.update("cloud.account", self._account())
        if bound:
            self.log.info("the robot's server accepts it: it is set up")
        elif held:
            self.log.warning(
                "the robot's home holds it: it serves no one until a person there acts"
            )
        else:
            self.log.warning("the robot's server does not know it: it must be set up")
        self._tell_binding()

    def _tell_binding(self) -> None:
        binding, within = self.binding, self.link.asks_again_within
        self.bus.publish(BindingChanged(self.robot_id, binding.bound, binding.held, within))

    async def _on_reset(self, message: Resetting) -> None:
        if message.stage is not ResetStage.LEAVING:
            return
        if self.binding.server is None and not self.binding.bound:
            left = True  # never set up: the robot is in no home
        else:
            left = await self.link.leave()
        self.bus.publish(HomeLeft(left))

    async def _register(self, request: RegistrationRequested) -> None:
        """Sign the registration the app asked for, then use the server it names."""

        def refuse(error: str, detail: str) -> None:
            self.bus.publish(RegistrationSigned(request.request, error=error, detail=detail))

        if self.binding.bound:
            refuse("bound", "the robot is bound: a new owner needs a reset")
            return
        try:
            server = check_url("server", request.server, ("https", "http"))
        except ValueError as error:
            refuse("server", str(error))
            return
        if self.robot_id is None:  # set-up stays closed; an app may ask all the same
            refuse("identity", "the robot's identity did not open")
            return
        try:
            signed = await registration(self.identity, request.challenge, server)
        except Exception as error:  # a TPM can fail in many ways; set-up must say so
            self.log.exception("the robot could not sign its registration")
            refuse("identity", f"the robot could not sign: {type(error).__name__}")
            return
        # Kept with its server, so that every assertion names it from now on, across
        # restarts, until the robot signs another or loses its data (Held for its home).
        # A hold stands until the server answers for this registration, as BindingChanged
        # last told the other modules.
        self.binding = Binding(server, False, registration=signed.jti, held=self.binding.held)
        await self._keep()
        self._show_drop_in()
        await self._describe()
        await self.link.serve(server, signed.jti)
        self.log.info("the robot signed its registration")
        self.bus.publish(RegistrationSigned(request.request, signed.token))

    # ---- conversations ----

    async def _on_battery(self, message: BatteryReport) -> None:
        self.battery = message.status

    async def _on_microphones(self, message: MicrophonesChanged) -> None:
        await self.link.listening(message.on)

    async def _say(self, message: ConversationToCloud) -> None:
        part = message.part
        if isinstance(part, ConversationRequest):
            part = replace(part, context=self._context())
        await self.link.converse(part)

    def _context(self) -> dict[str, Any]:
        """The robot's situation, for the cloud, when it asks for a conversation (IO-4)."""
        battery = self.battery
        percent = None if battery is None else battery.percent
        if percent is not None:  # a reading may stray: keep the message valid
            percent = min(100.0, max(0.0, percent)) if math.isfinite(percent) else None
        return {"battery": percent, "charging": None if battery is None else battery.charging}

    async def _hear(self) -> None:
        while True:
            self.bus.publish(ConversationFromCloud(await self.link.conversation()))
            # Parts may come many at once, such as pieces of text: let the module that
            # holds the conversation take each one before the next, so that its queue
            # does not overflow.
            await asyncio.sleep(0)
