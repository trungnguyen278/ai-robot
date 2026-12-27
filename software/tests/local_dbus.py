# SPDX-License-Identifier: MIT
"""A private D-Bus, for the tests of the adapters that speak to the system's services, such
as BlueZ, NetworkManager and RAUC.

The tests need Linux, dbus-fast and the D-Bus daemon (``dbus-daemon``, from Debian's
package of that name). Without them they are skipped. The software workflow installs
them, so they always run in CI.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from local_servers import stop

START_SECONDS = 10.0  # how long the daemon may take to give its address

CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <servicedir>{services}</servicedir>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@contextmanager
def private_bus(folder: Path, starts: Mapping[str, Path] | None = None) -> Iterator[str]:
    """A D-Bus daemon of its own, with its socket in ``folder``; its address. ``starts``
    gives the Python program that it runs for a name once someone asks for that service."""
    program = shutil.which("dbus-daemon")
    if sys.platform != "linux" or program is None:
        pytest.skip("needs Linux and dbus-daemon")
    pytest.importorskip("dbus_fast")
    services = folder / "services"
    services.mkdir(exist_ok=True)
    for name, starting in (starts or {}).items():
        service = f"[D-BUS Service]\nName={name}\nExec={sys.executable} {starting}\n"
        (services / f"{name}.service").write_text(service, encoding="utf-8")
    config = folder / "bus.conf"
    config.write_text(CONFIG.format(socket=folder / "bus", services=services), encoding="utf-8")
    daemon = subprocess.Popen(
        [program, f"--config-file={config}", "--nofork", "--print-address"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert daemon.stdout is not None
        address = daemon.stdout.readline().strip()
        if not address:
            raise RuntimeError("dbus-daemon gave no address")
        yield address
    finally:
        stop(daemon, START_SECONDS)
        if daemon.stdout is not None:
            daemon.stdout.close()


async def impersonate(address: str, said: Any) -> None:
    """Send ``said``, a signal as a dbus-fast ``Message``, from a connection of no service:
    what any local program may do, on the system bus too, whose policy allows any signal
    (dbus 1.16, bus/system.conf.in). One sent to a single connection reaches it whatever its
    match rules (the D-Bus specification, Message Bus Specification). It returns once the
    recipient has taken it: the bus keeps the order of one connection's messages to another,
    and the recipient answers a ping after it."""
    from dbus_fast import Message
    from dbus_fast.aio import MessageBus

    stranger = await MessageBus(bus_address=address).connect()
    try:
        await stranger.send(said)
        await stranger.call(
            Message(
                destination=said.destination,
                path="/",
                interface="org.freedesktop.DBus.Peer",
                member="Ping",
            )
        )
    finally:
        stranger.disconnect()


async def lose(address: str) -> None:
    """End the daemon of the bus at ``address`` at once, with no word to its clients, as a
    crash would. It gives its own process's id for its own name (bus/driver.c, dbus 1.16.2)."""
    from dbus_fast import Message

    bus = "org.freedesktop.DBus"
    ask = Message(
        destination=bus,
        path="/org/freedesktop/DBus",
        interface=bus,
        member="GetConnectionUnixProcessID",
        signature="s",
        body=[bus],
    )
    reply = await call_as_stranger(address, ask)
    os.kill(reply.body[0], signal.SIGKILL)


async def call_as_stranger(address: str, call: Any) -> Any:
    """The reply to ``call``, a dbus-fast ``Message``, sent from a connection of no service:
    what a local program may send, as far as the bus's policy lets it."""
    from dbus_fast.aio import MessageBus

    stranger = await MessageBus(bus_address=address, negotiate_unix_fd=True).connect()
    try:
        return await stranger.call(call)
    finally:
        stranger.disconnect()
