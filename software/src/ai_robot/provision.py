# SPDX-License-Identifier: MIT
"""``ai-robot provision``: set the robot up on a developer's own ai-cloud, without
Bluetooth (docs/decisions/0024-provisioning-for-development.md).

It plays the owner's app of set-up (platform/protocols/app/README.md): it signs a test
person in with the cloud's development provider, finds or creates their home, takes a
challenge to register a device there, has the robot's identity sign the registration and
keeps the binding as set-up does, relays the registration, and signs out. The robot,
started afterwards, asks that cloud for its token, and is bound once one comes.

It signs in only with the development provider, which a cloud in production does not
have, and takes no token of any kind: it cannot add a robot to a real account.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp

from ai_robot.adapters.http import read_body
from ai_robot.adapters.websocket.tokens import MAX_ANSWER
from ai_robot.app import App
from ai_robot.core.checks import positive
from ai_robot.core.config import get_table, platform_dir
from ai_robot.core.data import Schema, read_json
from ai_robot.core.factory import create
from ai_robot.modules.cloud import registration
from ai_robot.ports.binding import Binding, BindingStore
from ai_robot.ports.cloud import Cloud, check_url
from ai_robot.ports.identity import Identity

log = logging.getLogger(__name__)

# Fixed by the app API (platform/protocols/app/README.md).
API = "/app/v1"
TOKEN_PATH = "/app/token"
REVOKE_PATH = "/app/revoke"
PROBLEMS = "/problems/"  # in a problem's type, before its code (Errors)
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"  # The exchange
ID_TOKEN = "urn:ietf:params:oauth:token-type:id_token"
PAGE_SIZE = 50  # the most homes a page holds (Paging)
SCHEMA = "platform/protocols/app/schema.json"
# The definitions of its schema that the command checks what it sends and reads against.
DEFINITIONS = (
    "nonce_response",
    "development_id_token_request",
    "development_id_token_response",
    "token_exchange_request",
    "token_response",
    "revoke_request",
    "home_list",
    "home_create",
    "home",
    "device_challenge",
    "device_registration",
    "name",
    "device",
    "problem",
    "oauth_error",
)

# What the person can do about a refusal, by its status or its code.
NO_DEVELOPMENT = (
    "this cloud has no development sign-in: provision works only with a developer's own "
    "cloud, whose development provider is on"
)
HINTS: Mapping[str, str] = {
    "device_taken": (
        "the robot is in another home, or its key or identifier is another device's: "
        "remove it there, or reset the robot"
    ),
    "role_required": (
        "only the home's owner and its members may add devices to it, or, on a cloud of "
        "before the app API 1.18, its owner and admins"
    ),
    "device_limit_reached": "the home has as many devices as it may have",
    "home_limit_reached": "the account is in as many homes as it may be",
}
# The cloud answers 400 to a time zone it does not know (Homes); the schema checks the rest.
UNKNOWN_ZONE = "give a time zone that the cloud knows, an IANA name such as Asia/Ho_Chi_Minh"


class Refused(Exception):
    """The command stopped: why, and what to do, naming no token or other secret."""


@dataclass(frozen=True, slots=True)
class Request:
    """What the developer asked for: the cloud's address for apps, the test person, and
    the home, with its time zone and languages should the account have none so named."""

    cloud: str
    email: str
    name: str
    home: str
    time_zone: str | None = None
    languages: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the command did."""

    robot: str  # the robot's identifier
    home: str  # the home's name
    home_created: bool
    device: str  # the device's identifier in the cloud, which is the robot's
    registered: bool  # registered now; false when the home held it already
    server: str  # the address the robot reaches its cloud at


class Settings:
    """``[provision]`` of the configuration, explained in ``config/base.toml``."""

    def __init__(
        self, *, client_id: str, session_label: str, timeout: float, home_pages: int
    ) -> None:
        if not client_id:
            raise ValueError("client_id must not be empty")
        if home_pages < 1:
            raise ValueError(f"home_pages must be at least 1, got {home_pages!r}")
        self.client_id = client_id
        self.session_label = session_label
        self.timeout = positive("timeout", timeout)
        self.home_pages = home_pages


