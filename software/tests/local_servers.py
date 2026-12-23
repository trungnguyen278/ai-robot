# SPDX-License-Identifier: MIT
"""Servers that tests run on this computer: a software TPM, a LiveKit server."""

from __future__ import annotations

import contextlib
import logging
import shlex
import socket
import subprocess
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SAID = 2000  # characters of what a server printed, at its end, that a message quotes


def free_port() -> int:
    """A TCP port that nothing listens on, on this computer."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def free_udp_port() -> int:
    """A UDP port that nothing uses, on this computer. Asked of the system for UDP: a
    TCP port may fall in a range that Windows keeps for UDP (``netsh int ipv4 show
    excludedportrange protocol=udp``)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def free_ports(count: int) -> int:
    """The first of ``count`` free TCP ports in a row, for servers that take more than one
    (a software TPM listens on its port and the next)."""
    for _ in range(100):
        first = free_port()
        try:
            with contextlib.ExitStack() as probes:
                for port in range(first + 1, first + count):
                    probe = probes.enter_context(socket.socket())
                    probe.bind(("127.0.0.1", port))
        except OSError:
            continue
        return first
    raise RuntimeError(f"found no {count} free ports in a row")


@contextlib.contextmanager
def running(
    command: Sequence[str], port: int, output: Path, timeout: float
) -> Iterator[subprocess.Popen[bytes]]:
    """Run ``command`` for the length of the block, once it listens on ``port``.

    What it prints goes to ``output``. If it stops, or does not listen within ``timeout``
    seconds, ``RuntimeError`` says what it printed.
    """
    with output.open("wb") as file:
        process = subprocess.Popen(command, stdout=file, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    message = f"{shlex.join(command)} did not start:\n{said(output)}"
                    raise RuntimeError(message) from None
                time.sleep(0.1)
        yield process
    finally:
        stop(process, timeout, output)


def said(output: Path) -> str:
    """The end of what a server printed to ``output``."""
    return output.read_text(encoding="utf-8", errors="replace")[-SAID:]


def stop(process: subprocess.Popen[Any], timeout: float, output: Path | None = None) -> None:
    """Stop ``process``: asked to, with SIGTERM, then made to, with SIGKILL, if it still runs
    after ``timeout`` seconds, and waited for, so that nothing outlives the tests. As
    ``subprocess.run`` does on its timeout: the child is not killed when ``wait`` times out
    (Python's subprocess documentation, Popen.communicate). LiveKit's server, asked to
    stop, waits for every participant to leave its rooms, with no limit (v1.13.10,
    pkg/service/server.go, Stop), and keeps one whose connection ended without a leave once
    its ICE connected (pkg/rtc/participant.go, HandleSignalSourceClose). The kill is
    logged, with the end of what the server printed to ``output``, which is otherwise
    lost: pytest shows the log with the report of a test that fails."""
    process.terminate()
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        printed = said(output) if output is not None else "(not kept)"
        program = Path(process.args[0]).name  # its arguments may hold the tests' secrets
        log.warning(
            "%s still ran %g s after SIGTERM, and was killed; it printed:\n%s",
            program,
            timeout,
            printed,
        )
