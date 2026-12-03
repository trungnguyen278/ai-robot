# SPDX-License-Identifier: MIT
"""Command line: ``ai-robot`` or ``python -m ai_robot``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import math
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ai_robot import provision, software_version
from ai_robot.app import App
from ai_robot.core.config import CONFIG_DIR_ENV, ConfigError, get_table, load_config

PROFILE_ENV = "AI_ROBOT_PROFILE"
EXIT_INTERRUPTED = 130  # 128 + SIGINT: how shells report a command stopped by Ctrl+C
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

log = logging.getLogger("ai_robot")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the robot, or the command named; return the exit status (0: stopped normally,
    1: error, 2: bad configuration, 130: interrupted)."""
    args = _parse_args(argv)
    if args.command == "provision":
        return _provision(args)

    def build(config: Mapping[str, Any]) -> App:
        app = App(config)
        app.build()
        return app

    try:
        config = load_config(args.profile, args.config_dir)
        level = _log_level(args.log_level or get_table(config, "log").get("level", "INFO"))
        app = build(config)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    logging.basicConfig(level=level, format=LOG_FORMAT)
    log.info("starting %r with profile %r", app.robot.display_name, args.profile)
    try:
        asyncio.run(
            _run(app, args.duration, lambda: build(load_config(args.profile, args.config_dir)))
        )
    except KeyboardInterrupt:
        # A second Ctrl+C, or the first one where signal handlers are unavailable
        # (Windows; the robot has then already been stopped).
        return EXIT_INTERRUPTED
    except Exception:
        log.exception("stopped by an error")
        return 1
    return 0


async def _run(app: App, duration: float | None, rebuild: Callable[[], App]) -> None:
    """Run ``app`` until stopped. When it stops to restart, as after a factory reset,
    run a new one, built from the configuration and files as they are now."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def on_signal(sig: signal.Signals) -> None:
        log.info("%s received: stopping (send it again to force quit)", sig.name)
        stop.set()
        loop.remove_signal_handler(sig)  # the next one gets the default behavior

    for sig in (signal.SIGINT, signal.SIGTERM):
        # Unavailable on Windows and outside the main thread.
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, on_signal, sig)
    if duration is not None:
        loop.call_later(duration, stop.set)
    await app.run(stop)
    while app.restart and not stop.is_set():
        log.info("starting again")
        app = rebuild()
        await app.run(stop)


def _provision(args: argparse.Namespace) -> int:
    """``ai-robot provision``: set the robot up on a developer's own cloud, and say how."""
    request = provision.Request(
        cloud=args.cloud,
        email=args.email,
        name=args.name or args.email.partition("@")[0],
        home=args.home,
        time_zone=args.time_zone,
        languages=tuple(args.language or ()),
    )
    try:
        config = load_config(args.profile, args.config_dir)
        level = _log_level(args.log_level or get_table(config, "log").get("level", "INFO"))
        logging.basicConfig(level=level, format=LOG_FORMAT)
        done = asyncio.run(provision.provision(config, request))
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except provision.Refused as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except Exception:
        log.exception("stopped by an error")
        return 1
    home = f"{done.home} (created)" if done.home_created else done.home
    print(f"robot:  {done.robot}")
    print(f"home:   {home}")
    print(f"cloud:  {done.server}")
    print(
        "The robot is registered in the home."
        if done.registered
        else "The home held the robot already."
    )
    print(f"Start it with the same profile ({args.profile}): it links to this cloud.")
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-robot",
        description="Run the robot, or, with a command, do that instead.",
    )
    parser.add_argument(
        "--profile",
        default=os.environ.get(PROFILE_ENV, "desktop"),
        help=f"configuration profile (default: ${PROFILE_ENV}, or desktop)",
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        help=f"configuration directory (default: ${CONFIG_DIR_ENV}, or software/config)",
    )
    parser.add_argument(
        "--duration", type=_seconds, metavar="SECONDS", help="stop after this many seconds"
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="override the level set in the configuration",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {software_version()}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    setup = commands.add_parser(
        "provision",
        help="set the robot up on a developer's own ai-cloud, without Bluetooth",
        description=(
            "Set the robot up on a developer's own ai-cloud, without Bluetooth: sign a test "
            "person in with the cloud's development sign-in, find or create their home, and "
            "register the robot there, as the app does at set-up. A cloud in production "
            "has no development sign-in, and is refused (docs/decisions/0024)."
        ),
    )
    setup.add_argument("--cloud", required=True, metavar="URL", help="the cloud's address for apps")
    setup.add_argument(
        "--email",
        required=True,
        help="the test person's email, which names their account on the cloud",
    )
    setup.add_argument(
        "--name", help="the test person's display name (default: the email, before its @)"
    )
    setup.add_argument("--home", required=True, metavar="NAME", help="the home to add the robot to")
    setup.add_argument(
        "--time-zone",
        metavar="ZONE",
        help="the home's IANA time zone, to create it if the account has no home so named",
    )
    setup.add_argument(
        "--language",
        action="append",
        metavar="TAG",
        help="a language of the home to create, as a BCP 47 tag; repeat for each, most "
        "preferred first",
    )
    args = parser.parse_args(argv)
    if args.command is not None and args.duration is not None:
        parser.error(f"--duration: {args.command} runs no robot")
    return args


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value >= 0):
        raise argparse.ArgumentTypeError(f"expected a number of seconds, got {text!r}")
    return value


def _log_level(name: object) -> int:
    level = logging.getLevelNamesMapping().get(str(name).upper())
    if level is None:
        raise ConfigError(f"log.level: unknown level {name!r}")
    return level


if __name__ == "__main__":
    sys.exit(main())
