# SPDX-License-Identifier: MIT
"""tools/pi/card.py, which makes the Pi's card: its hashes, its seed, its disk checks."""

from __future__ import annotations

import ctypes
import dataclasses
import errno
import importlib.util
import io
import json
import os
import sys
import time
import urllib.error
from pathlib import Path

import pytest

CARD = Path(__file__).resolve().parents[2] / "tools" / "pi" / "card.py"
_spec = importlib.util.spec_from_file_location("card", CARD)
card = importlib.util.module_from_spec(_spec)
sys.modules["card"] = card
_spec.loader.exec_module(card)

CONFIG = card.load_config()


@pytest.fixture(autouse=True)
def work(monkeypatch, tmp_path) -> Path:
    """The temporary folder that card.py uses, and clears of its leftovers."""
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.setattr(card.tempfile, "tempdir", str(folder))
    return folder


# The spec's own vectors for SHA-512 crypt (akkadia.org/drepper/SHA-crypt.txt, tests2[]).
CRYPT_VECTORS = [
    (
        "$6$saltstring",
        "Hello world!",
        "$6$saltstring$svn8UoSVapNtMuq1ukKS4tPQd8iKwSMHWjl/O817G3uBnIFNjnQJu"
        "esI68u4OTLiBFdcbYEdFCoEOfaS35inz1",
    ),
    (
        "$6$rounds=10000$saltstringsaltstring",
        "Hello world!",
        "$6$rounds=10000$saltstringsaltst$OW1/O6BYHV6BcXZu8QVeXbDWra3Oeqh0sb"
        "HbbMCVNSnCM/UrjmM0Dp8vOuZeHBy/YTBmSK6H9qs/y3RnOaw5v.",
    ),
    (
        "$6$rounds=5000$toolongsaltstring",
        "This is just a test",
        "$6$rounds=5000$toolongsaltstrin$lQ8jolhgVRVhY4b5pZKaysCLi0QBxGoNeKQ"
        "zQ3glMhwllF7oGDZxUhx1yxdYcz/e1JSbq3y6JMxxl8audkUEm0",
    ),
    (
        "$6$rounds=1400$anotherlongsaltstring",
        "a very much longer text to encrypt.  This one even stretches over morethan one line.",
        "$6$rounds=1400$anotherlongsalts$POfYwTEok97VWcjxIiSOjiykti.o/pQs.wP"
        "vMxQ6Fm7I6IoYN3CmLs66x9t0oSwbtEW7o7UmJEiDwGqd8p4ur1",
    ),
    (
        "$6$rounds=77777$short",
        "we have a short salt string but not a short password",
        "$6$rounds=77777$short$WuQyW2YR.hBNpjjRhpYD/ifIw05xdfeEyQoMxIXbkvr0g"
        "ge1a1x3yRULJ5CCaUeOxFmtlcGZelFl5CxtgfiAc0",
    ),
    (
        "$6$rounds=123456$asaltof16chars..",
        "a short string",
        "$6$rounds=123456$asaltof16chars..$BtCwjqMJGx5hrJhZywWvt0RLE8uZ4oPwc"
        "elCjmw2kSYu.Ec6ycULevoBK25fs2xXgMNrCzIMVcgEJAstJeonj1",
    ),
    (
        "$6$rounds=10$roundstoolow",
        "the minimum number is still observed",
        "$6$rounds=1000$roundstoolow$kUMsbe306n21p9R.FRkW3IGn.S9NPN0x50YhH1x"
        "hLsPuWGsUSklZt58jaTfF4ZEQpyUNGc0dqbpBYYBaHHrsX.",
    ),
]

# IEEE 802.11i-2004, H.4.1, as hostap's crypto module tests carry them
# (src/crypto/crypto_module_tests.c, passphrase_tests[]).
PSK_VECTORS = [
    (b"password", b"IEEE", "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"),
    (
        b"ThisIsAPassword",
        b"ThisIsASSID",
        "0dc0d6eb90555ed6419756b9a15ec3e3209b63df707dd508d14581f8982721af",
    ),
    (
        b"a" * 32,
        b"Z" * 32,
        "becb93866bb8c3832cb777c2f559807c8c59afcb6eae734885001300a981cc62",
    ),
]


@pytest.mark.parametrize(("setting", "key", "expected"), CRYPT_VECTORS)
def test_sha512_crypt_matches_the_specs_vectors(setting, key, expected):
    assert card.sha512_crypt(key.encode(), setting) == expected


def test_a_password_hash_checks_with_its_own_salt():
    hashed = card.password_hash("a password", 5000)
    head, salt, _ = hashed.rsplit("$", 2)
    assert head == "$6" and len(salt) == 16
    assert card.sha512_crypt(b"a password", f"$6${salt}") == hashed
    assert card.password_hash("a password", 5000) != hashed  # a new salt each time


def test_a_password_hash_names_rounds_other_than_the_default():
    hashed = card.password_hash("x", 1000)
    assert hashed.startswith("$6$rounds=1000$")
    assert card.sha512_crypt(b"x", hashed.rsplit("$", 1)[0]) == hashed


@pytest.mark.parametrize(("passphrase", "ssid", "expected"), PSK_VECTORS)
def test_wpa_psk_matches_ieee_802_11i(passphrase, ssid, expected):
    assert card.wpa_psk(passphrase, ssid) == expected


@pytest.mark.parametrize("passphrase", [b"seven77", b"x" * 64])
def test_a_passphrase_outside_8_to_63_characters_is_refused(passphrase):
    with pytest.raises(card.CardError):
        card.wpa_psk(passphrase, b"net")


def _profile(key_type: str, protected: str, material: str, ssid: bytes = b"IEEE") -> str:
    return (
        '<?xml version="1.0"?>'
        '<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
        f"<name>x</name><SSIDConfig><SSID><hex>{ssid.hex().upper()}</hex><name>x</name></SSID>"
        "</SSIDConfig><MSM><security><authEncryption><authentication>WPA2PSK</authentication>"
        "</authEncryption><sharedKey>"
        f"<keyType>{key_type}</keyType><protected>{protected}</protected>"
        f"<keyMaterial>{material}</keyMaterial></sharedKey></security></MSM></WLANProfile>"
    )


def test_a_profiles_passphrase_becomes_its_psk():
    ssid, psk = card.psk_from_wlan_profile(_profile("passPhrase", "false", "password"))
    assert (ssid, psk) == (b"IEEE", PSK_VECTORS[0][2])


def test_a_profiles_network_key_is_its_psk():
    key = "AB" * 32
    assert card.psk_from_wlan_profile(_profile("networkKey", "false", key))[1] == key.lower()


def test_a_protected_profile_gives_no_psk():
    assert card.psk_from_wlan_profile(_profile("passPhrase", "true", "01000000D08C9DDF"))[1] is None


def _local(**changes) -> card.Local:
    values = dict(
        host_name="ai-robot",
        user="pi",
        ssh_public_key=Path("key.pub"),
        country="VN",
        time_zone="Asia/Ho_Chi_Minh",
        wifi_ssid=None,
        wifi_psk=None,
        imager=None,
        cache=None,
    )
    values.update(changes)
    return card.Local(**values)


def test_a_network_without_a_wpa2_key_asks_for_another(monkeypatch):
    monkeypatch.setattr(card.sys, "platform", "win32")
    monkeypatch.setattr(card, "windows_wifi", lambda: (b"IEEE", None))
    with pytest.raises(card.CardError, match=r"no WPA2 key.*give wifi_ssid and wifi_psk"):
        card.wifi(_local())


KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample someone@somewhere"