async def provision(config: Mapping[str, Any], request: Request) -> Outcome:
    """Set the robot of ``config`` up as ``request`` says. ``ConfigError`` for a mistake
    in the configuration, ``Refused`` for anything else that stops it."""
    settings = create(Settings, "provision", **get_table(config, "provision"))
    app = App(config)
    app.build()  # the robot as it will start, so that a mistake shows here
    identity, store = _lasting(app)
    try:
        cloud = check_url("--cloud", request.cloud, ("https", "http")).rstrip("/")
    except ValueError as error:
        raise Refused(str(error)) from None
    schemas = await asyncio.to_thread(_schemas)
    # Set-up's info gives the cloud this name, which becomes the device's in the home.
    problem = schemas["name"].problem(app.robot.display_name)
    if problem is not None:
        raise Refused(
            f"the robot's name ([robot] display_name) is not one the cloud takes: {problem}"
        )
    async with contextlib.AsyncExitStack() as stack:
        try:
            await identity.open()
        except Exception as error:  # a TPM can fail in many ways, as set-up says
            log.debug("the robot's identity did not open", exc_info=True)
            raise Refused(f"cannot open the robot's identity: {_said(error)}") from None
        stack.push_async_callback(identity.close)
        await store.open()
        stack.push_async_callback(store.close)
        known = await store.load()
        if known.bound:
            raise Refused(
                "the robot is bound to its cloud, and passes to another owner only through "
                "a factory reset, as with set-up; if its cloud no longer knows it, as after "
                "its database was reset, start the robot once, and it learns that"
            )
        http = await stack.enter_async_context(aiohttp.ClientSession())
        api = AppApi(http, cloud, schemas, settings)
        await api.sign_in(request.email, request.name)
        stack.push_async_callback(api.sign_out)
        home, created = await _home(api, request)
        challenge = await api.challenge(home["id"])
        try:
            server = check_url("server", challenge["server"], ("https", "http"))
        except ValueError as error:
            raise Refused(f"the cloud gives devices an address they cannot use: {error}") from None
        try:
            signed = await registration(identity, challenge["challenge"], server)
        except Exception as error:  # as set-up catches it
            log.debug("the robot could not sign its registration", exc_info=True)
            raise Refused(f"the robot's identity cannot sign: {_said(error)}") from None
        # As set-up keeps it: before the cloud has the registration, unbound until the
        # cloud gives the robot a token, with the registration's jti for its assertions,
        # and held, if its home held it, until the server answers (docs/decisions/0038).
        try:
            await store.save(Binding(server, False, registration=signed.jti, held=known.held))
        except OSError as error:
            raise Refused(f"cannot keep the robot's binding: {error}") from None
        device, registered = await api.register(home["id"], signed.token, app.robot.display_name)
        outcome = Outcome(
            robot=await identity.robot_id(),
            home=home["name"],
            home_created=created,
            device=device["id"],
            registered=registered,
            server=server,
        )
    return outcome


def _said(error: Exception) -> str:
    """What an identity's error says: its kind, and its text if it has one."""
    text = str(error)
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


def _lasting(app: App) -> tuple[Identity, BindingStore]:
    """The robot's identity and binding store, if a registration made now can work when
    the robot next starts; otherwise ``Refused``."""
    identity, store, link = (app.adapters.get(port) for port in ("identity", "binding", "cloud"))
    if not (
        isinstance(identity, Identity)
        and isinstance(store, BindingStore)
        and isinstance(link, Cloud)
    ):
        raise Refused("the robot's configuration runs no cloud module: [modules] enabled")
    if not identity.lasting:
        raise Refused(
            "the robot's identity is made afresh at each start, so no cloud could know it: "
            "select the file or tpm identity ([ports.identity] adapter)"
        )
    if not store.lasting:
        raise Refused(
            "the robot keeps its binding in memory only, and would forget its cloud: "
            "select the file binding ([ports.binding] adapter)"
        )
    if not link.reaches_server:
        raise Refused(
            "the robot's cloud is simulated, and would never reach this one: select the "
            "websocket cloud ([ports.cloud] adapter)"
        )
    return identity, store


