# SPDX-License-Identifier: MIT
"""The servers that tests run on this computer stop with the tests that ran them."""

from __future__ import annotations

import signal
import sys
import time
from pathlib import Path

import pytest
from local_servers import free_port, running

# Signals, which only POSIX has: on Windows, terminate() is kill() (subprocess, Popen),
# and signal has no SIGKILL.
if sys.platform == "win32":
    pytest.skip("needs POSIX signals", allow_module_level=True)

STOP_SECONDS = 2.0  # time enough for Python to start and listen, short for a test
# After which the server ends by itself, with 0: a stop that lost its kill then fails the
# test, past its bound, rather than hang it.
LIFETIME = 4 * STOP_SECONDS
PRINTED = "a line that the server printed"

# A server that listens on the port it is given, and ignores SIGTERM if asked: as LiveKit's
# does while participants are still in its rooms. It ignores the signal before it listens,
# so the test sends it none before.
SERVER = """
import signal, socket, sys, time
if sys.argv[2] == "deaf":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
listening = socket.create_server(("127.0.0.1", int(sys.argv[1])))
print(sys.argv[4], flush=True)
time.sleep(float(sys.argv[3]))
"""


@pytest.mark.parametrize(
    ("hears", "ended_by"), [("hears", signal.SIGTERM), ("deaf", signal.SIGKILL)]
)
def test_a_server_ends_with_its_block(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, hears: str, ended_by: int
) -> None:
    """Asked to stop, then made to, if it does not within its time: never left running,
    for its ``Popen`` to warn of when it is collected (ResourceWarning). The kill is
    logged, with what the server printed."""
    port = free_port()
    command = [sys.executable, "-c", SERVER, str(port), hears, str(LIFETIME), PRINTED]
    with running(command, port, tmp_path / "server.log", STOP_SECONDS) as process:
        stopping = time.monotonic()
    took = time.monotonic() - stopping
    assert process.returncode == -ended_by
    assert took < 2 * STOP_SECONDS  # well before the server would end by itself
    kills = [record.getMessage() for record in caplog.records if "killed" in record.getMessage()]
    if ended_by == signal.SIGKILL:
        assert took >= STOP_SECONDS / 2  # asked first, and given its time
        assert len(kills) == 1 and PRINTED in kills[0]
    else:
        assert kills == []