def test_user_data_follows_imagers_cloud_config():
    files = card.write_files(CONFIG)
    text = card.user_data(_local(), "$6$salt$hash", KEY, files)
    assert text == (
        'hostname: "ai-robot"\n'
        "manage_etc_hosts: true\n"
        'timezone: "Asia/Ho_Chi_Minh"\n'
        "user:\n"
        '  name: "pi"\n'
        '  shell: "/bin/bash"\n'
        "  lock_passwd: false\n"
        '  passwd: "$6$salt$hash"\n'
        "  ssh_authorized_keys:\n"
        f'    - "{KEY}"\n'
        "  sudo: null\n"
        "ssh_pwauth: false\n"
        "write_files:\n"
        '  - path: "/etc/modprobe.d/rpi-brcmfmac.conf"\n'
        '    content: "options brcmfmac roamoff=1 feature_disable=0x282000\\n"\n'
        '    owner: "root:root"\n'
        '    permissions: "0644"\n'
        "runcmd:\n"
        '  - "systemctl start --no-block systemd-networkd.service"\n'
    )


def test_network_config_carries_the_psk_never_a_passphrase():
    psk = PSK_VECTORS[1][2]
    text = card.network_config(b"Home: 2.4", psk, "VN")
    assert text == (
        "network:\n"
        "  version: 2\n"
        "  ethernets:\n"
        "    eth0:\n"
        "      dhcp4: true\n"
        "      dhcp6: true\n"
        "      optional: true\n"
        "  wifis:\n"
        "    wlan0:\n"
        "      dhcp4: true\n"
        '      regulatory-domain: "VN"\n'
        "      access-points:\n"
        '        "Home: 2.4":\n'
        f'          password: "{psk}"\n'
        "      optional: true\n"
    )


@pytest.mark.parametrize("name", ["on", "Off", "YES", "no", "True", "fALSE", "NULL", "2", "~"])
def test_an_ssid_that_yaml_reads_as_something_else_is_quoted(name):
    assert f'        "{name}":\n' in card.network_config(name.encode(), "a" * 64, "VN")


@pytest.mark.parametrize("psk", ["password", "g" * 64, "a" * 63])
def test_network_config_refuses_what_is_not_a_psk(psk):
    with pytest.raises(card.CardError):
        card.network_config(b"net", psk, "VN")


def test_network_config_refuses_an_ssid_that_is_not_utf8():
    with pytest.raises(card.CardError):
        card.network_config(b"\xff\xfe", "a" * 64, "VN")


def test_yaml_quotes_what_could_break_out_of_a_value():
    text = card.to_yaml({"a": 'x"\n- y: z', "b": ["#c"], "c d": {}})
    assert text == 'a: "x\\"\\n- y: z"\nb:\n  - "#c"\n"c d": {}\n'
    with pytest.raises(card.CardError):
        card.to_yaml({"a": "bell\a"})


def test_local_values_come_from_the_file_then_the_environment(tmp_path):
    path = tmp_path / "card.local.toml"
    path.write_text(
        'host_name = "ai-robot"\nuser = "pi"\nssh_public_key = "k.pub"\n'
        'country = "VN"\ntime_zone = "UTC"\n',
        encoding="utf-8",
    )
    local = card.load_local(path, {"AI_ROBOT_CARD_HOST_NAME": "robot-2"})
    assert (local.host_name, local.user, local.time_zone) == ("robot-2", "pi", "UTC")
    assert local.wifi_psk is None


def test_local_values_missing_or_unknown_are_named(tmp_path):
    path = tmp_path / "card.local.toml"
    path.write_text('host_name = "ai-robot"\n', encoding="utf-8")
    with pytest.raises(card.CardError, match="user"):
        card.load_local(path, {})
    path.write_text('hostname = "ai-robot"\n', encoding="utf-8")
    with pytest.raises(card.CardError, match="unknown keys: hostname"):
        card.load_local(path, {})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("host_name", "-robot"),
        ("host_name", "ai_robot"),
        ("user", "Pi"),
        ("country", "vn"),
        ("time_zone", "Asia/Ho Chi Minh"),
        ("wifi_psk", "passphrase"),
    ],
)
def test_local_values_that_are_not_valid_are_refused(key, value):
    environ = {
        "AI_ROBOT_CARD_HOST_NAME": "ai-robot",
        "AI_ROBOT_CARD_USER": "pi",
        "AI_ROBOT_CARD_SSH_PUBLIC_KEY": "k.pub",
        "AI_ROBOT_CARD_COUNTRY": "VN",
        "AI_ROBOT_CARD_TIME_ZONE": "UTC",
    }
    environ["AI_ROBOT_CARD_" + key.upper()] = value
    with pytest.raises(card.CardError, match=key):
        card.load_local(Path("no such file"), environ)


def test_the_public_key_file_holds_one_public_key(tmp_path):
    path = tmp_path / "k.pub"
    path.write_text(KEY + "\n", encoding="utf-8")
    assert card.read_public_key(path) == KEY
    path.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
    with pytest.raises(card.CardError, match="private"):
        card.read_public_key(path)
    path.write_text(KEY + "\n" + KEY + "\n", encoding="utf-8")
    with pytest.raises(card.CardError):
        card.read_public_key(path)


def test_a_file_that_is_not_toml_is_named_without_what_it_holds(tmp_path):
    path = tmp_path / "card.local.toml"
    path.write_text('user = "pi"\nwifi_psk = 0123abcd-secret\n', encoding="utf-8")
    with pytest.raises(card.CardError) as error:
        card.load_local(path, {})
    assert str(error.value) == "card.local.toml is not TOML: line 2"
    path.write_bytes(b'user = "\xff-secret"\n')
    with pytest.raises(card.CardError) as error:
        card.load_local(path, {})
    assert str(error.value) == "card.local.toml is not TOML"


def _stdin(data: bytes, terminal: bool = False) -> io.TextIOWrapper:
    stream = io.TextIOWrapper(io.BytesIO(data), encoding="cp1252")  # as Windows opens a pipe
    stream.isatty = lambda: terminal
    return stream


def test_the_password_is_one_line_of_standard_input():
    assert card.read_password(_stdin(b"a b\r\nrest\n")) == "a b"
    assert card.read_password(_stdin("mật khẩu\n".encode())) == "mật khẩu"
    with pytest.raises(card.CardError, match="no password"):
        card.read_password(_stdin(b"\n"))
    with pytest.raises(card.CardError, match="not UTF-8") as error:
        card.read_password(_stdin(b"secret\xff\n"))
    assert "secret" not in str(error.value)


def test_a_password_typed_twice_must_be_the_same(monkeypatch):
    typed = iter(["one", "one", "one", "two"])
    monkeypatch.setattr(card.getpass, "getpass", lambda prompt: next(typed))
    assert card.read_password(_stdin(b"", terminal=True)) == "one"
    with pytest.raises(card.CardError, match="differ"):
        card.read_password(_stdin(b"", terminal=True))


SUMS = """\
c8b5d454baf26c6ed3f2a211cdd80183671aed8b67a92817cf5750e02da7f6a6 *ubuntu-26.04-preinstalled-desktop-arm64+raspi.img.xz
10604098a0c4eeb7359e58e12b01badbce8c74b0d53b414e633ba0b047b512cd *ubuntu-26.04-preinstalled-server-arm64+raspi.img.xz
8216f54cc1df2fcf7de37530a7edccdd200abd7dcfbc5d4f0407df7513544d6a *ubuntu-26.04.1-preinstalled-desktop-arm64+raspi.img.xz
d59ef9c6e85b906995501f166d00726ab80b59be7b65cdeac0fa31b996053e13 *ubuntu-26.04.1-preinstalled-server-arm64+raspi.img.xz
0000000000000000000000000000000000000000000000000000000000000000 *ubuntu-26.04.10-preinstalled-server-arm64+raspi.img.xz.zsync
"""  # noqa: E501 - Ubuntu's file, as published on 2026-08-27


