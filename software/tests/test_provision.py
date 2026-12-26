# SPDX-License-Identifier: MIT
"""``ai-robot provision`` (docs/decisions/0024-provisioning-for-development.md), against
the fake app API and the fake cloud of the cloud link."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import jwt
import pytest
from aiohttp import web
from fake_app_api import FakeAppApi, problem, refusal
from fake_cloud import FakeCloud
from waiting import until

from ai_robot.__main__ import main
from ai_robot.adapters.files.binding import FileBindingStore
from ai_robot.adapters.keys.identity import FileIdentity
from ai_robot.adapters.websocket.tokens import MAX_ANSWER
from ai_robot.app import App
from ai_robot.core.config import ConfigError, load_config
from ai_robot.provision import (
    HINTS,
    NO_DEVELOPMENT,
    UNKNOWN_ZONE,
    Outcome,
    Refused,
    Request,
    provision,
)

EMAIL = "dev@example.com"


def configure(
    config_dir: Path,
    state: Path,
    more: str = "",
    *,
    cloud: str = "websocket",
    identity: str = "file",
    binding: str = "file",
) -> dict[str, Any]:
    """The desktop profile, with the cloud, identity and binding that a robot set up on
    a developer's own cloud runs with (local.example.toml), and ``more``."""
    local = f"""
[ports.screen.web]
port = 0
[ports.cloud]
adapter = "{cloud}"
[ports.cloud.websocket]
server = "https://cloud.example"
[ports.identity]
adapter = "{identity}"
[ports.identity.file]
path = '{state / "identity.json"}'
[ports.binding]
adapter = "{binding}"
[ports.binding.file]
path = '{state / "binding.json"}'
{more}
"""
    (config_dir / "local.toml").write_text(local, encoding="utf-8")
    return load_config("desktop", config_dir)


def binding(state: Path) -> Any:
    path = state / "binding.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def request(api: FakeAppApi, home: str = "Home", **more: Any) -> Request:
    return Request(cloud=api.url, email=EMAIL, name="Dev", home=home, **more)


NEW_HOME: dict[str, Any] = {"time_zone": "Asia/Ho_Chi_Minh", "languages": ("vi", "en")}


@contextlib.asynccontextmanager
async def clouds(development: bool = True) -> AsyncIterator[tuple[FakeAppApi, FakeCloud]]:
    """The app API and the cloud link of one cloud, running."""
    cloud = FakeCloud({})
    api = FakeAppApi(cloud, development=development)
    await cloud.start()
    await api.start()
    try:
        yield api, cloud
    finally:
        await api.stop()
        await cloud.stop()


def signed_out(api: FakeAppApi) -> bool:
    """Whether every session that signed in has signed out."""
    return not api.sessions and len(api.revoked) == len(api.emails)


def test_sets_the_robot_up_in_a_new_home(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, cloud):
            done = await provision(config, request(api, **NEW_HOME))
            assert done == Outcome(
                robot=done.robot,
                home="Home",
                home_created=True,
                device=done.robot,
                registered=True,
                server=cloud.url,
            )
            assert api.problems == []
            assert api.emails == [EMAIL]
            [home] = api.homes
            assert (home["name"], home["time_zone"], home["languages"]) == (
                "Home",
                "Asia/Ho_Chi_Minh",
                ["vi", "en"],
            )
            assert api.devices[home["id"]][done.robot]["name"] == config["robot"]["display_name"]
            assert done.robot in cloud.robots  # the cloud link knows its key now
            kept = binding(tmp_path)  # as set-up keeps it, with the registration it signed
            assert kept == {
                "server": cloud.url,
                "bound": False,
                "registration": kept["registration"],
            }
            assert signed_out(api)
            sent = {path: body for _, path, _, body in api.requests}
            signed = sent[f"/app/v1/homes/{home['id']}/devices"]["registration"]
            assert (
                jwt.decode(signed, options={"verify_signature": False})["jti"]
                == kept["registration"]
            )
            assert sent["/app/v1/development/id-tokens"]["display_name"] == "Dev"
            exchange = sent["/app/token"]
            assert (exchange["client_id"], exchange["session_label"]) == (
                "ai-app",
                "ai-robot provision",
            )
            keys = [headers.get("Idempotency-Key") for method, _, headers, _ in api.requests]
            once = [key for key in keys if key is not None]
            assert len(once) == 2 and len(set(once)) == 2  # the home, the device

    asyncio.run(run())


