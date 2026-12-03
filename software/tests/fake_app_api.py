# SPDX-License-Identifier: MIT
"""ai-cloud's app API as ``ai-robot provision`` needs it (platform/protocols/app/README.md):
the development sign-in, the exchange and signing out, homes, and adding a device.

Every request is checked against the protocol's schema, and what breaks it is kept in
``problems``. Registrations are checked with PyJWT, a JWT library of its own, as the
cloud checks them (platform/protocols/setup/README.md, The registration); a device it
registers becomes one that ``cloud``, the fake cloud of the cloud link, knows.
"""

from __future__ import annotations

import datetime
import inspect
import json
import secrets
import uuid
import zoneinfo
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import jwt
from aiohttp import web
from fake_cloud import FakeCloud

from ai_robot.core.data import Schema, read_json

SCHEMA = Path(__file__).resolve().parents[2] / "platform" / "protocols" / "app" / "schema.json"
REGISTRATION_TYPE = "device-registration+jwt"
ACCESS_TYPE = "urn:ietf:params:oauth:token-type:access_token"


# What the requests it checks carry.
REQUESTS = (
    "development_id_token_request",
    "token_exchange_request",
    "revoke_request",
    "home_create",
    "device_registration",
)


def problem(status: int, code: str) -> web.Response:
    """A Problem Details answer, as the app API answers an error (Errors)."""
    body = {"type": f"/app/v1/problems/{code}", "title": code.replace("_", " "), "status": status}
    return web.json_response(body, status=status, content_type="application/problem+json")


def refusal(status: int, error: str) -> web.Response:
    """An OAuth error, as the token and revocation endpoints answer one."""
    return web.json_response(
        {"error": error, "error_description": "said by the cloud"}, status=status
    )