def test_the_newest_point_release_is_taken():
    name, digest = card.newest_image(SUMS, "26.04", "preinstalled-server-arm64+raspi")
    assert name == "ubuntu-26.04.1-preinstalled-server-arm64+raspi.img.xz"
    assert digest.startswith("d59ef9c6")
    ten = SUMS + f"{'1' * 64} *ubuntu-26.04.10-preinstalled-server-arm64+raspi.img.xz\n"
    assert card.newest_image(ten, "26.04", "preinstalled-server-arm64+raspi")[0].startswith(
        "ubuntu-26.04.10-"
    )
    with pytest.raises(card.CardError):
        card.newest_image(SUMS, "28.04", "preinstalled-server-arm64+raspi")


def _disk(**changes) -> card.Disk:
    values = dict(
        id="1",
        device=r"\\.\PhysicalDrive1",
        path=r"\\?\usbstor#disk&ven_card&prod_reader#000000000001&0#{53f56307}",
        model="Card Reader",
        serial="000000000001",
        bus="USB",
        size=32_000_000_000,
        sector=512,
        signature=0x12345678,
        removable=True,
        system=False,
        partitions=(card.Partition(1, 536870912, "12", "FAT32", "system-boot", "E:"),),
    )
    values.update(changes)
    return card.Disk(**values)


def test_a_card_in_a_usb_reader_can_be_the_card():
    assert card.refusals(_disk(), CONFIG) == []
    assert card.refusals(_disk(bus="SD"), CONFIG) == []
    assert card.refusals(_disk(size=7_948_206_080), CONFIG) == []  # sold as 8 GB


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"bus": "NVMe"}, "NVMe bus"),
        ({"size": 0}, "no card"),
        ({"size": 6_000_000_000}, "not 7 to 512"),
        ({"size": 1_000_204_886_016}, "not 7 to 512"),
        ({"system": True}, "system"),
        ({"removable": False}, "not a removable medium"),
        ({"bus": "SD", "removable": False}, "not a removable medium"),
        ({"path": ""}, "nothing to tell it by"),
    ],
)
def test_a_disk_that_is_not_a_card_is_refused(changes, reason):
    (only,) = card.refusals(_disk(**changes), CONFIG)
    assert reason in only


def test_a_disk_that_holds_what_the_write_needs_is_known():
    disk = _disk(
        partitions=(
            card.Partition(1, 1, "7", "exFAT", "", "E:"),
            card.Partition(2, 1, "131", "", "", ""),
        )
    )
    paths = [Path(r"C:\Python\python.exe"), Path(r"e:\ai-robot\tools\pi"), Path("/tmp")]
    assert card.held_paths(disk, paths) == [paths[1]]


WINDOWS_JSON = json.dumps(
    [
        {
            "number": 0,
            "path": "\\\\?\\scsi#disk",
            "model": "An NVMe disk",
            "serial": "000000000000",
            "bus": "NVMe",
            "size": 512110190592,
            "sector": 512,
            "signature": None,
            "removable": False,
            "system": True,
            "partitions": [],
        },
        {
            "number": 1,
            "path": "\\\\?\\usbstor#disk",
            "model": "Card Reader ",
            "serial": "000000000001",
            "bus": "USB",
            "size": 32000000000,
            "sector": 512,
            "signature": 305419896,
            "removable": True,
            "system": False,
            "partitions": [
                {
                    "number": 1,
                    "size": 536870912,
                    "kind": "12",
                    "filesystem": "FAT32",
                    "label": "system-boot",
                    "mount": "E:",
                },
                {
                    "number": 2,
                    "size": 31463129088,
                    "kind": "131",
                    "filesystem": "",
                    "label": "",
                    "mount": "",
                },
            ],
        },
    ]
)


def test_windows_disks_are_read_from_powershells_json():
    system, reader = card.parse_windows_disks(WINDOWS_JSON)
    assert len(card.refusals(system, CONFIG)) == 4  # its bus, size and medium, the system on it
    assert reader.device == r"\\.\PhysicalDrive1" and reader.model == "Card Reader"
    assert (reader.path, reader.signature) == (r"\\?\usbstor#disk", 305419896)
    assert card.refusals(reader, CONFIG) == []
    assert [p.label for p in reader.partitions] == ["system-boot", ""]


@pytest.mark.parametrize("key", ["removable", "system"])
def test_what_windows_does_not_say_of_a_disk_counts_against_it(key):
    disks = json.loads(WINDOWS_JSON)
    disks[1][key] = None
    assert card.refusals(card.parse_windows_disks(json.dumps(disks))[1], CONFIG)


# Windows' own commands, whose place these functions take in PowerShell: a system disk, a card
# reader, whose second partition has no volume, a reader that holds no card, the disk that
# Windows' loader is on, and two of which Windows does not say whether they are the system's.
FAKE_WINDOWS = r"""
function Get-CimInstance($Class) {
  if ($Class -ne 'Win32_DiskDrive') { throw 'another class' }
  [pscustomobject]@{ Index = [uint32]0; Capabilities = [uint16[]](3, 4) }
  [pscustomobject]@{ Index = [uint32]1; Capabilities = [uint16[]](3, 4, 7) }
  [pscustomobject]@{ Index = [uint32]2; Capabilities = $null }
}
function New-Fake($Number, $Name, $Bus, $Size, $Signature, $Boot, $System) {
  [pscustomobject]@{
    Number = [uint32]$Number; FriendlyName = $Name; SerialNumber = "00$Number "
    Path = "\\?\disk#$Number"; BusType = $Bus; Size = [uint64]$Size
    LogicalSectorSize = [uint32]512; Signature = $Signature; IsBoot = $Boot; IsSystem = $System
  }
}
function Get-Disk {
  New-Fake 0 'System' 'NVMe' 512110190592 $null $true $false
  New-Fake 1 'Reader' 'USB' 32000000000 ([uint32]4294967295) $false $false
  New-Fake 2 'Empty' 'USB' 0 $null $false $false
  New-Fake 3 'Its loader' 'USB' 32000000000 1 $false $true
  New-Fake 4 'Boot not said' 'USB' 32000000000 1 $null $false
  New-Fake 5 'System not said' 'USB' 32000000000 1 $false $null
}
function Get-Partition($DiskNumber, $ErrorAction) {
  if ($DiskNumber -ne 1) { return }
  [pscustomobject]@{ PartitionNumber = 1; Size = [uint64]536870912; MbrType = [uint16]12
    GptType = $null; DriveLetter = [char]'E' }
  [pscustomobject]@{ PartitionNumber = 2; Size = [uint64]31463129088; MbrType = [uint16]131
    GptType = $null; DriveLetter = [char]0 }
}
function Get-Volume($ErrorAction) {
  if (@($input)[0].PartitionNumber -eq 1) {
    [pscustomobject]@{ FileSystem = 'FAT32'; FileSystemLabel = 'system-boot' }
  }
}
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_powershell_says_what_the_disks_are(monkeypatch):
    monkeypatch.setattr(card, "WINDOWS_DISKS", FAKE_WINDOWS + card.WINDOWS_DISKS)
    system, reader, empty, *others = card.list_disks()
    assert [disk.system for disk in others] == [True, True, True]
    assert system.system and not system.removable and system.partitions == ()
    assert reader == card.Disk(
        id="1",
        device=r"\\.\PhysicalDrive1",
        path=r"\\?\disk#1",
        model="Reader",
        serial="001",
        bus="USB",
        size=32000000000,
        sector=512,
        signature=0xFFFFFFFF,
        removable=True,
        system=False,
        partitions=(
            card.Partition(1, 536870912, "12", "FAT32", "system-boot", "E:"),
            card.Partition(2, 31463129088, "131", "", "", ""),
        ),
    )
    assert card.refusals(reader, CONFIG) == []
    assert not empty.removable and "no card in it" in card.refusals(empty, CONFIG)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_a_listing_that_failed_is_no_listing(monkeypatch):
    broken = "function Get-CimInstance { throw 'refused' }\n"
    monkeypatch.setattr(card, "WINDOWS_DISKS", FAKE_WINDOWS + broken + card.WINDOWS_DISKS)
    with pytest.raises(card.CardError, match="did not list"):
        card.list_disks()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows lists its disks")
def test_no_disk_is_listed_elsewhere():
    with pytest.raises(card.CardError, match="not supported"):
        card.list_disks()


def test_disks_says_which_could_be_the_card(monkeypatch, capsys):
    monkeypatch.setattr(card, "list_disks", lambda: [_disk(), _disk(id="2", removable=False)])
    assert card.main(["disks"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == "   can be the card"
    assert lines[3] == "   not the card: not a removable medium, as a card is"


def _image(partitions, signature: int = 0x12345678) -> bytes:
    """A disk of 512-byte sectors: an MBR, then each partition's first 4 KiB at its start."""
    disk = bytearray(512 * 64)
    disk[440:444] = signature.to_bytes(4, "little")
    for i, (kind, start, head) in enumerate(partitions):
        entry = 446 + 16 * i
        disk[entry + 4] = kind
        disk[entry + 8 : entry + 12] = start.to_bytes(4, "little")
        disk[start * 512 : start * 512 + len(head)] = head
    disk[510:512] = b"\x55\xaa"
    return bytes(disk)


