# SPDX-License-Identifier: MIT
"""tools/pi/setup.sh, which prints and checks what a new card's Ubuntu needs, and what
tools/pi/kiosk.sh asks of the snaps first, run on trees and with commands of the test's own."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "pi"
SCRIPT = TOOLS / "setup.sh"
RULES = "etc/polkit-1/rules.d/50-ai-robot.rules"
RENDERER = "netplan/01-network-manager-all.yaml"
README_DIR = "/home/pi/ubuntu-setup"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() == 0, reason="Ubuntu's set-up, as an ordinary user"
)

# The lines of Ubuntu 26.04's /etc/apt/sources.list.d/ubuntu.sources, whose second stanza is
# the security updates', and of avahi 0.8's avahi-daemon.conf that the root commands change.
SOURCES = "".join(
    f"Types: deb\nURIs: http://ports.ubuntu.com/ubuntu-ports/\nSuites: {suites}\n\n"
    for suites in ("resolute resolute-updates", "resolute-security")
)
AVAHI = "[publish]\n#publish-hinfo=yes\n#publish-aaaa-on-ipv4=yes\n#publish-a-on-ipv6=no\n"

# Each command the script asks, answering from the state folder's files.
COMMANDS = {
    "cloud-init": 'exit "$(cat "$STATE/cloud-init")"',
    "dpkg-query": 'for last; do :; done; grep -qxF "$last" "$STATE/removed" || printf installed',
    "apt-get": '[ "$*" = "--simulate build-dep bluez" ] && cat "$STATE/build-dep"',
    # Of several snaps, it fails only when none is installed, as snapd's does.
    "snap": '[ "$1" = list ] && shift && printf "%s\\n" "$@" | grep -qvxFf "$STATE/no-snaps"',
    "systemctl": 'if grep -qxF "$1 $3" "$STATE/down"; then exit 3; fi',
    "pkcheck": 'if grep -qxF "$2" "$STATE/refused"; then exit 2; fi',
    "nmcli": 'cat "$STATE/devices"',
}


class Machine:
    """A machine as the root commands leave it."""

    def __init__(self, path: Path):
        self.root, self.state, self.bin = path / "root", path / "state", path / "bin"
        for folder in (self.root, self.state, self.bin):
            folder.mkdir()
        for name, body in COMMANDS.items():
            command = self.bin / name
            command.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            command.chmod(0o755)
        self.say("cloud-init", "0")
        self.say("devices", "wifi:connected\nethernet:unavailable\nloopback:unmanaged\n")
        self.say("build-dep", "NOTE: This is only a simulation!\n")
        for name in ("removed", "no-snaps", "down", "refused"):
            self.say(name, "")
        self.put("etc/cloud/cloud-init.disabled", "")
        self.put("etc/apt/sources.list.d/ubuntu.sources", SOURCES.replace("deb\n", "deb deb-src\n"))
        self.put(
            "etc/avahi/avahi-daemon.conf",
            "[publish]\npublish-aaaa-on-ipv4=no\npublish-a-on-ipv6=no\n",
        )
        self.put(f"etc/{RENDERER}", "")

    def say(self, name: str, text: str) -> None:
        (self.state / name).write_text(text, encoding="utf-8")

    def put(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def remove(self, name: str) -> None:
        (self.root / name).unlink()

    def run(self, *arguments: str, script: Path = SCRIPT) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(script), *arguments],
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "STATE": str(self.state),
                "AI_ROBOT_SETUP_ROOT": str(self.root),
            },
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def machine(tmp_path) -> Machine:
    return Machine(tmp_path)


def _commands(output: str) -> list[str]:
    """The commands in the text: its lines that begin with two spaces."""
    return [line.strip() for line in output.splitlines() if line.startswith("  ")]


def test_install_prints_the_root_commands_that_the_readme_lists(machine, tmp_path):
    result = machine.run("install", str(tmp_path / "out"))
    assert result.returncode == 0, result.stderr
    printed = [c.replace(str(tmp_path / "out"), README_DIR) for c in _commands(result.stdout)]
    readme = (TOOLS / "README.md").read_text(encoding="utf-8")
    listed = [
        line.strip()
        for block in re.findall(r"^ *```sh\n# as root\n(.*?)^ *```$", readme, re.S | re.M)
        for line in block.splitlines()
    ]
    assert len(printed) > 10
    assert printed == listed


def test_install_writes_the_files_for_this_user(machine, tmp_path):
    assert machine.run("install", str(tmp_path / "out")).returncode == 0
    user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    rule = (tmp_path / "out" / RULES).read_text(encoding="utf-8")
    assert f'subject.user == "{user}"' in rule and "@USER@" not in rule
    assert "renderer: NetworkManager" in (tmp_path / "out" / "etc" / RENDERER).read_text(
        encoding="utf-8"
    )


def test_the_commands_that_edit_files_leave_them_as_check_wants(machine, tmp_path):
    machine.put("etc/apt/sources.list.d/ubuntu.sources", SOURCES)
    machine.put("etc/avahi/avahi-daemon.conf", AVAHI)
    assert machine.run("check").returncode == 1
    edits = [
        c for c in _commands(machine.run("install", str(tmp_path / "out")).stdout) if "sed" in c
    ]
    assert len(edits) == 2
    for command in edits * 2:  # and twice changes nothing more
        subprocess.run(
            ["bash", "-c", command.replace(" /etc/", f" {machine.root}/etc/")], check=True
        )
    assert machine.run("check").returncode == 0
    text = (machine.root / "etc/avahi/avahi-daemon.conf").read_text(encoding="utf-8")
    assert text == "[publish]\n#publish-hinfo=yes\npublish-aaaa-on-ipv4=no\npublish-a-on-ipv6=no\n"


@pytest.mark.parametrize(("status", "expected"), [("0", 0), ("2", 0), ("1", 1)])
def test_install_waits_for_cloud_init_to_have_finished(machine, tmp_path, status, expected):
    machine.say("cloud-init", status)
    result = machine.run("install", str(tmp_path / "out"))
    assert result.returncode == expected
    assert bool(result.stdout) == (expected == 0)
    assert (tmp_path / "out").exists() == (expected == 0)


def test_install_writes_over_nothing(machine, tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "mine").write_text("", encoding="utf-8")
    result = machine.run("install", str(tmp_path / "out"))
    assert (result.returncode, result.stdout) == (1, "")
    assert "not an empty folder" in result.stderr


def test_a_machine_as_install_sets_it_up_passes(machine):
    result = machine.run("check")
    assert (result.returncode, result.stderr) == (0, "")


GAPS = {
    "/etc/cloud/cloud-init.disabled": lambda m: m.remove("etc/cloud/cloud-init.disabled"),
    "/boot/firmware/user-data": lambda m: m.put("boot/firmware/user-data", ""),
    "/boot/firmware/network-config": lambda m: m.put("boot/firmware/network-config", ""),
    "/boot/firmware/meta-data": lambda m: m.put("boot/firmware/meta-data", ""),
    "the package libportaudio2 is": lambda m: m.say("removed", "libportaudio2\n"),
    "not installed: libical-dev": lambda m: m.say(
        "build-dep", "Inst libical-dev (3.0.20-1 Ubuntu:26.04/resolute [arm64])\n"
    ),
    "apt cannot say": lambda m: (m.state / "build-dep").unlink(),
    "ubuntu.sources does not offer every source": lambda m: m.put(
        "etc/apt/sources.list.d/ubuntu.sources", SOURCES.replace("deb\n", "deb deb-src\n", 1)
    ),
    "the snap ubuntu-frame is not": lambda m: m.say("no-snaps", "ubuntu-frame\n"),
    "the snap chromium is not": lambda m: m.say("no-snaps", "chromium\n"),
    "does not set publish-aaaa-on-ipv4=no": lambda m: m.put(
        "etc/avahi/avahi-daemon.conf", "publish-aaaa-on-ipv4=yes\npublish-a-on-ipv6=no\n"
    ),
    "avahi-daemon.service is not running": lambda m: m.say(
        "down", "is-active avahi-daemon.service\n"
    ),
    "NetworkManager.service does not start": lambda m: m.say(
        "down", "is-enabled NetworkManager.service\n"
    ),
    "do org.freedesktop.timedate1.set-timezone": lambda m: m.say(
        "refused", "org.freedesktop.timedate1.set-timezone\n"
    ),
    f"there is no /etc/{RENDERER}": lambda m: m.remove(f"etc/{RENDERER}"),
    "no Wi-Fi or Ethernet connected": lambda m: m.say(
        "devices", "wifi:unmanaged\nethernet:unavailable\nloopback:connected\n"
    ),
    "waits for a reboot": lambda m: m.put("run/reboot-required", ""),
}


@pytest.mark.parametrize("message", GAPS)
def test_check_names_each_gap(machine, message):
    GAPS[message](machine)
    result = machine.run("check")
    assert (result.returncode, result.stdout) == (1, "")
    lines = result.stderr.splitlines()
    assert len(lines) == 1 and message in lines[0]


@pytest.mark.parametrize("arguments", [("install", "out"), ("check",)])
def test_root_is_sent_away(machine, tmp_path, arguments):
    (machine.bin / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (machine.bin / "id").chmod(0o755)
    result = machine.run(*(str(tmp_path / a) if a == "out" else a for a in arguments))
    assert (result.returncode, result.stdout) == (1, "")
    assert "not as root" in result.stderr and not (tmp_path / "out").exists()


@pytest.mark.parametrize("arguments", [(), ("install",), ("check", "x"), ("system", "pi")])
def test_another_usage_is_refused(machine, arguments):
    result = machine.run(*arguments)
    assert result.returncode == 2 and result.stderr.startswith("Usage")


@pytest.mark.parametrize("missing", ["ubuntu-frame", "chromium", "ubuntu-frame chromium", ""])
def test_the_kiosk_asks_for_each_snap_that_is_missing(machine, tmp_path, missing):
    """And for none when none is: it goes on to the robot's configuration, which this tree's
    python cannot read."""
    tree = tmp_path / "tree"
    shutil.copytree(TOOLS / "kiosk", tree / "tools" / "pi" / "kiosk")
    shutil.copy(TOOLS / "kiosk.sh", tree / "tools" / "pi")
    python = tree / "software" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    python.chmod(0o755)
    machine.say("no-snaps", "".join(f"{name}\n" for name in missing.split()))
    result = machine.run("check", "pi", script=tree / "tools" / "pi" / "kiosk.sh")
    assert result.returncode == 1
    assert result.stderr.splitlines() == [
        f"install the snaps first, as root: snap install {missing}"
        if missing
        else "cannot read the robot's configuration for this profile"
    ]