def now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeAppApi:
    """The app API of a cloud in development, for one account, which signs in with any
    email; ``development`` off makes it a cloud in production, without the development
    provider.

    - ``homes`` are the account's, in order, and ``devices`` each home's, by identifier;
    - ``server`` is the address it gives devices: ``cloud``'s, unless a test sets it;
    - ``answers``, by step (``nonces``, ``id_tokens``, ``token``, ``revoke``, ``homes``,
      ``create``, ``challenges``, ``devices``), make that step answer as a test says;
    - ``requests`` keeps each request's method, path, headers and body, ``issued`` every
      token it gave, and ``revoked`` the refresh tokens of the sessions that signed out.
    """

    def __init__(self, cloud: FakeCloud | None = None, *, development: bool = True) -> None:
        self.cloud = cloud
        self.development = development
        self.server: str | None = None
        self.homes: list[dict[str, Any]] = []
        self.devices: dict[str, dict[str, dict[str, Any]]] = {}
        self.keys: dict[str, Mapping[str, str]] = {}  # each device's key
        self.answers: dict[str, Callable[[], Any]] = {}  # a response, or one awaited
        self.requests: list[tuple[str, str, Mapping[str, str], Any]] = []
        self.problems: list[str] = []
        self.issued: list[str] = []
        self.revoked: list[str] = []
        self.sessions: dict[str, str] = {}  # access token -> refresh token
        self.emails: list[str] = []  # who signed in
        self.url = ""
        self._nonces: set[str] = set()
        self._id_tokens: dict[str, str] = {}  # ID token -> email
        self._challenges: dict[str, str] = {}  # challenge -> home
        self._runner: web.AppRunner | None = None
        root = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self._schemas = Schema.definitions("the app API's schema", root, REQUESTS)

    @property
    def address(self) -> str:
        """The address it gives devices."""
        if self.server is not None:
            return self.server
        return self.cloud.url if self.cloud is not None else self.url

    async def start(self) -> None:
        app = web.Application(middlewares=[self._keep])
        # Each route is named by its step, which ``answers`` takes.
        app.router.add_post("/app/v1/nonces", self._nonce, name="nonces")
        app.router.add_post("/app/v1/development/id-tokens", self._id_token, name="id_tokens")
        app.router.add_post("/app/token", self._token, name="token")
        app.router.add_post("/app/revoke", self._revoke, name="revoke")
        app.router.add_get("/app/v1/homes", self._list, name="homes")
        app.router.add_post("/app/v1/homes", self._create, name="create")
        app.router.add_post(
            "/app/v1/homes/{home}/device-challenges", self._challenge, name="challenges"
        )
        app.router.add_post("/app/v1/homes/{home}/devices", self._register, name="devices")
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}"

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def home(self, name: str, role: str = "owner") -> dict[str, Any]:
        """Add a home of ``name`` to the account, as if the app had created it."""
        home = {
            "id": str(uuid.uuid4()),
            "name": name,
            "time_zone": "Asia/Ho_Chi_Minh",
            "languages": ["vi"],
            "member_id": str(uuid.uuid4()),
            "role": role,
            "create_time": now(),
            "etag": 'W/"1"',
        }
        self.homes.append(home)
        self.devices[home["id"]] = {}
        return home

    @web.middleware
    async def _keep(
        self, request: web.Request, handler: Callable[[web.Request], Any]
    ) -> web.StreamResponse:
        body: Any = None
        if request.content_type == "application/json":
            body = read_json(await request.read())
        elif request.content_type == "application/x-www-form-urlencoded":
            body = dict(await request.post())
        self.requests.append((request.method, request.path, dict(request.headers), body))
        answer = self.answers.get(request.match_info.route.name or "")
        if answer is not None:
            given = answer()
            return await given if inspect.isawaitable(given) else given
        response: web.StreamResponse = await handler(request)
        return response

    def _check(self, kind: str, body: Any) -> bool:
        found = self._schemas[kind].problem(body)
        if found is not None:
            self.problems.append(f"{kind}: {found}")
        return found is None

    def _signed_in(self, request: web.Request) -> bool:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        return scheme == "Bearer" and token in self.sessions

    def _once(self, request: web.Request) -> bool:
        """Whether the request carries an Idempotency-Key, a quoted string (Requests)."""
        key = request.headers.get("Idempotency-Key", "")
        if not (len(key) > 2 and key.startswith('"') and key.endswith('"')):
            self.problems.append(f"{request.path}: no Idempotency-Key")
            return False
        return True

    async def _nonce(self, request: web.Request) -> web.Response:
        nonce = secrets.token_urlsafe(32)
        self._nonces.add(nonce)
        return web.json_response({"nonce": nonce, "expires_in": 300}, status=201)

    async def _id_token(self, request: web.Request) -> web.Response:
        if not self.development:
            return problem(404, "not_found")
        body = self.requests[-1][3]
        if not self._check("development_id_token_request", body):
            return problem(400, "invalid_request")
        if body["nonce"] not in self._nonces:
            return problem(400, "invalid_request")
        self._nonces.discard(body["nonce"])
        token = f"id.{secrets.token_urlsafe(16)}"
        self._id_tokens[token] = body.get("email", "")
        self.issued.append(token)
        return web.json_response({"id_token": token})

    async def _token(self, request: web.Request) -> web.Response:
        form = self.requests[-1][3]
        if not self._check("token_exchange_request", form):
            return refusal(400, "invalid_request")
        email = self._id_tokens.pop(form["subject_token"], None)
        if email is None:
            return refusal(400, "invalid_grant")
        access, refresh = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        self.sessions[access] = refresh
        self.issued += [access, refresh]
        self.emails.append(email)
        return web.json_response(
            {
                "access_token": access,
                "issued_token_type": ACCESS_TYPE,
                "token_type": "Bearer",
                "expires_in": 900,
                "refresh_token": refresh,
            }
        )

    async def _revoke(self, request: web.Request) -> web.Response:
        form = self.requests[-1][3]
        if not self._check("revoke_request", form):
            return refusal(400, "invalid_request")
        self.revoked.append(form["token"])
        self.sessions = {a: r for a, r in self.sessions.items() if r != form["token"]}
        return web.Response(status=200)

    async def _list(self, request: web.Request) -> web.Response:
        if not self._signed_in(request):
            return problem(401, "unauthenticated")
        size = int(request.query.get("page_size", "20"))
        start = int(request.query.get("page_token") or 0)
        page = self.homes[start : start + size]
        following = str(start + size) if start + size < len(self.homes) else ""
        return web.json_response({"homes": page, "next_page_token": following})

    async def _create(self, request: web.Request) -> web.Response:
        if not self._signed_in(request):
            return problem(401, "unauthenticated")
        body = self.requests[-1][3]
        if not (self._once(request) and self._check("home_create", body)):
            return problem(400, "invalid_request")
        if body["time_zone"] not in zoneinfo.available_timezones():
            # As ai-cloud answers one it does not know (Homes): no code of its own.
            return web.json_response(
                {
                    "type": "about:blank",
                    "title": "Bad Request",
                    "status": 400,
                    "detail": "not a time zone of the IANA database",
                },
                status=400,
                content_type="application/problem+json",
            )
        home = self.home(body["name"])
        home.update(time_zone=body["time_zone"], languages=body["languages"])
        return web.json_response(home, status=201)

    async def _challenge(self, request: web.Request) -> web.Response:
        if not self._signed_in(request):
            return problem(401, "unauthenticated")
        home = request.match_info["home"]
        if home not in self.devices:
            return problem(404, "not_found")
        challenge = secrets.token_urlsafe(32)
        self._challenges[challenge] = home
        answer = {"challenge": challenge, "server": self.address, "expires_in": 300}
        return web.json_response(answer, status=201)

    async def _register(self, request: web.Request) -> web.Response:
        if not self._signed_in(request):
            return problem(401, "unauthenticated")
        home = request.match_info["home"]
        body = self.requests[-1][3]
        if not (self._once(request) and self._check("device_registration", body)):
            return problem(400, "invalid_request")
        signed = body["registration"]
        try:
            header = jwt.get_unverified_header(signed)
            if header.get("typ") != REGISTRATION_TYPE or header.get("alg") != "ES256":
                raise jwt.InvalidTokenError("not a registration")
            key = dict(header["jwk"])
            claims = jwt.decode(
                signed,
                jwt.PyJWK(key).key,
                algorithms=["ES256"],
                audience=self.address,
                options={"require": ["iss", "sub", "aud", "nonce", "jti"]},
            )
        except (jwt.PyJWTError, KeyError, TypeError) as error:
            self.problems.append(f"registration: {error}")
            return problem(400, "registration_invalid")
        if self._challenges.pop(claims["nonce"], None) != home or claims["iss"] != claims["sub"]:
            return problem(400, "registration_invalid")
        robot = claims["iss"]
        held = self.devices[home].get(robot)
        if held is not None and self.keys[robot] == key:
            return web.json_response(held, status=200)
        if robot in self.keys:
            return problem(409, "device_taken")
        device = {"id": robot, "name": body["name"], "connected": False, "create_time": now()}
        self.devices[home][robot] = device
        self.keys[robot] = key
        if self.cloud is not None:
            self.cloud.robots[robot] = key
        return web.json_response(device, status=201)