def _fat32(label: bytes) -> bytes:
    head = bytearray(4096)
    head[3:11] = b"mkfs.fat"
    head[71:82] = label.ljust(11)
    head[82:90] = b"FAT32   "
    return bytes(head)


def _ext4(label: bytes) -> bytes:
    head = bytearray(4096)
    head[1024 + 0x38 : 1024 + 0x3A] = b"\x53\xef"
    head[1024 + 0x78 : 1024 + 0x78 + len(label)] = label
    return bytes(head)


def _reader(disk: bytes):
    return lambda offset, length: disk[offset : offset + length]


def _labels(raw: bytes, partitions: int = 0) -> list[tuple[int, str, str]]:
    """What is read from the raw disk, of which Windows lists so many partitions."""
    one = _disk().partitions[0]
    return card.read_labels(_reader(raw), _disk(partitions=(one,) * partitions))


def test_labels_are_read_from_the_raw_disk():
    disk = _image([(0x0C, 8, _fat32(b"system-boot")), (0x83, 24, _ext4(b"writable"))])
    assert _labels(disk, 2) == [
        (1, "fat32", "system-boot"),
        (2, "ext", "writable"),
    ]


def _bitlocker() -> bytes:
    head = bytearray(4096)
    head[3:11] = b"-FVE-FS-"
    return bytes(head)


def _bitlocker_to_go() -> bytes:
    """BitLocker To Go's first sector: FAT32's, but for its identifier at 424."""
    head = bytearray(_fat32(b"NO NAME"))
    head[424:440] = bytes.fromhex("3bd66749292ed84a8399f6a339e3d001")
    return bytes(head)


def _luks() -> bytes:
    return b"LUKS\xba\xbe\x00\x02".ljust(4096, b"\0")


def _named(name: bytes) -> bytes:
    """The first sectors of NTFS or exFAT."""
    return (b"\xeb\x52\x90" + name).ljust(4096, b"\0")


WHOLE = {
    "FAT32": _fat32(b"PHOTOS"),
    "BitLocker": _bitlocker(),
    "BitLocker To Go": _bitlocker_to_go(),
    "NTFS": _named(b"NTFS    "),
    "exFAT": _named(b"EXFAT   "),
}


@pytest.mark.parametrize("name", WHOLE)
def test_a_file_system_on_the_whole_disk_is_no_partition_table(name):
    raw, head = bytearray(_image([])), WHOLE[name]
    raw[3:440], raw[446:510] = head[3:440], head[446:510]
    with pytest.raises(card.CardError, match="no partition table"):
        _labels(bytes(raw))


def test_a_disk_other_than_windows_listed_is_refused():
    raw = _image(CARD_NOW)
    assert len(_labels(raw, 2)) == 2
    for listed in (1, 3):
        with pytest.raises(card.CardError, match="other partitions than Windows listed"):
            _labels(raw, listed)
    with pytest.raises(card.CardError, match="not the one that Windows listed"):
        _labels(_image(CARD_NOW, signature=0x12345679), 2)


def test_encrypted_and_unknown_partitions_are_named():
    heads = [_bitlocker(), _bitlocker_to_go(), _luks(), bytes(4096)]
    disk = _image([(0x83, 8 * (i + 1), head) for i, head in enumerate(heads)])
    assert _labels(disk, 4) == [
        (1, "bitlocker", ""),
        (2, "bitlocker", ""),
        (3, "luks", ""),
        (4, "type 0x83", ""),
    ]


def test_a_disk_without_an_mbr_or_with_gpt_is_refused():
    # Imager's Erase is what makes each of them a card that is accepted: Windows' format is not.
    with pytest.raises(card.CardError, match=r"no partition table.*\(Erase\)"):
        _labels(bytes(512 * 64))
    with pytest.raises(card.CardError, match=r"GPT.*\(Erase\)"):
        _labels(_image([(0xEE, 1, b"")]))
    erased = _image([(0x0C, 8, _fat32(b"SDCARD"))], signature=0)
    listed = _disk(signature=0)
    assert card.read_labels(_reader(erased), listed) == [(1, "fat32", "SDCARD")]


@pytest.mark.parametrize("kind", [0x05, 0x0F, 0x85])
def test_an_extended_partition_is_refused(kind):
    disk = _image([(0x0C, 8, _fat32(b"system-boot")), (kind, 24, b"")])
    with pytest.raises(card.CardError, match=r"extended.*\(Erase\)"):
        _labels(disk)


def test_the_raw_disk_is_read_at_the_offset_asked(tmp_path):
    content = b"".join(i.to_bytes(2, "little") for i in range(4096))  # each \r\n and \x1a too
    (tmp_path / "disk").write_bytes(content)
    fd, read = card.raw_reader(str(tmp_path / "disk"))
    try:
        assert read(4096, 512) == content[4096:4608]
        assert read(0, 8192) == content
    finally:
        os.close(fd)


def test_a_disk_that_is_read_short_is_refused():
    disk = _image([(0x83, 8, bytes(4096))])
    with pytest.raises(card.CardError, match="could not be read"):
        _labels(disk[: 8 * 512 + 4095])


def _answer(text: str) -> io.StringIO:
    stream = io.StringIO(text)
    stream.isatty = lambda: True
    return stream


def test_a_person_confirms_the_disk_in_capital_letters(capsys):
    card.confirm(_disk(), None, _answer("YES\n"))
    assert "'system-boot'" in capsys.readouterr().out
    for answer in ("yes\n", "\n", ""):
        for labels in (None, ["system-boot"]):
            with pytest.raises(card.CardError, match="not confirmed"):
                card.confirm(_disk(), labels, _answer(answer))


def test_a_script_says_what_the_disk_holds_instead():
    card.confirm(_disk(), [""], io.StringIO(""))
    with pytest.raises(card.CardError, match="--expect-labels"):
        card.confirm(_disk(), None, io.StringIO("YES\n"))


def _plan(tmp_path, **changes) -> dict:
    """The plan of a card in disk 1, as command_flash writes it and _write reads it."""
    plan = {
        "disk": dataclasses.asdict(_disk(partitions=LISTED)),
        "image": "ubuntu.img.xz",
        "imager": "rpi-imager",
        "user_data": str(tmp_path / "user-data"),
        "network_config": str(tmp_path / "network-config"),
        "log": str(tmp_path / "flash.log"),
        "expect_labels": None,
    }
    return json.loads(json.dumps({**plan, **changes}))


