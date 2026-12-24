# SPDX-License-Identifier: MIT
"""What the robot keeps of set-up: the file, and the simulated network it watches."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from waiting import within

from ai_robot.adapters.files.setup_record import FileSetupRecord
from ai_robot.adapters.sim.network import SimNetwork
from ai_robot.ports import NetworkState, SetupKept

NETWORKS = [
    {"ssid": "Home", "security": "wpa2", "signal": 80, "password": "secret-home"},
    {"ssid": "Cafe", "security": "open", "signal": 40},
]


def test_no_file_is_nothing_kept(tmp_path: Path) -> None:
    record = FileSetupRecord(path=str(tmp_path / "setup.json"))
    assert asyncio.run(record.load()) == SetupKept()


def test_the_failures_kept_are_found_again(tmp_path: Path) -> None:
    path = tmp_path / "state" / "ai-robot" / "setup.json"  # folders made as needed
    asyncio.run(FileSetupRecord(path=str(path)).save(SetupKept(3)))
    assert asyncio.run(FileSetupRecord(path=str(path)).load()) == SetupKept(3)
    assert json.loads(path.read_bytes()) == {"failures": 3}
    asyncio.run(FileSetupRecord(path=str(path)).save(SetupKept(0)))
    assert asyncio.run(FileSetupRecord(path=str(path)).load()) == SetupKept(0)
    assert [p.name for p in path.parent.iterdir()] == ["setup.json"]  # nothing left over


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"\xff",
        b"[]",
        b"{}",
        b'{"failures": "2"}',
        b'{"failures": true}',
        b'{"failures": -1}',
        b'{"failures": 1.5}',
        b"[" * 100_000 + b"]" * 100_000,  # nesting no parser should follow
    ],
    ids=["text", "bytes", "list", "empty", "text count", "bool", "negative", "fraction", "deep"],
)
def test_a_file_that_is_not_a_record_counts_as_nothing_kept(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "setup.json"
    path.write_bytes(content)
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileSetupRecord(path=str(path)).load()) == SetupKept()
    assert "set-up" in caplog.text


def test_a_file_that_cannot_be_read_counts_as_nothing_kept(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "setup.json"
    path.mkdir()  # a folder in its place: reading it is an OSError
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(FileSetupRecord(path=str(path)).load()) == SetupKept()
    assert "cannot read" in caplog.text


def test_the_path_is_needed() -> None:
    with pytest.raises(ValueError, match="path"):
        FileSetupRecord(path="")


def test_the_simulated_robot_starts_on_the_network_it_names() -> None:
    async def main() -> None:
        network = SimNetwork(networks=NETWORKS, connected="Cafe")
        status = await network.status()
        assert (status.state, status.ssid) == (NetworkState.CONNECTED, b"Cafe")
        saved = {seen.ssid: seen.saved for seen in await network.scan()}
        assert saved == {b"Home": False, b"Cafe": True}

    asyncio.run(main())


def test_the_simulated_robot_named_on_no_network_starts_on_none() -> None:
    async def main() -> None:
        network = SimNetwork(networks=NETWORKS, connected="")
        assert (await network.status()).state is NetworkState.DISCONNECTED
        assert not any(seen.saved for seen in await network.scan())

    asyncio.run(main())


def test_the_simulated_robot_cannot_start_on_a_network_it_does_not_have() -> None:
    with pytest.raises(ValueError, match="connected"):
        SimNetwork(networks=NETWORKS, connected="Elsewhere")


def test_the_simulated_network_says_when_it_changes() -> None:
    async def main() -> None:
        network = SimNetwork(networks=NETWORKS, connected="Home")
        waiting = asyncio.ensure_future(network.changed())
        await asyncio.sleep(0.05)
        assert not waiting.done()  # nothing changed yet
        network.lose()
        await within(waiting, 1.0)
        assert (await network.status()).state is NetworkState.DISCONNECTED
        network.lose()  # no change: nothing to say
        with pytest.raises(TimeoutError):
            await within(network.changed(), 0.1)
        await network.join(b"Home", None, hidden=False, security=None, timeout=1.0)
        await within(network.changed(), 1.0)
        assert (await network.status()).state is NetworkState.CONNECTED

    asyncio.run(main())