def test_the_robot_then_links_to_its_cloud_and_is_bound(
    shipped_config: Path, tmp_path: Path
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, cloud):
            done = await provision(config, request(api, **NEW_HOME))
            app = App(load_config("desktop", shipped_config))
            app.build()
            stop = asyncio.Event()
            robot = asyncio.create_task(app.run(stop))
            try:
                side = await cloud.connection(timeout=10)
                await side.next("hello")
                assert [each["iss"] for each in cloud.assertions] == [done.robot]
                registration = binding(tmp_path)["registration"]
                assert cloud.assertions[0]["registration"] == registration  # 3.17
                await until(lambda: binding(tmp_path)["bound"], timeout=10)
            finally:
                stop.set()
                await robot
            assert binding(tmp_path) == {
                "server": cloud.url,
                "bound": True,
                "registration": registration,
            }

    asyncio.run(run())


def test_adds_the_robot_to_a_home_of_the_account_across_pages(
    shipped_config: Path, tmp_path: Path
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            for number in range(60):
                api.home(f"Home {number}")
            home = api.home("Home")
            done = await provision(config, request(api))  # no time zone needed
            assert (done.home, done.home_created, done.registered) == ("Home", False, True)
            assert list(api.devices[home["id"]]) == [done.robot]
            assert len(api.homes) == 61
            pages = [path for method, path, _, _ in api.requests if method == "GET"]
            assert len(pages) == 2
            assert api.problems == []

    asyncio.run(run())


def test_a_robot_set_up_again_is_one_the_home_holds(shipped_config: Path, tmp_path: Path) -> None:
    """Until it first reaches its cloud, it is not bound, and may be set up again: the
    home that holds it says so (200), as for a robot that lost its state."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            first = await provision(config, request(api, **NEW_HOME))
            again = await provision(config, request(api))
            assert (again.robot, again.home_created, again.registered) == (
                first.robot,
                False,
                False,
            )
            assert len(api.homes) == 1
            assert signed_out(api) and len(api.emails) == 2

    asyncio.run(run())


def test_a_robot_its_home_held_stays_held_until_its_server_answers(
    shipped_config: Path, tmp_path: Path
) -> None:
    """As set-up keeps it: a new registration keeps the hold (docs/decisions/0038)."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        (tmp_path / "binding.json").write_text(
            '{"server": "https://cloud.example", "bound": false, "held": true}', encoding="utf-8"
        )
        async with clouds() as (api, cloud):
            await provision(config, request(api, **NEW_HOME))
            kept = binding(tmp_path)
            assert kept == {
                "server": cloud.url,
                "bound": False,
                "registration": kept["registration"],
                "held": True,
            }

    asyncio.run(run())