CARD_NOW = [(0x0C, 8, _fat32(b"system-boot")), (0x83, 24, _ext4(b"writable"))]
LISTED = (_disk().partitions[0], card.Partition(2, 31_463_129_088, "131", "", "", ""))


@pytest.fixture
def windows(monkeypatch, tmp_path):
    """Windows, whose disks and Imager are the test's: what the write did to them."""

    class Windows:
        disks = [_disk(id="0", removable=False), _disk(partitions=LISTED)]  # noqa: RUF012
        raw = _image(CARD_NOW)
        imager_status = 0
        written = []  # noqa: RUF012
        ejected = []  # noqa: RUF012

    self = Windows()
    self.written, self.ejected = [], []

    def raw_reader(device):
        assert device == _disk().device
        return os.open(os.devnull, os.O_RDONLY), _reader(self.raw)

    def run(command, **kwargs):
        self.written.append(command)
        return card.subprocess.CompletedProcess(command, self.imager_status)

    monkeypatch.setattr(card, "list_disks", lambda: list(self.disks))
    monkeypatch.setattr(card, "raw_reader", raw_reader)
    monkeypatch.setattr(card.subprocess, "run", run)
    monkeypatch.setattr(card, "read_back", lambda root, plan, log: None)
    monkeypatch.setattr(
        card, "eject_windows", lambda volume, wait, log: self.ejected.append(volume)
    )
    return self


def _mounted(tmp_path, **changes) -> card.Disk:
    first = dataclasses.replace(LISTED[0], mount=str(tmp_path))
    return _disk(partitions=(first, LISTED[1]), **changes)


def test_the_disk_confirmed_is_written_read_back_and_ejected(windows, tmp_path):
    windows.disks = [_mounted(tmp_path)]
    plan = _plan(
        tmp_path,
        disk=dataclasses.asdict(windows.disks[0]),
        expect_labels=["system-boot", "writable"],
    )
    assert card.write_card(plan, CONFIG) == 0
    assert windows.written == [card.imager_command(plan, _disk().device)]
    assert len(windows.ejected) == 1
    assert "the card is ready" in Path(plan["log"]).read_text(encoding="utf-8")


CHANGED = {
    "gone": {"id": "0"},
    "another reader": {"path": r"\\?\usbstor#other"},
    "another serial number": {"serial": "2"},
    "another size": {"size": 32_000_000_512},
    "another sector": {"sector": 4096},
    "another label": {"partitions": (dataclasses.replace(LISTED[0], label="PHOTOS"), LISTED[1])},
}


@pytest.mark.parametrize("change", CHANGED)
def test_a_disk_that_changed_since_it_was_confirmed_is_not_written(windows, tmp_path, change):
    windows.disks = [_disk(**{"partitions": LISTED, **CHANGED[change]})]
    plan = _plan(tmp_path)
    assert card.write_card(plan, CONFIG) == 1
    assert windows.written == []
    assert "stopped: disk 1 " in Path(plan["log"]).read_text(encoding="utf-8")


def test_another_card_in_the_same_reader_is_not_written(windows, tmp_path):
    windows.disks = [_disk(partitions=LISTED, signature=1)]
    windows.raw = _image(CARD_NOW, signature=1)
    plan = _plan(tmp_path)
    assert card.write_card(plan, CONFIG) == 1
    assert windows.written == []
    assert "has changed since it was checked" in Path(plan["log"]).read_text(encoding="utf-8")


BOOT = CARD_NOW[0]


# The disk's bytes, the labels expected, and why it is refused. By a name, since pytest would
# put the bytes in the case's name, and Windows takes no such name.
HOLDS = {
    "BitLocker": (_image([BOOT, (0x07, 24, _bitlocker())]), None, "encrypted"),
    "BitLocker To Go": (_image([BOOT, (0x0C, 24, _bitlocker_to_go())]), None, "encrypted"),
    "LUKS": (_image([BOOT, (0x83, 24, _luks())]), None, "encrypted"),
    "GPT": (_image([(0xEE, 1, b"")]), None, "GPT"),
    "a partition less": (_image([BOOT]), None, "other partitions"),
    "another signature": (_image(CARD_NOW, signature=1), None, "not the one that Windows listed"),
    "no table": (bytes(512 * 64), None, "no partition table"),
    "nothing readable": (b"", None, "could not be read"),
    "a label more": (_image(CARD_NOW), ["system-boot"], "labels are not"),
    "labels in another order": (_image(CARD_NOW), ["writable", "system-boot"], "labels are not"),
    "labels where none were": (_image(CARD_NOW), [""], "labels are not"),
}


@pytest.mark.parametrize("name", HOLDS)
def test_a_disk_that_holds_something_else_is_not_written(windows, tmp_path, name):
    windows.raw, labels, reason = HOLDS[name]
    plan = _plan(tmp_path, expect_labels=labels)
    assert card.write_card(plan, CONFIG) == 1
    assert windows.written == []
    assert reason in Path(plan["log"]).read_text(encoding="utf-8").splitlines()[-1]


def test_a_disk_that_cannot_be_read_is_not_written(windows, tmp_path, monkeypatch):
    def raw_reader(device):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(card, "raw_reader", raw_reader)
    assert card.write_card(_plan(tmp_path), CONFIG) == 1
    assert windows.written == []


def test_the_administrators_part_refuses_a_disk_that_cannot_be_the_card(windows, tmp_path):
    # Whatever the plan says: _write runs from a file.
    windows.disks = [_disk(partitions=LISTED, system=True)]
    plan = _plan(tmp_path, disk=dataclasses.asdict(windows.disks[0]))
    assert card.write_card(plan, CONFIG) == 1
    assert windows.written == []


def test_a_write_that_imager_failed_is_not_a_card(windows, tmp_path):
    windows.imager_status = 1
    plan = _plan(tmp_path)
    assert card.write_card(plan, CONFIG) == 1
    assert len(windows.written) == 1 and windows.ejected == []
    last = Path(plan["log"]).read_text(encoding="utf-8").splitlines()[-1]
    assert "stopped: Imager failed" in last and "own window" in last and plan["image"] in last


def test_a_card_that_does_not_read_back_is_not_ejected(windows, tmp_path, monkeypatch):
    windows.disks = [_mounted(tmp_path)]

    def read_back(root, plan, log):
        raise card.CardError("user-data is not on the card")

    monkeypatch.setattr(card, "read_back", read_back)
    plan = _plan(tmp_path, disk=dataclasses.asdict(windows.disks[0]))
    assert card.write_card(plan, CONFIG) == 1
    assert len(windows.written) == 1 and windows.ejected == []


def test_a_card_that_was_not_ejected_is_not_said_to_be_ready(windows, tmp_path, monkeypatch):
    windows.disks = [_mounted(tmp_path)]

    def eject(volume, wait, log):
        raise card.CardError(f"{volume} did not eject")

    monkeypatch.setattr(card, "eject_windows", eject)
    plan = _plan(tmp_path, disk=dataclasses.asdict(windows.disks[0]))
    assert card.write_card(plan, CONFIG) == 1
    assert "the card is ready" not in Path(plan["log"]).read_text(encoding="utf-8")


# winioctl.h's FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME, IOCTL_STORAGE_MEDIA_REMOVAL and
# IOCTL_STORAGE_EJECT_MEDIA.
LOCK, DISMOUNT, REMOVAL, EJECT = 0x00090018, 0x00090020, 0x002D4804, 0x002D4808