async def _home(api: AppApi, request: Request) -> tuple[dict[str, Any], bool]:
    """The account's home named as ``request`` says, created if it has none so named;
    whether it was created."""
    named = [home for home in await api.homes() if home["name"] == request.home]
    if len(named) > 1:
        raise Refused(f"the account has {len(named)} homes of that name: give one of them another")
    if named:
        return named[0], False
    if request.time_zone is None or not request.languages:
        raise Refused(
            "the account has no home of that name: give its time zone and languages "
            "(--time-zone, --language) to create it"
        )
    return await api.create_home(request.home, request.time_zone, request.languages), True


def _schemas() -> dict[str, Schema]:
    """The app API's schema, as ``Schema`` reads each of the ``DEFINITIONS``."""
    try:
        root = json.loads((platform_dir() / "app" / "schema.json").read_text(encoding="utf-8"))
        return Schema.definitions(SCHEMA, root, DEFINITIONS)
    except (OSError, ValueError) as error:
        raise Refused(f"cannot read the app API's schema: {error}") from None


class AppApi:
    """The app API at ``cloud``, as the owner's app speaks it, signed in as one person.

    Each answer is read whole, up to ``MAX_ANSWER``, as JSON that every side can hold, and
    checked against the protocol's schema; each request's body is checked before it goes.
    A redirect is refused: aiohttp sends the body again on a 307 or 308, to any origin, and
    the bodies here hold the person's ID token and the robot's registration.
    """

    def __init__(
        self,
        http: aiohttp.ClientSession,
        cloud: str,
        schemas: Mapping[str, Schema],
        settings: Settings,
    ) -> None:
        self.http = http
        self.cloud = cloud
        self.schemas = schemas
        self.settings = settings
        self._access: str | None = None
        self._refresh: str | None = None

    async def sign_in(self, email: str, name: str) -> None:
        """Sign ``email`` in with the development provider, by the path an app takes with
        any ID token: a nonce, the provider's ID token, and the exchange."""
        _, nonce = await self._call(
            "POST", f"{API}/nonces", "get a nonce", "nonce_response", signed_in=False
        )
        _, provider = await self._call(
            "POST",
            f"{API}/development/id-tokens",
            "sign in with the development provider",
            "development_id_token_response",
            body={"nonce": nonce["nonce"], "display_name": name, "email": email},
            kind="development_id_token_request",
            hints={404: NO_DEVELOPMENT},
            signed_in=False,
        )
        _, tokens = await self._call(
            "POST",
            TOKEN_PATH,
            "sign in",
            "token_response",
            form={
                "grant_type": EXCHANGE,
                "subject_token": provider["id_token"],
                "subject_token_type": ID_TOKEN,
                "client_id": self.settings.client_id,
                "session_label": self.settings.session_label,
            },
            kind="token_exchange_request",
            signed_in=False,
        )
        self._access, self._refresh = tokens["access_token"], tokens["refresh_token"]
        log.info("signed in with the development provider")

    async def sign_out(self) -> None:
        """End the session, so that no token of it outlives the command. A failure is
        logged: the session then ends by itself, unused."""
        refresh, self._access, self._refresh = self._refresh, None, None
        if refresh is None:
            return
        form = {"token": refresh, "token_type_hint": "refresh_token"}
        try:
            await self._call(
                "POST",
                REVOKE_PATH,
                "sign out",
                None,
                form={**form, "client_id": self.settings.client_id},
                kind="revoke_request",
                signed_in=False,
            )
        except Refused as error:
            log.warning("%s; the session ends by itself once unused", error)
        else:
            log.info("signed out")

    async def homes(self) -> list[dict[str, Any]]:
        """Every home of the account, reading at most ``home_pages`` pages."""
        homes: list[dict[str, Any]] = []
        token = ""
        for _ in range(self.settings.home_pages):
            query = {"page_size": str(PAGE_SIZE)} | ({"page_token": token} if token else {})
            _, page = await self._call(
                "GET", f"{API}/homes", "list the account's homes", "home_list", query=query
            )
            homes += page["homes"]
            token = page["next_page_token"]
            if not token:
                return homes
        raise Refused(
            f"the account has more homes than {self.settings.home_pages} pages hold "
            "([provision] home_pages)"
        )

    async def create_home(
        self, name: str, time_zone: str, languages: tuple[str, ...]
    ) -> dict[str, Any]:
        _, home = await self._call(
            "POST",
            f"{API}/homes",
            "create the home",
            "home",
            body={"name": name, "time_zone": time_zone, "languages": list(languages)},
            kind="home_create",
            once=True,
            hints={400: UNKNOWN_ZONE},
        )
        log.info("created the home")
        return home

    async def challenge(self, home: str) -> dict[str, Any]:
        """A challenge to register a device in ``home``, with the address devices use."""
        _, challenge = await self._call(
            "POST",
            f"{API}/homes/{home}/device-challenges",
            "give a challenge to register the robot",
            "device_challenge",
        )
        return challenge

    async def register(self, home: str, signed: str, name: str) -> tuple[dict[str, Any], bool]:
        """Relay the robot's registration into ``home``: the device, and whether the cloud
        registered it now (201), rather than holding it already (200)."""
        status, device = await self._call(
            "POST",
            f"{API}/homes/{home}/devices",
            "register the robot",
            "device",
            body={"registration": signed, "name": name},
            kind="device_registration",
            once=True,
        )
        log.info("registered the robot" if status == 201 else "the home holds the robot already")
        return device, status == 201

    async def _call(
        self,
        method: str,
        path: str,
        step: str,
        answer: str | None,
        *,
        body: Mapping[str, Any] | None = None,
        form: Mapping[str, str] | None = None,
        kind: str | None = None,
        query: Mapping[str, str] | None = None,
        hints: Mapping[int, str] | None = None,
        once: bool = False,
        signed_in: bool = True,
    ) -> tuple[int, Any]:
        """Send a request, to ``step`` as an error says it, and return the status and the
        answer, checked against ``$defs/<answer>``. ``body`` goes as JSON, ``form`` as form
        fields; either is checked against ``$defs/<kind>`` first. ``once`` adds an
        ``Idempotency-Key``. A refusal is ``Refused``, with what ``hints`` says of its
        status, or ``HINTS`` of its code."""
        sent = body if body is not None else form
        if kind is not None:
            problem = self.schemas[kind].problem(sent)
            if problem is not None:
                raise Refused(f"cannot {step}: {problem}")
        headers = {"Accept": "application/json"}
        if signed_in:
            headers["Authorization"] = f"Bearer {self._access}"
        if once:
            headers["Idempotency-Key"] = f'"{uuid.uuid4()}"'  # a quoted string (Requests)
        try:
            async with self.http.request(
                method,
                self.cloud + path,
                json=body,
                data=form,
                params=query,
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=self.settings.timeout),
            ) as response:
                status = response.status
                try:
                    read = read_json(await read_body(response, MAX_ANSWER))
                except ValueError:
                    read = None
        except TimeoutError:
            raise Refused(
                f"cannot {step}: the cloud did not answer within {self.settings.timeout} s"
            ) from None
        except aiohttp.ClientError as error:
            raise Refused(f"cannot {step}: {type(error).__name__}: {error}") from None
        if 300 <= status < 400:
            raise Refused(f"cannot {step}: the cloud redirects ({status}), which is not followed")
        if not 200 <= status < 300:
            raise Refused(self._refusal(step, status, read, hints or {}))
        if answer is None:
            return status, read
        problem = self.schemas[answer].problem(read)
        if problem is not None:
            raise Refused(f"cannot {step}: the cloud's answer is not one: {problem}")
        return status, read

    def _refusal(self, step: str, status: int, read: Any, hints: Mapping[int, str]) -> str:
        """What a refusal says: its status, its code if the schema passes one, and what
        to do. The cloud's own text stays out of it."""
        code = None
        if self.schemas["problem"].problem(read) is None:
            _, found, named = read["type"].rpartition(PROBLEMS)
            code = named if found else None  # none in about:blank
        elif self.schemas["oauth_error"].problem(read) is None:
            code = read["error"]
        said = f"the cloud refused to {step} ({status}{f', {code}' if code else ''})"
        hint = hints.get(status) or (HINTS.get(code) if code else None)
        return f"{said}: {hint}" if hint else said