@pytest.mark.parametrize(("time_zone", "languages"), [(None, ("vi",)), ("UTC", ()), (None, ())])
def test_a_home_to_create_needs_its_time_zone_and_languages(
    shipped_config: Path, tmp_path: Path, time_zone: str | None, languages: tuple[str, ...]
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.home("Office")
            asked = request(api, time_zone=time_zone, languages=languages)
            with pytest.raises(Refused, match=r"no home of that name.*--time-zone, --language"):
                await provision(config, asked)
            assert [home["name"] for home in api.homes] == ["Office"]
            assert binding(tmp_path) is None
            assert signed_out(api)

    asyncio.run(run())


def test_homes_of_the_same_name_are_refused(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.home("Home")
            api.home("Home")
            with pytest.raises(Refused, match="2 homes of that name"):
                await provision(config, request(api, **NEW_HOME))
            assert all(not devices for devices in api.devices.values())
            assert signed_out(api)

    asyncio.run(run())


def test_a_home_is_found_by_its_exact_name(shipped_config: Path, tmp_path: Path) -> None:
    """The cloud keeps a home's name as given: "home" is not "Home"."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.home("Home")
            outcome = await provision(config, request(api, home="home", **NEW_HOME))
            assert outcome.home_created
            assert [home["name"] for home in api.homes] == ["Home", "home"]

    asyncio.run(run())


def test_a_time_zone_the_cloud_does_not_know_is_named(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            asked = request(api, time_zone="Mars/Olympus_Mons", languages=("vi",))
            with pytest.raises(Refused) as refused:
                await provision(config, asked)
            assert (
                str(refused.value) == f"the cloud refused to create the home (400): {UNKNOWN_ZONE}"
            )
            assert api.homes == []
            assert signed_out(api)

    asyncio.run(run())


def test_it_reads_as_many_pages_of_homes_as_configured(
    shipped_config: Path, tmp_path: Path
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path, "[provision]\nhome_pages = 2")
        async with clouds() as (api, _):
            for number in range(101):
                api.home(f"Home {number}")
            with pytest.raises(Refused, match=r"more homes than 2 pages hold \(\[provision\]"):
                await provision(config, request(api, **NEW_HOME))
            pages = [path for method, path, _, _ in api.requests if method == "GET"]
            assert len(pages) == 2
            api.homes.pop()  # two pages hold them now
            done = await provision(config, request(api, **NEW_HOME))
            assert done.home_created

    asyncio.run(run())


@pytest.mark.parametrize(
    ("chosen", "refusal_text"),
    [
        ({"identity": "sim"}, r"identity is made afresh.*\[ports\.identity\] adapter"),
        ({"binding": "sim"}, r"in memory only.*\[ports\.binding\] adapter"),
        ({"cloud": "sim"}, r"cloud is simulated.*\[ports\.cloud\] adapter"),
        ({"more": '[modules]\ndisabled = ["cloud", "reset"]'}, r"runs no cloud module"),
    ],
)
def test_a_robot_that_could_never_link_is_refused(
    shipped_config: Path, tmp_path: Path, chosen: dict[str, str], refusal_text: str
) -> None:
    """Before anything reaches the cloud: a registration of it would never be used."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path, **chosen)
        async with clouds() as (api, _):
            with pytest.raises(Refused, match=refusal_text):
                await provision(config, request(api, **NEW_HOME))
            assert api.requests == []

    asyncio.run(run())


def test_a_bound_robot_is_refused(shipped_config: Path, tmp_path: Path) -> None:
    """As set-up keeps itself closed to a bound robot: it changes hands by a reset."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        (tmp_path / "binding.json").write_text(
            '{"server": "https://cloud.example", "bound": true}', encoding="utf-8"
        )
        async with clouds() as (api, _):
            with pytest.raises(Refused, match=r"bound to its cloud, .*reset.*start the robot once"):
                await provision(config, request(api, **NEW_HOME))
            assert api.requests == []
        assert binding(tmp_path) == {"server": "https://cloud.example", "bound": True}

    asyncio.run(run())


def test_the_identity_and_the_binding_are_closed_set_up_or_refused(
    shipped_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The TPM identity holds the TPM until it is closed."""
    closed: list[str] = []

    async def close(port: Any) -> None:
        closed.append(type(port).__name__)

    monkeypatch.setattr(FileIdentity, "close", close)
    monkeypatch.setattr(FileBindingStore, "close", close)

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            await provision(config, request(api, **NEW_HOME))
            assert sorted(closed) == ["FileBindingStore", "FileIdentity"]
            closed.clear()
            (tmp_path / "binding.json").write_text(
                '{"server": "https://cloud.example", "bound": true}', encoding="utf-8"
            )
            with pytest.raises(Refused, match="bound to its cloud"):
                await provision(config, request(api, **NEW_HOME))
            assert sorted(closed) == ["FileBindingStore", "FileIdentity"]

    asyncio.run(run())


def test_an_identity_that_cannot_open_is_refused(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        (tmp_path / "identity.json").write_text("{", encoding="utf-8")
        async with clouds() as (api, _):
            with pytest.raises(Refused, match="cannot open the robot's identity: "):
                await provision(config, request(api, **NEW_HOME))
            assert api.requests == []

    asyncio.run(run())


def test_a_robot_name_that_the_cloud_refuses_stops_it_before_any_request(
    shipped_config: Path, tmp_path: Path
) -> None:
    """Set-up's info gives the cloud the robot's name: 1 to 100 characters (Homes)."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path, f'[robot]\ndisplay_name = "{"R" * 101}"\n')
        async with clouds() as (api, _):
            with pytest.raises(Refused, match=r"display_name\) is not one the cloud takes: .*100"):
                await provision(config, request(api, **NEW_HOME))
            assert api.requests == []
        assert binding(tmp_path) is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("method", "error", "said"),
    [
        (
            "open",
            RuntimeError("cannot reach the TPM"),
            "cannot open the robot's identity: RuntimeError: cannot reach the TPM",
        ),
        ("sign", RuntimeError(), "the robot's identity cannot sign: RuntimeError"),
    ],
)
def test_an_identity_that_fails_is_refused(
    shipped_config: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    error: Exception,
    said: str,
) -> None:
    """A TPM fails in ways of its own (adapters/tpm/), which set-up catches too."""

    async def fail(identity: Any, *args: Any) -> Any:
        raise error

    monkeypatch.setattr(FileIdentity, method, fail)

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            with pytest.raises(Refused) as refused:
                await provision(config, request(api, **NEW_HOME))
            assert str(refused.value) == said
            assert all(not devices for devices in api.devices.values())
            assert signed_out(api)
        assert binding(tmp_path) is None

    asyncio.run(run())


def test_a_binding_that_cannot_be_kept_stops_it_before_the_relay(
    shipped_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(store: Any, kept: Any) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(FileBindingStore, "save", fail)

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            with pytest.raises(Refused, match="cannot keep the robot's binding: denied"):
                await provision(config, request(api, **NEW_HOME))
            assert all(not devices for devices in api.devices.values())
            assert signed_out(api)
        assert binding(tmp_path) is None

    asyncio.run(run())


def test_a_cloud_without_the_development_sign_in_is_refused(
    shipped_config: Path, tmp_path: Path
) -> None:
    """A cloud in production: the command takes no token, so it cannot sign in there."""

    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds(development=False) as (api, _):
            with pytest.raises(Refused) as refused:
                await provision(config, request(api, **NEW_HOME))
            assert str(refused.value) == (
                "the cloud refused to sign in with the development provider (404, "
                f"not_found): {NO_DEVELOPMENT}"
            )
            assert api.homes == [] and api.sessions == {}
            assert binding(tmp_path) is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "address", ["http://cloud.example", "ftp://127.0.0.1", "127.0.0.1:8000", "https://"]
)
def test_the_clouds_address_is_checked(shipped_config: Path, tmp_path: Path, address: str) -> None:
    """https://, or http:// to this computer only (SEC-1)."""
    config = configure(shipped_config, tmp_path)
    asked = Request(cloud=address, email=EMAIL, name="Dev", home="Home", **NEW_HOME)
    with pytest.raises(Refused, match="--cloud"):
        asyncio.run(provision(config, asked))


def test_a_server_that_devices_cannot_use_is_refused(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.server = "http://cloud.example"
            with pytest.raises(Refused, match="gives devices an address they cannot use"):
                await provision(config, request(api, **NEW_HOME))
            assert binding(tmp_path) is None
            assert all(not devices for devices in api.devices.values())
            assert signed_out(api)

    asyncio.run(run())


def test_an_address_ending_in_a_slash_is_one(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            asked = Request(cloud=api.url + "/", email=EMAIL, name="Dev", home="Home", **NEW_HOME)
            await provision(config, asked)
            assert all(path.startswith("/app/") for _, path, _, _ in api.requests)

    asyncio.run(run())


def respond(status: int, body: Any = None, **headers: str) -> Any:
    """An answer of the fake, as ``answers`` takes it: ``body`` as JSON, or the bytes."""
    if isinstance(body, bytes):
        return lambda: web.Response(status=status, body=body, headers=headers)
    return lambda: web.json_response(body, status=status, headers=headers)


NO_HOMES = b'{"homes": [], "next_page_token": ""}'  # JSON, which may end with white space


@pytest.mark.parametrize(
    ("step", "answer", "said"),
    [
        ("homes", respond(307, Location="/elsewhere"), "homes: the cloud redirects (307)"),
        ("nonces", respond(201, {"nonce": "short"}), "nonce: the cloud's answer is not one"),
        ("challenges", respond(201, b"not JSON"), "robot: the cloud's answer is not one"),
        ("homes", respond(200, NO_HOMES.ljust(MAX_ANSWER + 1)), "homes: the cloud's answer is not"),
        ("devices", lambda: problem(409, "device_taken"), HINTS["device_taken"]),
        ("challenges", lambda: problem(403, "role_required"), "(403, role_required): only"),
        ("create", lambda: problem(409, "home_limit_reached"), HINTS["home_limit_reached"]),
        ("devices", lambda: problem(409, "device_limit_reached"), "(409, device_limit_re"),
        ("token", lambda: refusal(400, "invalid_grant"), "refused to sign in (400, invalid_g"),
        ("create", respond(500, {"type": "about:blank", "title": "Oops", "status": 500}), "(500)"),
        ("create", respond(502, b"<html>bad gateway</html>"), "to create the home (502)"),
    ],
)
def test_what_the_cloud_answers_is_checked(
    shipped_config: Path, tmp_path: Path, step: str, answer: Any, said: str
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.answers[step] = answer
            with pytest.raises(Refused) as refused:
                await provision(config, request(api, **NEW_HOME))
            assert said in str(refused.value)
            assert "said by the cloud" not in str(refused.value)  # its own text stays out
            assert "Oops" not in str(refused.value) and "<html>" not in str(refused.value)
            assert signed_out(api)

    asyncio.run(run())


def test_a_refusal_without_a_hint_says_its_status_and_code(
    shipped_config: Path, tmp_path: Path
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.answers["devices"] = lambda: problem(400, "registration_invalid")
            with pytest.raises(Refused) as refused:
                await provision(config, request(api, **NEW_HOME))
            assert str(refused.value) == (
                "the cloud refused to register the robot (400, registration_invalid)"
            )

    asyncio.run(run())


def test_what_it_sends_is_checked_first(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            asked = request(api, time_zone="Asia/Ho_Chi_Minh", languages=("vi", "vi"))
            with pytest.raises(Refused, match="cannot create the home: languages"):
                await provision(config, asked)
            assert all(
                method == "GET" or "/homes" not in path for method, path, _, _ in api.requests
            )
            assert api.problems == []
            assert signed_out(api)

    asyncio.run(run())


def test_a_cloud_too_slow_to_answer(shipped_config: Path, tmp_path: Path) -> None:
    async def slow() -> web.Response:
        await asyncio.sleep(1)
        return web.json_response({})

    async def run() -> None:
        config = configure(shipped_config, tmp_path, "[provision]\ntimeout = 0.1")
        async with clouds() as (api, _):
            api.answers["challenges"] = slow
            with pytest.raises(Refused, match=r"did not answer within 0\.1 s"):
                await provision(config, request(api, **NEW_HOME))
            assert signed_out(api)

    asyncio.run(run())


def test_a_cloud_it_cannot_reach(shipped_config: Path, tmp_path: Path) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            address = api.url
        asked = Request(cloud=address, email=EMAIL, name="Dev", home="Home", **NEW_HOME)
        with pytest.raises(Refused, match="cannot get a nonce: ClientConnectorError"):
            await provision(config, asked)

    asyncio.run(run())


def test_signing_out_is_tried_and_its_failure_only_logged(
    shipped_config: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        config = configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            api.answers["revoke"] = lambda: refusal(503, "temporarily_unavailable")
            done = await provision(config, request(api, **NEW_HOME))
            assert done.registered
            assert any(path == "/app/revoke" for _, path, _, _ in api.requests)

    asyncio.run(run())
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.getMessage() == (
        "the cloud refused to sign out (503, temporarily_unavailable); the session ends "
        "by itself once unused"
    )


@pytest.mark.parametrize(
    "more",
    [
        '[provision]\nclient_id = ""',
        "[provision]\ntimeout = 0",
        "[provision]\nhome_pages = 0",
        "[provision]\nhome_pages = 1.5",
        '[provision]\nsurprise = "x"',
    ],
)
def test_its_settings_are_checked(shipped_config: Path, tmp_path: Path, more: str) -> None:
    config = configure(shipped_config, tmp_path, more)
    asked = Request(cloud="http://127.0.0.1:9", email=EMAIL, name="Dev", home="Home")
    with pytest.raises(ConfigError, match="provision"):
        asyncio.run(provision(config, asked))


def test_the_command_says_what_it_did_and_never_a_token(
    shipped_config: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def run() -> FakeAppApi:
        configure(shipped_config, tmp_path)
        async with clouds() as (api, _):
            args = ["--config-dir", str(shipped_config), "--log-level", "debug", "provision"]
            args += ["--cloud", api.url, "--email", EMAIL, "--home", "Home"]
            args += ["--time-zone", "UTC", "--language", "vi", "--language", "en"]
            assert await asyncio.to_thread(main, args) == 0
            return api

    api = asyncio.run(run())
    out, err = capsys.readouterr()
    [home] = api.homes
    [robot] = api.devices[home["id"]]
    assert f"robot:  {robot}" in out and "home:   Home (created)" in out
    assert "registered in the home" in out
    assert home["languages"] == ["vi", "en"]
    sent = {path: body for _, path, _, body in api.requests}
    assert sent["/app/v1/development/id-tokens"]["display_name"] == "dev"  # before the @
    told = out + err + caplog.text
    assert api.issued and not any(token in told for token in api.issued)


def test_the_command_exits_as_documented(shipped_config: Path, tmp_path: Path) -> None:
    base = ["--config-dir", str(shipped_config), "provision", "--email", EMAIL]
    base += ["--home", "Home", "--cloud"]
    configure(shipped_config, tmp_path)
    assert main([*base, "http://cloud.example"]) == 1  # refused
    configure(shipped_config, tmp_path, "[provision]\ntimeout = 0")
    assert main([*base, "http://127.0.0.1:9"]) == 2  # bad configuration
    with pytest.raises(SystemExit) as stopped:
        main(["--duration", "1", *base, "http://127.0.0.1:9"])
    assert stopped.value.code == 2  # a command runs no robot for a while