class FakeVolume:
    """kernel32, as eject_windows calls it: a volume that refuses a code so many times."""

    def __init__(self, refused, opened=5):
        self.refused, self.sent, self.closed = dict(refused), [], []

        def create(name, *rest):
            self.name = name
            return opened

        self.CreateFileW = create

    def __call__(self, name, use_last_error):
        return self

    def DeviceIoControl(self, handle, code, *rest):
        self.sent.append(code)
        self.refused[code] = self.refused.get(code, 0) - 1
        return self.refused[code] < 0

    def CloseHandle(self, handle):
        self.closed.append(handle.value)


@pytest.fixture
def volume(monkeypatch):
    def eject(refused, **opened):
        fake, lines = FakeVolume(refused, **opened), []
        monkeypatch.setattr(ctypes, "WinDLL", fake, raising=False)
        monkeypatch.setattr(card.time, "sleep", lambda seconds: None)
        return fake, lines, lambda wait: card.eject_windows("E:", wait, lines.append)

    return eject


def test_the_card_is_locked_dismounted_and_ejected(volume):
    fake, lines, eject = volume({LOCK: 2})  # something had it open
    eject(60)
    assert fake.name == r"\\.\E:"
    assert fake.sent == [LOCK, LOCK, LOCK, DISMOUNT, REMOVAL, EJECT]
    assert (lines, fake.closed) == (["E: ejected"], [5])


@pytest.mark.parametrize(
    ("code", "reason"), [(LOCK, "in use"), (DISMOUNT, "not dismount"), (EJECT, "not eject")]
)
def test_a_card_that_does_not_eject_is_said(volume, code, reason):
    fake, lines, eject = volume({code: float("inf")})
    with pytest.raises(card.CardError, match=reason):
        eject(0)
    assert fake.sent[-1] == code and (lines, fake.closed) == ([], [5])


def test_a_volume_that_cannot_be_opened_is_said(volume):
    fake, _, eject = volume({}, opened=ctypes.c_void_p(-1).value)
    with pytest.raises(card.CardError, match="cannot open E: to eject it"):
        eject(0)
    assert fake.sent == []


def test_a_card_that_comes_back_as_another_disk_is_not_read(windows, tmp_path):
    plan = _plan(tmp_path)
    for other in ({"serial": "2"}, {"path": r"\\?\usbstor#other"}, {"size": 32_000_000_512}):
        windows.disks = [_mounted(tmp_path, **other)]
        with pytest.raises(card.CardError, match="not the disk checked before"):
            card.boot_partition(plan, 0)
    windows.disks = [_disk(partitions=())]
    with pytest.raises(card.CardError, match="was not mounted"):
        card.boot_partition(plan, 0)


class FakeWinDLL:
    """shell32 and kernel32, as run_elevated calls them."""

    def __init__(self, started=1, process=5, waits=(0x102, 0), read=1, code=0):
        self.started, self.process, self.read, self.code = started, process, read, code
        self.waits = iter(waits)
        self.closed = []

    def __call__(self, name, use_last_error):
        return self

    def ShellExecuteExW(self, info):
        self.parameters = info._obj.lpParameters
        info._obj.hProcess = self.process
        return self.started

    def WaitForSingleObject(self, process, milliseconds):
        waited = next(self.waits)
        if waited == "Ctrl-C":
            raise KeyboardInterrupt
        return waited

    def GetExitCodeProcess(self, process, code):
        code._obj.value = self.code
        return self.read

    def CloseHandle(self, process):
        self.closed.append(process.value)


@pytest.fixture
def elevated(monkeypatch, tmp_path):
    def run(error=0, **behaviour):
        dll = FakeWinDLL(**behaviour)
        monkeypatch.setattr(ctypes, "WinDLL", dll, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)
        log = tmp_path / "flash.log"
        log.write_text("12:00:00 a line\n", encoding="utf-8")
        return dll, lambda: card.run_elevated(["_write", "a plan.json"], log)

    return run


def test_the_administrators_part_is_waited_for_and_shown(elevated, capsys):
    dll, run = elevated(waits=(0x102, "Ctrl-C", 0x102, 0), code=1)
    assert run() == 1
    assert dll.parameters.endswith('card.py _write "a plan.json"')
    out = capsys.readouterr().out
    assert out.count("a line") == 1 and "waiting for it to end" in out
    assert dll.closed == [5]


@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [
        ({"started": 0, "error": 1223}, "declined"),
        ({"started": 0, "error": 2}, "did not start"),
        ({"process": None}, "does not say how the write ended"),
        ({"waits": (0x102, 0xFFFFFFFF)}, "does not say how the write ended"),
        ({"read": 0}, "does not say how the write ended"),
    ],
)
def test_a_write_whose_end_is_not_known_is_not_a_card(elevated, behaviour, reason):
    _, run = elevated(**behaviour)
    with pytest.raises(card.CardError, match=reason):
        run()


PASSWORD, SSID, PSK = "correct horse", "Home", "ab" * 32


@pytest.fixture
def flash(windows, monkeypatch, tmp_path):
    """card.py flash, up to the administrator's part, which the test answers for: its output,
    its error, the plan and the seed that it was given."""
    key = tmp_path / "k.pub"
    key.write_text(KEY, encoding="utf-8")
    local = _local(ssh_public_key=key, wifi_ssid=SSID, wifi_psk=PSK, cache=tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    seen = {"code": 0}

    def run_elevated(arguments, log):
        seen["arguments"], seen["log"] = arguments, log
        plan = json.loads(Path(arguments[1]).read_text(encoding="utf-8"))
        seen["plan"] = plan
        seen["user-data"] = Path(plan["user_data"]).read_text(encoding="utf-8")
        seen["network-config"] = Path(plan["network_config"]).read_text(encoding="utf-8")
        return seen["code"]

    def read_password(stream=None):
        seen["asked"] = True
        return PASSWORD

    monkeypatch.setattr(card, "load_local", lambda path, environ: local)
    monkeypatch.setattr(card, "find_imager", lambda local: "rpi-imager")
    monkeypatch.setattr(card, "fetch_image", lambda config, local: (Path("u.img.xz"), "0" * 64))
    monkeypatch.setattr(card, "read_password", read_password)
    monkeypatch.setattr(card, "is_admin", lambda: False)
    monkeypatch.setattr(card, "run_elevated", run_elevated)
    seen["run"] = lambda *arguments: card.main(["flash", *arguments])
    return seen


def test_flash_hands_the_disk_confirmed_to_the_administrators_part(flash, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", _answer("YES\n"))
    assert flash["run"]("1") == 0
    assert flash["arguments"][0] == "_write"
    assert card.planned_disk(flash["plan"]) == _disk(partitions=LISTED)
    assert flash["plan"]["expect_labels"] is None
    assert list((tmp_path / "work").iterdir()) == []  # the seed is gone


def test_a_seed_that_cannot_be_deleted_is_said(flash, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "stdin", _answer("YES\n"))
    monkeypatch.setattr(card.shutil, "rmtree", lambda folder, ignore_errors: None)
    assert flash["run"]("1") == 0
    (left,) = (tmp_path / "work").iterdir()
    assert f"delete {left}" in capsys.readouterr().err
    seed = (left / "seed" / "user-data").read_bytes()
    assert seed and not seed.strip(b"\0")


def _left(work: Path, name: str | None = None, hours: float = 25) -> Path:
    """What a run that was cut short so many hours ago left in the temporary folder."""
    folder = work / name if name else Path(card.tempfile.mkdtemp(prefix=card.WORK_PREFIX))
    (folder / "seed").mkdir(parents=True)
    (folder / "seed" / "user-data").write_text("a hash", encoding="utf-8")
    then = time.time() - hours * 3600
    os.utime(folder, (then, then))
    return folder


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))  # needs no right, as a symlink does
    else:
        link.symlink_to(target)


def test_the_next_run_deletes_what_a_cut_one_left(work, monkeypatch, capsys):
    monkeypatch.setattr(card, "list_disks", lambda: [])
    left = _left(work)
    assert card.main(["disks"]) == 0
    assert list(work.iterdir()) == []
    assert f"Deleted {left.resolve()}" in capsys.readouterr().out


def test_nothing_else_in_the_temporary_folder_is_deleted(work, monkeypatch, capsys):
    monkeypatch.setattr(card, "list_disks", lambda: [])
    _left(work, hours=23)  # a run that may still go on
    _left(work, "ai-robot-card-")
    _left(work, "ai-robot-card-mine")
    _left(work, "ai-robot-card-ab_c1234-mine")
    _left(work, "my-ai-robot-card-ab_c1234")
    (work / "ai-robot-card-afile_12").write_text("", encoding="utf-8")
    os.utime(work / "ai-robot-card-afile_12", (0, 0))
    before = sorted(work.rglob("*"))
    assert card.main(["disks"]) == 0
    assert sorted(work.rglob("*")) == before
    out, err = capsys.readouterr()
    assert "Deleted" not in out and err == ""


def test_a_link_with_a_leftovers_name_is_not_followed(work, tmp_path, capsys):
    mine = _left(tmp_path, "mine")
    _link(work / "ai-robot-card-alink_12", mine)
    card.delete_leftovers({"flash": {"leftovers_h": -1}})  # a new link is old enough
    assert (mine / "seed" / "user-data").read_bytes() == b"a hash"
    assert (work / "ai-robot-card-alink_12").exists() and capsys.readouterr().err == ""


def test_another_users_leftover_is_not_touched(work, monkeypatch):
    left = _left(work)
    monkeypatch.setattr(os, "getuid", lambda: left.stat().st_uid + 1, raising=False)
    card.delete_leftovers(CONFIG)
    assert left.exists()


def test_a_link_in_a_leftover_is_not_followed(work, tmp_path):
    mine = _left(tmp_path, "mine")
    left = _left(work)
    _link(left / "link", mine)
    os.utime(left, (0, 0))
    card.delete_leftovers(CONFIG)
    assert not left.exists()
    assert (mine / "seed" / "user-data").read_bytes() == b"a hash"


def test_a_file_of_a_leftover_with_a_name_elsewhere_keeps_its_text(work, tmp_path):
    mine = tmp_path / "mine"
    mine.write_text("mine", encoding="utf-8")
    left = _left(work)
    os.link(mine, left / "seed" / "mine")
    os.utime(left, (0, 0))
    card.delete_leftovers(CONFIG)
    assert not left.exists()
    assert mine.read_text(encoding="utf-8") == "mine"


def test_a_leftover_that_cannot_be_walked_is_still_deleted(work, monkeypatch):
    """As by Python 3.11's ``rglob``, when the disk fails to list a folder of it."""

    def broken(self, pattern):
        raise OSError(errno.EIO, "cannot list it", str(self))

    left = _left(work)
    monkeypatch.setattr(card.Path, "rglob", broken)
    card._wipe(left)
    assert not left.exists()


def test_a_failure_to_tidy_does_not_stop_the_command(monkeypatch, capsys):
    def none() -> str:
        raise FileNotFoundError("no usable temporary directory")

    monkeypatch.setattr(card, "list_disks", lambda: [_disk()])
    monkeypatch.setattr(card.tempfile, "gettempdir", none)
    assert card.main(["disks"]) == 0
    out, err = capsys.readouterr()
    assert "can be the card" in out
    assert "not looked for: no usable temporary directory" in err


def test_the_administrators_part_deletes_no_leftover(work, tmp_path, monkeypatch):
    left = _left(work)
    monkeypatch.setattr(card, "write_card", lambda plan, config: 0)
    (tmp_path / "plan.json").write_text("{}", encoding="utf-8")
    assert card.main(["_write", str(tmp_path / "plan.json")]) == 0
    assert left.exists()


def test_a_seed_rendered_again_is_the_persons_alone(tmp_path):
    (tmp_path / "k.pub").write_text(KEY, encoding="utf-8")
    local = _local(ssh_public_key=tmp_path / "k.pub", wifi_ssid="Home", wifi_psk="ab" * 32)
    for name in ("user-data", "network-config"):
        (tmp_path / name).write_text("old", encoding="utf-8")
        (tmp_path / name).chmod(0o644)
    for path in card.render(CONFIG, local, tmp_path, "password"):
        if sys.platform != "win32":
            assert path.stat().st_mode & 0o777 == 0o600
        assert "old" not in path.read_text(encoding="utf-8")


def test_the_password_and_the_key_stay_in_the_seed(flash, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _answer("YES\n"))
    assert flash["run"]("1") == 0
    out, err = capsys.readouterr()
    hashed = card.re.search(r'passwd: "([^"]+)"', flash["user-data"])[1]
    assert card.sha512_crypt(PASSWORD.encode(), hashed) == hashed
    assert PSK in flash["network-config"]
    shown = [out, err, json.dumps(flash["plan"]), *flash["arguments"]]
    for secret in (PASSWORD, PSK, hashed):
        assert not any(secret in text for text in shown)
    assert PASSWORD not in flash["user-data"] and PSK not in flash["user-data"]


@pytest.mark.parametrize(
    ("arguments", "answer", "message"),
    [
        (("3",), "YES\n", "there is no disk 3"),
        (("0",), "YES\n", "not a removable medium"),
        (("1",), "yes\n", "not confirmed"),
    ],
)
def test_flash_stops_before_it_asks_for_the_password(
    flash, monkeypatch, capsys, arguments, answer, message
):
    monkeypatch.setattr(sys, "stdin", _answer(answer))
    assert flash["run"](*arguments) == 1
    assert message in capsys.readouterr().err
    assert "asked" not in flash and "plan" not in flash


def test_flash_from_a_script_needs_the_labels(flash, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("password\n"))
    assert flash["run"]("1") == 1
    assert "--expect-labels" in capsys.readouterr().err and "plan" not in flash
    assert flash["run"]("1", "--expect-labels", "") == 0
    assert flash["plan"]["expect_labels"] == [""]
    assert flash["run"]("1", "--expect-labels", "system-boot,writable") == 0
    assert flash["plan"]["expect_labels"] == ["system-boot", "writable"]


@pytest.mark.parametrize("needed", ["tool", "cache", "temporary folder", "Imager", "Python"])
def test_flash_refuses_the_disk_its_own_files_are_on(flash, work, monkeypatch, capsys, needed):
    path = {
        "tool": card.HERE,
        "cache": work.parent / "cache",
        "temporary folder": work,
        "Imager": Path("rpi-imager"),
        "Python": Path(sys.executable),
    }[needed].resolve()
    monkeypatch.setattr(sys, "stdin", _answer("YES\n"))
    monkeypatch.setattr(card, "held_paths", lambda disk, paths: [p for p in paths if p == path])
    assert flash["run"]("1") == 1
    assert f"it holds {path}, which the write needs" in capsys.readouterr().err
    assert "plan" not in flash


def test_a_write_that_failed_says_where_to_read_why(flash, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "stdin", _answer("YES\n"))
    flash["code"] = 1
    assert flash["run"]("1") == 1
    assert f"the card is not ready: {flash['log']} says why" in capsys.readouterr().err
    assert list((tmp_path / "work").iterdir()) == []


def test_imager_verifies_and_leaves_the_card_in():
    plan = {
        "user_data": "u",
        "network_config": "n",
        "image": "i.img.xz",
        "imager": "rpi-imager",
    }
    command = card.imager_command(plan, r"\\.\PhysicalDrive1")
    assert command[:2] == ["rpi-imager", "--cli"]
    assert not {"--disable-verify", "--log-file", "--debug"} & set(command)
    assert "--disable-eject" in command
    assert command[-2:] == ["i.img.xz", r"\\.\PhysicalDrive1"]
    assert command[command.index("--cloudinit-networkconfig") + 1] == "n"


def test_the_read_back_compares_the_seed_as_imager_writes_it(tmp_path):
    seed, root = tmp_path / "seed", tmp_path / "card"
    seed.mkdir()
    (root / "current").mkdir(parents=True)
    (seed / "user-data").write_bytes(b"hostname: x\n")
    (seed / "network-config").write_bytes(b"network: {}\n")
    (root / "user-data").write_bytes(b"#cloud-config\nhostname: x\n")
    (root / "network-config").write_bytes(b"network: {}\n")
    (root / "meta-data").write_bytes(b"instance-id: x\n")
    (root / "current" / "cmdline.txt").write_bytes(b"root=LABEL=writable\n")
    plan = {"user_data": seed / "user-data", "network_config": seed / "network-config"}
    lines = []
    card.read_back(root, plan, lines.append)
    assert lines == [
        "user-data: as rendered",
        "network-config: as rendered",
        "meta-data: present",
        "current/cmdline.txt: present",
    ]
    (root / "network-config").write_bytes(b"network: {x}\n")
    with pytest.raises(card.CardError, match="network-config on the card differs"):
        card.read_back(root, plan, lines.append)
    (root / "network-config").write_bytes(b"network: {}\n")
    (root / "current" / "cmdline.txt").unlink()
    with pytest.raises(card.CardError, match=r"current/cmdline\.txt"):
        card.read_back(root, plan, lines.append)


def _fake_gpg(monkeypatch, valid: str, status: int = 0, code: str = "GOODSIG"):
    """gpg as subprocess.run sees it: the calls it gets, and a VALIDSIG for the key given."""
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        out = f"[GNUPG:] {code} {valid[-16:]} x\n[GNUPG:] VALIDSIG {valid} 2026-08-27 x\n"
        verify = "--verify" in command
        return card.subprocess.CompletedProcess(command, status * verify, out if verify else "")

    monkeypatch.setattr(card, "find_gpg", lambda: "gpg")
    monkeypatch.setattr(card, "_fetch", lambda url, path, timeout: path.write_bytes(b"key"))
    monkeypatch.setattr(card.subprocess, "run", run)
    return calls


def _serve(monkeypatch, files: dict[str, bytes]) -> list[str]:
    """The files that _fetch finds, by the end of their URL; what it is asked for."""
    asked = []

    def fetch(url, path, timeout):
        asked.append(url.rsplit("/", 1)[1])
        path.write_bytes(files[asked[-1]])

    monkeypatch.setattr(card, "_fetch", fetch)
    return asked


IMAGE = "ubuntu-26.04.1-preinstalled-server-arm64+raspi.img.xz"


def test_the_image_is_fetched_once_and_checked(monkeypatch, tmp_path):
    content = b"an image"
    sums = f"{card.hashlib.sha256(content).hexdigest()} *{IMAGE}\n".encode()
    asked = _serve(
        monkeypatch, {"SHA256SUMS": sums, "SHA256SUMS.gpg": b"signature", IMAGE: content}
    )
    checked = []
    monkeypatch.setattr(card, "check_signature", lambda *arguments: checked.append(arguments[1:3]))
    local = _local(cache=tmp_path / "cache")
    for _ in range(2):
        path, digest = card.fetch_image(CONFIG, local)
        assert path == tmp_path / "cache" / IMAGE and sums.startswith(digest.encode())
    assert asked.count(IMAGE) == 1
    assert [[p.name for p in pair] for pair in checked] == [["SHA256SUMS", "SHA256SUMS.gpg"]] * 2
    path.write_bytes(b"an image damaged in the cache")
    card.fetch_image(CONFIG, local)
    assert path.read_bytes() == content


def test_an_image_that_is_not_the_one_signed_is_not_kept(monkeypatch, tmp_path):
    sums = f"{'1' * 64} *{IMAGE}\n".encode()
    asked = _serve(
        monkeypatch, {"SHA256SUMS": sums, "SHA256SUMS.gpg": b"signature", IMAGE: b"other"}
    )
    monkeypatch.setattr(card, "check_signature", lambda *arguments: None)
    local = _local(cache=tmp_path / "cache")
    with pytest.raises(card.CardError, match="does not match"):
        card.fetch_image(CONFIG, local)
    assert list((tmp_path / "cache").iterdir()) == []

    def refuse(*arguments):
        raise card.CardError("not signed")

    asked.clear()
    monkeypatch.setattr(card, "check_signature", refuse)
    with pytest.raises(card.CardError, match="not signed"):
        card.fetch_image(CONFIG, local)
    assert IMAGE not in asked


def test_a_fetch_that_fails_says_so_and_keeps_nothing(monkeypatch, tmp_path):
    class Cut(io.BytesIO):
        def read(self, size):
            raise ConnectionResetError("cut")

    def urlopen(url, timeout):
        if timeout == 1:
            raise urllib.error.URLError("no route")
        return Cut()

    monkeypatch.setattr(card.urllib.request, "urlopen", urlopen)
    for timeout, reason in ((1, "no route"), (2, "cut")):
        with pytest.raises(card.CardError, match=f"cannot fetch https://x/y: {reason}"):
            card._fetch("https://x/y", tmp_path / "y", timeout)
        assert list(tmp_path.glob("y*")) == []


def test_a_fetch_that_fails_says_so_though_its_part_is_held_open(monkeypatch, tmp_path):
    def urlopen(url, timeout):
        raise urllib.error.URLError("no route")

    def held(path, missing_ok=False):
        raise PermissionError("in use")

    monkeypatch.setattr(card.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(card.Path, "unlink", held)
    with pytest.raises(card.CardError, match="cannot fetch https://x/y: no route"):
        card._fetch("https://x/y", tmp_path / "y", 1)


def test_gpg_gets_paths_relative_to_its_folder(monkeypatch, tmp_path):
    # Git for Windows' gpg is an MSYS2 program: it takes "C:/..." for a relative path.
    calls = _fake_gpg(monkeypatch, CONFIG["image"]["signing_key"])
    sums, sig = tmp_path / "SHA256SUMS", tmp_path / "SHA256SUMS.gpg"
    card.check_signature(CONFIG, sums, sig, tmp_path)
    assert [c[0][-2:] for c in calls] == [
        ["--import", "signing-key.asc"],
        ["SHA256SUMS.gpg", "SHA256SUMS"],
    ]
    for command, kwargs in calls:
        assert kwargs["cwd"] == tmp_path
        assert command[command.index("--homedir") + 1] == "gnupg"
        assert "--no-autostart" in command
        assert not any(str(tmp_path) in part or ":" in part for part in command[1:])


SIGNING_KEY = CONFIG["image"]["signing_key"]


@pytest.mark.parametrize(
    ("key", "status", "code"),
    [
        ("0" * 40, 0, "GOODSIG"),
        ("0" * 24 + SIGNING_KEY[-16:], 0, "GOODSIG"),
        (SIGNING_KEY, 1, "GOODSIG"),
        (SIGNING_KEY, 0, "REVKEYSIG"),
        (SIGNING_KEY, 0, "EXPKEYSIG"),
    ],
)
def test_a_signature_that_is_not_the_keys_is_refused(monkeypatch, tmp_path, key, status, code):
    _fake_gpg(monkeypatch, key, status, code)
    with pytest.raises(card.CardError, match="not signed by the key"):
        card.check_signature(CONFIG, tmp_path / "S", tmp_path / "S.gpg", tmp_path)


def test_no_image_is_taken_unsigned(monkeypatch, tmp_path):
    monkeypatch.setattr(card, "find_gpg", lambda: None)
    with pytest.raises(card.CardError, match="no gpg"):
        card.check_signature(CONFIG, tmp_path / "S", tmp_path / "S.gpg", tmp_path)
