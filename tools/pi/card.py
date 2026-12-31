#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
#
# The developer's microSD card for the robot's Raspberry Pi, made from a computer: Ubuntu
# Server for Raspberry Pi (docs/decisions/0017-ros-2.md), written by Raspberry Pi Imager's
# command line with a cloud-init seed for the first boot. tools/pi/README.md says how to use it.
#
#   card.py disks                 the disks the card could be
#   card.py image                 fetches Ubuntu's image and checks it
#   card.py render DIR            writes the seed (user-data, network-config) into DIR
#   card.py flash DISK            all of it, onto the disk named, once the person confirms it
#
# The card's values are in card.toml beside this file. Those of one robot and one computer
# come from card.local.toml (git-ignored; card.local.example.toml shows them) or from
# AI_ROBOT_CARD_* environment variables. The robot's user's password is read on standard input
# and reaches the card only as a SHA-512 crypt hash. The Wi-Fi's passphrase, read from this
# computer's saved profile, reaches the card only as the PSK derived from it. Neither is
# printed, logged, written to a file or put on a command line.
#
# The standard library only, Python 3.11 or newer (tomllib).

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import getpass
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "card.toml"
LOCAL = HERE / "card.local.toml"
ENV_PREFIX = "AI_ROBOT_CARD_"


class CardError(Exception):
    """A reason to stop, said to the person making the card. It never holds a secret."""


def read_toml(path: Path) -> dict:
    """The file's values. An error names the place only: the file can hold the Wi-Fi's PSK."""
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        where = re.search(r"line \d+", str(e))
        raise CardError(f"{path.name} is not TOML{f': {where[0]}' if where else ''}") from None


# ---------------------------------------------------------------------------------------------
# Values


@dataclasses.dataclass(frozen=True)
class Local:
    """The values of one robot and one computer."""

    host_name: str
    user: str
    ssh_public_key: Path
    country: str
    time_zone: str
    wifi_ssid: str | None
    wifi_psk: str | None
    imager: str | None
    cache: Path | None


LOCAL_KEYS = (
    "host_name",
    "user",
    "ssh_public_key",
    "country",
    "time_zone",
    "wifi_ssid",
    "wifi_psk",
    "imager",
    "cache",
)
REQUIRED = ("host_name", "user", "ssh_public_key", "country", "time_zone")

# RFC 1123 section 2.1: a host name's label is letters, digits and hyphens, at most 63, and
# neither starts nor ends with a hyphen.
HOST_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
# Ubuntu's adduser.conf(5) NAME_REGEX, its default for a user's name.
USER_NAME = re.compile(r"[a-z][-a-z0-9_]*")
# ISO 3166-1 alpha-2, as netplan's regulatory-domain takes it.
COUNTRY = re.compile(r"[A-Z]{2}")
# A tz database name (tzfile(5)): "Area/Location", or a name such as "UTC".
TIME_ZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*")
HEX_PSK = re.compile(r"[0-9a-fA-F]{64}")


def load_config(path: Path = CONFIG) -> dict:
    return read_toml(path)


def load_local(path: Path, environ: dict[str, str]) -> Local:
    """The local file's values, each replaced by its AI_ROBOT_CARD_* variable when set."""
    values: dict[str, object] = read_toml(path) if path.is_file() else {}
    unknown = sorted(set(values) - set(LOCAL_KEYS))
    if unknown:
        raise CardError(f"{path.name}: unknown keys: {', '.join(unknown)}")
    for key in LOCAL_KEYS:
        name = ENV_PREFIX + key.upper()
        if environ.get(name):
            values[key] = environ[name]
    missing = [k for k in REQUIRED if not values.get(k)]
    if missing:
        raise CardError(
            f"missing values: {', '.join(missing)} (in {path.name}, or as "
            f"{', '.join(ENV_PREFIX + k.upper() for k in missing)})"
        )
    for key, value in values.items():
        if not isinstance(value, str):
            raise CardError(f"{key} must be a string")
    local = Local(
        host_name=values["host_name"],
        user=values["user"],
        ssh_public_key=Path(values["ssh_public_key"]).expanduser(),
        country=values["country"],
        time_zone=values["time_zone"],
        wifi_ssid=values.get("wifi_ssid") or None,
        wifi_psk=values.get("wifi_psk") or None,
        imager=values.get("imager") or None,
        cache=Path(values["cache"]).expanduser() if values.get("cache") else None,
    )
    checks = (
        ("host_name", HOST_NAME, local.host_name),
        ("user", USER_NAME, local.user),
        ("country", COUNTRY, local.country),
        ("time_zone", TIME_ZONE, local.time_zone),
    )
    for key, pattern, value in checks:
        if not pattern.fullmatch(value):
            raise CardError(f"{key} is not valid")
    if local.wifi_psk is not None and not HEX_PSK.fullmatch(local.wifi_psk):
        raise CardError("wifi_psk must be 64 hexadecimal digits")
    return local


def read_public_key(path: Path) -> str:
    """The one public key in an OpenSSH .pub file (sshd(8), AUTHORIZED_KEYS FILE FORMAT)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise CardError(f"cannot read the public key {path}: {e.strerror}") from None
    if "PRIVATE KEY" in text:
        raise CardError(f"{path} is a private key: name the .pub file")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1 or not re.match(r"(ssh-|ecdsa-|sk-)\S+ \S+", lines[0]):
        raise CardError(f"{path} does not hold one OpenSSH public key")
    return lines[0]


def read_password(stream=None) -> str:
    """The user's password: asked twice on a terminal, or one line of standard input."""
    stream = stream or sys.stdin
    if stream.isatty():
        first = getpass.getpass("The robot user's password: ")
        if getpass.getpass("Again: ") != first:
            raise CardError("the passwords differ")
        password = first
    else:
        # As UTF-8, whatever the console's code page: the hash is of the password's UTF-8.
        try:
            password = stream.buffer.readline().decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            raise CardError("the password on standard input is not UTF-8") from None
    if not password:
        raise CardError("no password")
    return password


# ---------------------------------------------------------------------------------------------
# SHA-512 crypt: Ulrich Drepper, "Unix crypt using SHA-256 and SHA-512", version 0.6,
# 2016-08-31 (https://www.akkadia.org/drepper/SHA-crypt.txt), the "$6$" scheme of glibc's
# crypt(3). Python's crypt module never existed on Windows and is gone since Python 3.13.

CRYPT_ALPHABET = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
CRYPT_ROUNDS_DEFAULT = 5000
CRYPT_ROUNDS_MIN = 1000
CRYPT_ROUNDS_MAX = 999_999_999
CRYPT_SALT_MAX = 16
# The spec's order of the digest's bytes in the output, three at a time.
CRYPT_ORDER = (
    (0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4), (47, 5, 26), (6, 27, 48),
    (28, 49, 7), (50, 8, 29), (9, 30, 51), (31, 52, 10), (53, 11, 32), (12, 33, 54),
    (34, 55, 13), (56, 14, 35), (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60),
    (40, 61, 19), (62, 20, 41),
)  # fmt: skip


def _repeat(block: bytes, length: int) -> bytes:
    return (block * (length // len(block) + 1))[:length]


def sha512_crypt(key: bytes, setting: str) -> str:
    """crypt(key, setting) for a setting "$6$[rounds=N$]salt", as the spec computes it."""
    if not setting.startswith("$6$"):
        raise ValueError("not a SHA-512 crypt setting")
    rest = setting[3:]
    rounds, custom = CRYPT_ROUNDS_DEFAULT, False
    if rest.startswith("rounds="):
        number, sep, after = rest[len("rounds=") :].partition("$")
        if sep and number.isdigit():
            rounds = min(max(int(number), CRYPT_ROUNDS_MIN), CRYPT_ROUNDS_MAX)
            custom, rest = True, after
    salt = rest.split("$", 1)[0][:CRYPT_SALT_MAX].encode()

    b = hashlib.sha512(key + salt + key).digest()
    a = hashlib.sha512(key + salt + _repeat(b, len(key)))
    n = len(key)
    while n:
        a.update(b if n & 1 else key)
        n >>= 1
    c = a.digest()
    p = _repeat(hashlib.sha512(key * len(key)).digest(), len(key))
    s = _repeat(hashlib.sha512(salt * (16 + c[0])).digest(), len(salt))
    for i in range(rounds):
        h = hashlib.sha512(p if i & 1 else c)
        if i % 3:
            h.update(s)
        if i % 7:
            h.update(p)
        h.update(c if i & 1 else p)
        c = h.digest()

    out = []
    for groups, count in [(t, 4) for t in CRYPT_ORDER] + [((None, None, 63), 2)]:
        w = 0
        for index in groups:
            w = (w << 8) | (c[index] if index is not None else 0)
        for _ in range(count):
            out.append(CRYPT_ALPHABET[w & 0x3F])
            w >>= 6
    head = f"$6$rounds={rounds}$" if custom else "$6$"
    return head + salt.decode() + "$" + "".join(out)


def password_hash(password: str, rounds: int) -> str:
    salt = "".join(secrets.choice(CRYPT_ALPHABET) for _ in range(CRYPT_SALT_MAX))
    setting = f"$6$rounds={rounds}${salt}" if rounds != CRYPT_ROUNDS_DEFAULT else f"$6${salt}"
    return sha512_crypt(password.encode("utf-8"), setting)


# ---------------------------------------------------------------------------------------------
# Wi-Fi


def wpa_psk(passphrase: bytes, ssid: bytes) -> str:
    """WPA's PSK from a passphrase: PBKDF2-HMAC-SHA1, 4096 iterations, 32 bytes, the SSID as
    the salt (IEEE 802.11-2020, J.4.1), as wpa_passphrase(8) prints it."""
    if not 8 <= len(passphrase) <= 63:
        raise CardError("a WPA passphrase has 8 to 63 characters")
    return hashlib.pbkdf2_hmac("sha1", passphrase, ssid, 4096, 32).hex()


WLAN_PROFILE_NS = {"w": "http://www.microsoft.com/networking/WLAN/profile/v1"}


def psk_from_wlan_profile(xml: str) -> tuple[bytes, str | None]:
    """The SSID and the PSK of a Windows WLAN profile read with its key in plain text
    (Microsoft's WLAN_profile schema: SSIDConfig/SSID/hex, MSM/security/sharedKey). The PSK
    is None when the profile's key is still protected or the profile has no shared key."""
    root = ET.fromstring(xml)
    hex_ssid = root.findtext("w:SSIDConfig/w:SSID/w:hex", namespaces=WLAN_PROFILE_NS)
    if not hex_ssid:
        raise CardError("the Wi-Fi profile names no SSID")
    ssid = bytes.fromhex(hex_ssid)
    shared = root.find("w:MSM/w:security/w:sharedKey", WLAN_PROFILE_NS)
    if shared is None:
        return ssid, None
    if shared.findtext("w:protected", namespaces=WLAN_PROFILE_NS) != "false":
        return ssid, None
    material = shared.findtext("w:keyMaterial", namespaces=WLAN_PROFILE_NS) or ""
    kind = shared.findtext("w:keyType", namespaces=WLAN_PROFILE_NS)
    if kind == "networkKey" and HEX_PSK.fullmatch(material):
        return ssid, material.lower()
    if kind == "passPhrase":
        return ssid, wpa_psk(material.encode("utf-8"), ssid)
    return ssid, None


def windows_wifi() -> tuple[bytes, str | None]:
    """The SSID this computer is connected to, and the PSK of its saved profile, through the
    Native Wifi API (wlanapi.h), as Raspberry Pi Imager reads them (src/windows/
    winwlancredentials.cpp, v2.0.12). Windows gives a profile's key in plain text only to an
    administrator (WlanGetProfile, WLAN_PROFILE_GET_PLAINTEXT_KEY); otherwise the PSK is None."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]

    class InterfaceInfo(ctypes.Structure):  # WLAN_INTERFACE_INFO
        _fields_ = [
            ("guid", GUID),
            ("description", ctypes.c_wchar * 256),
            ("state", ctypes.c_int),
        ]

    class InterfaceList(ctypes.Structure):  # WLAN_INTERFACE_INFO_LIST
        _fields_ = [
            ("count", wintypes.DWORD),
            ("index", wintypes.DWORD),
            ("items", InterfaceInfo * 1),
        ]

    class Connection(ctypes.Structure):  # WLAN_CONNECTION_ATTRIBUTES, up to strProfileName
        _fields_ = [
            ("state", ctypes.c_int),
            ("mode", ctypes.c_int),
            ("profile", ctypes.c_wchar * 256),
        ]

    connected = 1  # wlan_interface_state_connected
    current_connection = 7  # wlan_intf_opcode_current_connection
    plaintext_key = 4  # WLAN_PROFILE_GET_PLAINTEXT_KEY

    api = ctypes.WinDLL("wlanapi.dll")
    handle = wintypes.HANDLE()
    version = wintypes.DWORD()
    if api.WlanOpenHandle(2, None, ctypes.byref(version), ctypes.byref(handle)):
        raise CardError("Windows' Wi-Fi service did not answer")
    try:
        interfaces = ctypes.POINTER(InterfaceList)()
        if api.WlanEnumInterfaces(handle, None, ctypes.byref(interfaces)):
            raise CardError("Windows lists no Wi-Fi interface")
        try:
            items = ctypes.cast(
                ctypes.addressof(interfaces.contents.items), ctypes.POINTER(InterfaceInfo)
            )
            for i in range(interfaces.contents.count):
                if items[i].state != connected:
                    continue
                guid = GUID.from_buffer_copy(items[i].guid)
                size = wintypes.DWORD()
                data = ctypes.POINTER(Connection)()
                kind = ctypes.c_int()
                if api.WlanQueryInterface(
                    handle,
                    ctypes.byref(guid),
                    current_connection,
                    None,
                    ctypes.byref(size),
                    ctypes.byref(data),
                    ctypes.byref(kind),
                ):
                    continue
                try:
                    profile = data.contents.profile
                finally:
                    api.WlanFreeMemory(data)
                xml = ctypes.c_wchar_p()
                flags = wintypes.DWORD(plaintext_key)
                access = wintypes.DWORD()
                if api.WlanGetProfile(
                    handle,
                    ctypes.byref(guid),
                    profile,
                    None,
                    ctypes.byref(xml),
                    ctypes.byref(flags),
                    ctypes.byref(access),
                ):
                    raise CardError("Windows did not give the Wi-Fi profile")
                try:
                    return psk_from_wlan_profile(xml.value)
                finally:
                    api.WlanFreeMemory(xml)
        finally:
            api.WlanFreeMemory(interfaces)
    finally:
        api.WlanCloseHandle(handle, None)
    raise CardError("this computer is on no Wi-Fi network: give wifi_ssid and wifi_psk")


def wifi(local: Local) -> tuple[bytes, str]:
    """The network's SSID and PSK: the local values, or this computer's connection."""
    if local.wifi_ssid and local.wifi_psk:
        return local.wifi_ssid.encode("utf-8"), local.wifi_psk.lower()
    if sys.platform != "win32":
        raise CardError("give wifi_ssid and wifi_psk (64 hex digits, wpa_passphrase(8))")
    ssid, psk = windows_wifi()
    if local.wifi_ssid and local.wifi_ssid.encode("utf-8") != ssid:
        raise CardError("this computer is on another network than wifi_ssid: give wifi_psk")
    if psk is None:
        raise CardError(
            "Windows gave no WPA2 key for this computer's network: give wifi_ssid and wifi_psk, "
            "or run elevated if the network has such a key"
        )
    return ssid, psk


# ---------------------------------------------------------------------------------------------
# The seed: cloud-init's NoCloud user-data and network-config


def _printable(text: str) -> str:
    if any(not ch.isprintable() and ch != "\n" for ch in text):
        raise CardError("a value holds a character YAML cannot carry unescaped")
    return text


def _yaml_scalar(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        # A JSON string is a YAML double-quoted scalar (YAML 1.2, section 7.3.1).
        return json.dumps(_printable(value), ensure_ascii=False)
    if value in ({}, []):
        return json.dumps(value)
    raise TypeError(type(value).__name__)


# The words that PyYAML, cloud-init's reader, takes for a boolean or null when they stand plain
# (its lib/yaml/resolver.py), in some letter cases: quoted in all.
YAML_WORDS = {"yes", "no", "true", "false", "on", "off", "null"}


def _yaml_key(key: str) -> str:
    plain = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key) and key.lower() not in YAML_WORDS
    return key if plain else _yaml_scalar(key)


def _yaml_lines(value, indent: int):
    pad = " " * indent
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                yield f"{pad}{_yaml_key(key)}:"
                yield from _yaml_lines(item, indent + 2)
            else:
                yield f"{pad}{_yaml_key(key)}: {_yaml_scalar(item)}"
    else:
        for item in value:
            if isinstance(item, dict) and item:
                lines = list(_yaml_lines(item, indent + 2))
                yield f"{pad}- {lines[0][indent + 2 :]}"
                yield from lines[1:]
            else:
                yield f"{pad}- {_yaml_scalar(item)}"


def to_yaml(document: dict) -> str:
    """Block-style YAML of dicts, lists, strings, integers, booleans and None."""
    return "\n".join(_yaml_lines(document, 0)) + "\n"


def write_files(config: dict) -> list[dict]:
    """cloud-init's write_files for the files card.toml lists, read from beside it."""
    entries = []
    for entry in config.get("files", []):
        content = (HERE / entry["source"]).read_text(encoding="utf-8")
        entries.append(
            {
                "path": entry["path"],
                "content": content,
                "owner": "root:root",
                "permissions": entry["permissions"],
            }
        )
    return entries


def user_data(local: Local, hashed: str, public_key: str, files: list[dict]) -> str:
    """cloud-config, as Raspberry Pi Imager writes it for a user with a password and a key
    (src/customization_generator.cpp, v2.0.12), without its first line: Imager adds
    "#cloud-config" itself (src/downloadthread.cpp)."""
    document = {
        "hostname": local.host_name,
        "manage_etc_hosts": True,
        "timezone": local.time_zone,
        # The image's default user, renamed. sudo null: no rule of cloud-init's, so sudo asks
        # for the password; the default user's groups, sudo among them, stay.
        "user": {
            "name": local.user,
            "shell": "/bin/bash",
            "lock_passwd": False,
            "passwd": hashed,
            "ssh_authorized_keys": [public_key],
            "sudo": None,
        },
        "ssh_pwauth": False,
    }
    if files:
        document["write_files"] = files
    # The first boot's network. netplan 1.2 no longer starts systemd-networkd when its
    # configuration comes after boot has begun (netplan 1.1 src/generate.c, the feature
    # "generate-just-in-time", gone in 1.2), and cloud-init 26.1 starts it only when it waits
    # for the network, which it skips for this cloud-config (cloudinit/cmd/main.py,
    # _should_wait_via_user_data). Without this the card's first boot has no network, Wi-Fi
    # or Ethernet; later boots have it (Ubuntu 26.04.1 on the Pi 5, 2026-12-25). runcmd runs
    # once, at the first boot's end; Wi-Fi's wpa_supplicant comes with networkd.
    document["runcmd"] = ["systemctl start --no-block systemd-networkd.service"]
    return to_yaml(document)


def network_config(ssid: bytes, psk: str, country: str) -> str:
    """Netplan version 2, as Raspberry Pi Imager writes it (src/customization_generator.cpp,
    v2.0.12), with the PSK in place of the passphrase: netplan writes a password of 64 hex
    digits to wpa_supplicant as a PSK (src/networkd.c, netplan 1.2)."""
    if not HEX_PSK.fullmatch(psk):
        raise CardError("the PSK is not 64 hexadecimal digits")
    try:
        name = ssid.decode("utf-8")
    except UnicodeDecodeError:
        raise CardError("the SSID is not UTF-8") from None
    document = {
        "network": {
            "version": 2,
            "ethernets": {"eth0": {"dhcp4": True, "dhcp6": True, "optional": True}},
            "wifis": {
                "wlan0": {
                    "dhcp4": True,
                    "regulatory-domain": country,
                    "access-points": {name: {"password": psk}},
                    "optional": True,
                }
            },
        }
    }
    return to_yaml(document)


CLOUD_CONFIG_HEADER = b"#cloud-config\n"


# ---------------------------------------------------------------------------------------------
# The image


def image_url(config: dict) -> str:
    image = config["image"]
    return f"{image['releases'].rstrip('/')}/{image['series']}/release/"


def newest_image(sha256sums: str, series: str, flavour: str) -> tuple[str, str]:
    """The newest point release of the series in SHA256SUMS: its file name and SHA-256."""
    pattern = re.compile(
        r"([0-9a-f]{64}) \*?(ubuntu-"
        + re.escape(series)
        + r"(?:\.(\d+))?-"
        + re.escape(flavour)
        + r"\.img\.xz)"
    )
    found = []
    for line in sha256sums.splitlines():
        m = pattern.fullmatch(line.strip())
        if m:
            found.append((int(m.group(3) or 0), m.group(2), m.group(1)))
    if not found:
        raise CardError(f"SHA256SUMS lists no {series} {flavour} image")
    _, name, digest = max(found)
    return name, digest


def _fetch(url: str, path: Path, timeout: float) -> None:
    partial = path.with_name(path.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
        partial.replace(path)
    except (OSError, http.client.HTTPException) as e:
        raise CardError(f"cannot fetch {url}: {getattr(e, 'reason', None) or e}") from None
    finally:
        with contextlib.suppress(OSError):  # gone, or held open, as by a virus scanner
            partial.unlink()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def find_gpg() -> str | None:
    found = shutil.which("gpg")
    if found:
        return found
    if sys.platform == "win32":
        # Git for Windows carries a gpg.
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parent.parent / "usr" / "bin" / "gpg.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def check_signature(config: dict, sums: Path, signature: Path, work: Path) -> None:
    """SHA256SUMS signed by the key card.toml names, checked in a keyring of its own."""
    gpg = find_gpg()
    if gpg is None:
        raise CardError("no gpg to check SHA256SUMS' signature: install Git for Windows, or GnuPG")
    image = config["image"]
    fingerprint = image["signing_key"].upper()
    home = work / "gnupg"
    home.mkdir(mode=0o700)
    key = work / "signing-key.asc"
    _fetch(image["keyserver"] + fingerprint, key, image["fetch_timeout_s"])

    def name(path: Path) -> str:
        # Relative to work, gpg's current folder: Git for Windows' gpg is an MSYS2 program,
        # which takes "C:/…" for a relative path and puts its own current folder before it.
        return os.path.relpath(path, work)

    base = [gpg, "--batch", "--no-tty", "--no-autostart", "--homedir", name(home)]
    run = {"capture_output": True, "text": True, "check": False, "cwd": work}
    subprocess.run([*base, "--import", name(key)], **run)
    result = subprocess.run(
        [*base, "--status-fd", "1", "--verify", name(signature), name(sums)], **run
    )
    # VALIDSIG has the key's whole fingerprint, and comes for a revoked or an expired key too:
    # only GOODSIG, with the fingerprint's end, says that the key is neither (GnuPG's
    # doc/DETAILS, "GOODSIG", "EXPKEYSIG" and "REVKEYSIG").
    status = [s.split() for s in result.stdout.splitlines() if s.startswith("[GNUPG:] ")]
    valid = any(s[1] == "VALIDSIG" and s[2] == fingerprint for s in status)
    good = any(s[1] == "GOODSIG" and fingerprint.endswith(s[2]) for s in status)
    if result.returncode != 0 or not valid or not good:
        raise CardError("SHA256SUMS is not signed by the key card.toml names")


def cache_dir(local: Local) -> Path:
    if local.cache:
        return local.cache
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "ai-robot" / "card"


def fetch_image(config: dict, local: Local) -> tuple[Path, str]:
    """Ubuntu's newest image of the series, in the cache, checked: its SHA-256 against
    SHA256SUMS, and SHA256SUMS' signature (ubuntu.com/tutorials/how-to-verify-ubuntu)."""
    cache = cache_dir(local)
    cache.mkdir(parents=True, exist_ok=True)
    url, timeout = image_url(config), config["image"]["fetch_timeout_s"]
    with tempfile.TemporaryDirectory(prefix=WORK_PREFIX) as tmp:
        work = Path(tmp)
        sums, sig = work / "SHA256SUMS", work / "SHA256SUMS.gpg"
        _fetch(url + "SHA256SUMS", sums, timeout)
        _fetch(url + "SHA256SUMS.gpg", sig, timeout)
        check_signature(config, sums, sig, work)
        name, digest = newest_image(
            sums.read_text(encoding="utf-8"), config["image"]["series"], config["image"]["flavour"]
        )
    path = cache / name
    if not path.is_file() or _sha256(path) != digest:
        print(f"Fetching {url}{name}", flush=True)
        _fetch(url + name, path, timeout)
        if _sha256(path) != digest:
            path.unlink()
            raise CardError(f"{name} does not match its SHA-256 in SHA256SUMS")
    return path, digest


# ---------------------------------------------------------------------------------------------
# Disks


@dataclasses.dataclass(frozen=True)
class Partition:
    number: int
    size: int
    kind: str  # the MBR type or the GPT type, as Windows gives it
    filesystem: str
    label: str
    mount: str


@dataclasses.dataclass(frozen=True)
class Disk:
    """A disk as Windows lists it. Two that are equal are the same disk, and hold the same."""

    id: str  # what the person names: its number, which another disk may have a moment later
    device: str  # what Imager writes to
    path: str  # the device's own path, which two disks never share while both are plugged in
    model: str
    serial: str  # a card reader's, not the card's; many readers of one model share one
    bus: str
    size: int
    sector: int
    signature: int  # what the partition table is marked with, 0 without one
    removable: bool  # its medium comes out, as a card does and an external drive's does not
    system: bool
    partitions: tuple[Partition, ...]


GB = 1000**3  # cards are sold in 10^9 bytes


def refusals(disk: Disk, config: dict) -> list[str]:
    """Why the disk cannot be the card: nothing, when it can."""
    limits = config["disk"]
    reasons = []
    if disk.bus.lower() not in limits["buses"]:
        reasons.append(f"on the {disk.bus or 'unknown'} bus")
    if disk.size == 0:
        reasons.append("no card in it")
    elif not limits["min_gb"] * GB <= disk.size <= limits["max_gb"] * GB:
        reasons.append(f"{disk.size / GB:.1f} GB, not {limits['min_gb']} to {limits['max_gb']} GB")
    if not disk.removable:
        reasons.append("not a removable medium, as a card is")
    if disk.system:
        reasons.append("the system's or the boot disk")
    if not disk.path:
        reasons.append("nothing to tell it by from another disk")
    return reasons


def held_paths(disk: Disk, paths: list[Path]) -> list[Path]:
    """Those of the paths that are on the disk, by the drive letters of its partitions."""
    drives = {p.mount.upper() for p in disk.partitions if p.mount}
    return [path for path in paths if PureWindowsPath(path).drive.upper() in drives]


# What takes removable media says so in Win32_DiskDrive's Capabilities, 7 being "Supports
# Removable Media" (learn.microsoft.com/windows/win32/cimwin32prov/win32-diskdrive), which has
# the disk's number as its Index. Get-Disk's properties are MSFT_Disk's. "system" is null when
# Windows does not say one of its two, which counts as the system's disk.
WINDOWS_DISKS = r"""
$ErrorActionPreference = 'Stop'
$removable = @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.Capabilities -contains 7 } |
  ForEach-Object { [int]$_.Index })
$disks = @(Get-Disk | ForEach-Object {
  $d = $_
  $parts = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | ForEach-Object {
    $v = $_ | Get-Volume -ErrorAction SilentlyContinue
    [pscustomobject]@{
      number = $_.PartitionNumber; size = $_.Size
      kind = [string]$(if ($_.MbrType) { $_.MbrType } else { $_.GptType })
      filesystem = [string]$v.FileSystem; label = [string]$v.FileSystemLabel
      mount = [string]$(
        if ($_.DriveLetter -and $_.DriveLetter -ne [char]0) { "$($_.DriveLetter):" } else { '' })
    }
  })
  [pscustomobject]@{
    number = $d.Number; model = [string]$d.FriendlyName; serial = [string]$d.SerialNumber
    path = [string]$d.Path; bus = [string]$d.BusType; size = $d.Size
    sector = $d.LogicalSectorSize; signature = $d.Signature
    removable = $removable -contains [int]$d.Number
    system = $(
      if ($null -eq $d.IsBoot -or $null -eq $d.IsSystem) { $null }
      else { $d.IsBoot -or $d.IsSystem })
    partitions = $parts
  }
})
ConvertTo-Json -InputObject $disks -Depth 4 -Compress
"""


def parse_windows_disks(text: str) -> list[Disk]:
    disks = []
    for d in json.loads(text):
        disks.append(
            Disk(
                id=str(d["number"]),
                device=rf"\\.\PhysicalDrive{d['number']}",
                path=d["path"],
                model=d["model"].strip(),
                serial=d["serial"].strip(),
                bus=d["bus"],
                size=int(d["size"] or 0),
                sector=int(d["sector"] or 512),
                signature=int(d["signature"] or 0),
                removable=d["removable"] is True,
                system=d["system"] is not False,
                partitions=tuple(
                    Partition(
                        number=int(p["number"]),
                        size=int(p["size"]),
                        kind=p["kind"],
                        filesystem=p["filesystem"],
                        label=p["label"],
                        mount=p["mount"],
                    )
                    for p in d["partitions"] or []
                ),
            )
        )
    return disks


def list_disks() -> list[Disk]:
    if sys.platform == "win32":
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_DISKS],
            capture_output=True,
            # Windows PowerShell writes to a pipe in the console's code page, the OEM one.
            encoding="oem",
            errors="replace",
            check=False,
        )
        if result.returncode != 0:
            raise CardError("Windows did not list its disks")
        return parse_windows_disks(result.stdout)
    raise CardError(f"making a card on {sys.platform} is not supported")


def describe(disk: Disk) -> str:
    parts = ", ".join(
        f"{p.number}: {p.size / GB:.2f} GB {p.filesystem or p.kind}"
        + (f" '{p.label}'" if p.label else "")
        + (f" at {p.mount}" if p.mount else "")
        for p in disk.partitions
    )
    return (
        f"{disk.id}: {disk.model} ({disk.bus}, serial {disk.serial or 'none'}), "
        f"{disk.size / GB:.2f} GB; partitions: {parts or 'none'}"
    )


# Reading a partition's own label and kind from the raw disk, which needs an administrator on
# Windows: the system shows neither for a file system it does not read, such as ext4.


ENCRYPTED = ("bitlocker", "luks")

# BitLocker's identifier, 4967d63b-2e29-4ad8-8399-f6a339e3d001 as a GUID's bytes. BitLocker To
# Go, on a FAT volume, has it where BitLocker's "-FVE-FS-" would be plain FAT32 (libyal's
# libbde, "BitLocker Drive Encryption (BDE) format").
BITLOCKER_ID = bytes.fromhex("3bd66749292ed84a8399f6a339e3d001")
# The MBR types of an extended partition, whose own partitions are in a table of its own.
EXTENDED = (0x05, 0x0F, 0x85)


def file_system(head: bytes) -> tuple[str, str] | None:
    """The file system and the label at the start of a partition, given its first 4 KiB; None
    if it is none of these. FAT: Microsoft's FAT32 File System Specification 1.03,
    BS_FilSysType and BS_VolLab; ext2/3/4: the kernel's ext4 disk layout, s_magic 0xEF53 at
    0x38 and s_volume_name at 0x78 of the superblock, 1024 bytes in; BitLocker: "-FVE-FS-"
    where a boot sector has its OEM name, or its identifier; NTFS and exFAT: their names
    there (the exFAT file system specification, FileSystemName); LUKS: "LUKS" 0xBA 0xBE at
    the start (LUKS1 On-Disk Format Specification 1.2.3, table 1; LUKS2's begins the same
    way)."""
    if head[3:11] == b"-FVE-FS-" or BITLOCKER_ID in head[:512]:
        return "bitlocker", ""
    if head[:6] == b"LUKS\xba\xbe":
        return "luks", ""
    if head[82:90] == b"FAT32   ":
        return "fat32", head[71:82].decode("ascii", "replace").strip()
    if head[54:62] in (b"FAT16   ", b"FAT12   "):
        return "fat", head[43:54].decode("ascii", "replace").strip()
    if head[3:11] in (b"NTFS    ", b"EXFAT   "):
        return head[3:11].decode("ascii").strip().lower(), ""
    if head[1024 + 0x38 : 1024 + 0x3A] == b"\x53\xef":
        name = head[1024 + 0x78 : 1024 + 0x88].split(b"\0", 1)[0]
        return "ext", name.decode("utf-8", "replace")
    return None


# Windows formats a card without a partition table as a whole, and leaves a GPT or an extended
# partition in place. Imager's Erase cleans the disk and writes an MBR with one FAT32 partition
# (src/driveformatthread.cpp and src/disk_formatter.cpp, v2.0.12).
ERASE = "if it is the right card, erase it in Raspberry Pi Imager's own window (Erase) first"


def read_labels(read, disk: Disk) -> list[tuple[int, str, str]]:
    """(partition, file system, label) of each partition of the disk, read with
    read(offset, length): an MBR disk, the one that Windows listed."""
    sector = disk.sector

    def read_all(offset: int) -> bytes:
        length = max(4096, sector)
        data = read(offset, length)
        if len(data) != length:
            raise CardError("the disk could not be read")
        return data

    mbr = read_all(0)
    # A file system that takes the whole disk ends its first sector as a partition table does.
    if mbr[510:512] != b"\x55\xaa" or file_system(mbr) is not None:
        raise CardError(f"the disk has no partition table, as a cut write leaves it: {ERASE}")
    # The number that Windows gave the disk opened it, and may be another disk's by now.
    if int.from_bytes(mbr[440:444], "little") != disk.signature:
        raise CardError("the disk is not the one that Windows listed")
    found = []
    for i in range(4):
        entry = mbr[446 + 16 * i : 462 + 16 * i]
        kind = entry[4]
        start = int.from_bytes(entry[8:12], "little")
        if kind == 0:
            continue
        if kind == 0xEE:
            raise CardError(f"the disk is GPT, whose partitions are not read: {ERASE}")
        if kind in EXTENDED:
            raise CardError(f"the disk has an extended partition, which is not read: {ERASE}")
        name, label = file_system(read_all(start * sector)) or (f"type 0x{kind:02x}", "")
        found.append((i + 1, name, label))
    if len(found) != len(disk.partitions):
        raise CardError("the disk holds other partitions than Windows listed")
    return found


def raw_reader(device: str):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    fd = os.open(device, flags)

    def read(offset: int, length: int) -> bytes:
        os.lseek(fd, offset, os.SEEK_SET)
        return os.read(fd, length)

    return fd, read


# ---------------------------------------------------------------------------------------------
# Raspberry Pi Imager


def find_imager(local: Local) -> str:
    if local.imager:
        return local.imager
    if sys.platform == "win32":
        import winreg

        roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
        paths = (
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        )
        for root in roots:
            for path in paths:
                try:
                    uninstall = winreg.OpenKey(root, path)
                except OSError:
                    continue
                with uninstall:
                    for i in range(winreg.QueryInfoKey(uninstall)[0]):
                        with winreg.OpenKey(uninstall, winreg.EnumKey(uninstall, i)) as app:
                            try:
                                name = winreg.QueryValueEx(app, "DisplayName")[0]
                                where = winreg.QueryValueEx(app, "InstallLocation")[0]
                            except OSError:
                                continue
                            exe = Path(where) / "rpi-imager.exe"
                            if name == "Raspberry Pi Imager" and exe.is_file():
                                return str(exe)
    found = shutil.which("rpi-imager")
    if found:
        return found
    raise CardError("Raspberry Pi Imager is not installed (or give imager)")


def imager_command(plan: dict, device: str) -> list[str]:
    """Imager's command line (src/cli.cpp, v2.0.12), which writes to the device. Its
    verification stays on; it does not eject, since the card is read back first. No --sha256:
    Imager compares that with the uncompressed image, and SHA256SUMS has the compressed
    one's, checked before. No --log-file: that log would hold the seed if Imager were told to
    say more (src/imagewriter.cpp, setImageCustomisation), and only its start lines now."""
    return [
        plan["imager"],
        "--cli",
        "--cloudinit-userdata",
        plan["user_data"],
        "--cloudinit-networkconfig",
        plan["network_config"],
        "--disable-eject",
        plan["image"],
        device,
    ]


# ---------------------------------------------------------------------------------------------
# Writing, as an administrator


class Log:
    def __init__(self, path: str):
        self._file = open(path, "a", encoding="utf-8")  # noqa: SIM115

    def __call__(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._file.write(f"{stamp} {message}\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


def is_admin() -> bool:
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def planned_disk(plan: dict) -> Disk:
    """The disk the person confirmed, as it was then."""
    disk = plan["disk"]
    return Disk(**{**disk, "partitions": tuple(Partition(**p) for p in disk["partitions"])})


def find_disk(plan: dict) -> Disk:
    """The disk confirmed, as it is now. Numbers change when a device is plugged in or out,
    so it is that disk only if its path, its serial number and its size are the same too."""
    confirmed = planned_disk(plan)
    disk = next((d for d in list_disks() if d.id == confirmed.id), None)
    if disk is None:
        raise CardError(f"disk {confirmed.id} is gone")
    if (disk.path, disk.serial, disk.size) != (confirmed.path, confirmed.serial, confirmed.size):
        raise CardError(f"disk {disk.id} is not the disk checked before")
    return disk


def check_disk_again(plan: dict, config: dict, log: Log) -> Disk:
    """The disk confirmed, checked again right before the write. Another card in the same
    reader has the reader's path and serial number, and maybe the same size: what is on the
    disk must be the same too."""
    disk = find_disk(plan)
    log(f"disk {describe(disk)}")
    if disk != planned_disk(plan):
        raise CardError(f"disk {disk.id} has changed since it was checked")
    reasons = refusals(disk, config)
    if reasons:
        raise CardError(f"disk {disk.id} cannot be the card: {'; '.join(reasons)}")
    fd, read = raw_reader(disk.device)
    try:
        labels = read_labels(read, disk)
    finally:
        os.close(fd)
    log("on the disk: " + ", ".join(f"{n}: {fs} {label!a}" for n, fs, label in labels))
    if any(fs in ENCRYPTED for _, fs, _ in labels):
        raise CardError(f"disk {disk.id} holds an encrypted partition")
    expected = plan["expect_labels"]
    if expected is not None and [label for _, _, label in labels] != expected:
        raise CardError(f"disk {disk.id}'s labels are not {', '.join(expected)}")
    return disk


def boot_partition(plan: dict, wait: float) -> Path:
    """The card's first partition, once the system has mounted it again after the write."""
    deadline = time.monotonic() + wait
    while True:
        disk = find_disk(plan)
        first = next((p for p in disk.partitions if p.number == 1), None)
        if first is not None and first.mount and Path(first.mount + "/").is_dir():
            return Path(first.mount + "/")
        if time.monotonic() > deadline:
            raise CardError("the card's boot partition was not mounted after the write")
        time.sleep(1)


def read_back(root: Path, plan: dict, log: Log) -> None:
    """The seed as Imager wrote it, compared by SHA-256 with what was rendered, and the
    kernel's command line where Ubuntu's boot reads it (os_prefix=current/ in config.txt)."""
    expected = {
        "user-data": CLOUD_CONFIG_HEADER + Path(plan["user_data"]).read_bytes(),
        "network-config": Path(plan["network_config"]).read_bytes(),
    }
    for name, content in expected.items():
        try:
            same = (
                hashlib.sha256((root / name).read_bytes()).digest()
                == hashlib.sha256(content).digest()
            )
        except OSError:
            raise CardError(f"{name} is not on the card") from None
        if not same:
            raise CardError(f"{name} on the card differs from the one rendered")
        log(f"{name}: as rendered")
    for name in ("meta-data", "current/cmdline.txt"):
        if not (root / name).is_file():
            raise CardError(f"{name} is not on the card")
        log(f"{name}: present")


def eject_windows(volume: str, wait: float, log: Log) -> None:
    """Ejects the card as Explorer does: lock and dismount the volume, allow removal, eject
    the media (winioctl.h; Microsoft's "How to eject removable media", KB 165721). It waits
    that many seconds for what has the volume open, such as a virus scanner, to close it."""
    import ctypes
    from ctypes import wintypes

    def ctl_code(device: int, function: int, access: int) -> int:
        return (device << 16) | (access << 14) | (function << 2)  # METHOD_BUFFERED is 0

    file_system, mass_storage, read_access = 0x09, 0x2D, 0x01
    lock = ctl_code(file_system, 6, 0)  # FSCTL_LOCK_VOLUME
    dismount = ctl_code(file_system, 8, 0)  # FSCTL_DISMOUNT_VOLUME
    removal = ctl_code(mass_storage, 0x0201, read_access)  # IOCTL_STORAGE_MEDIA_REMOVAL
    eject = ctl_code(mass_storage, 0x0202, read_access)  # IOCTL_STORAGE_EJECT_MEDIA

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    generic_rw, share_rw, open_existing = 0xC0000000, 0x3, 3
    handle = kernel.CreateFileW(
        rf"\\.\{volume.rstrip(':')}:", generic_rw, share_rw, None, open_existing, 0, None
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        raise CardError(f"cannot open {volume} to eject it")
    returned = wintypes.DWORD()

    def control(code: int, data: bytes = b"") -> bool:
        buffer = ctypes.create_string_buffer(data, len(data)) if data else None
        return bool(
            kernel.DeviceIoControl(
                wintypes.HANDLE(handle),
                code,
                buffer,
                len(data),
                None,
                0,
                ctypes.byref(returned),
                None,
            )
        )

    try:
        deadline = time.monotonic() + wait
        while not control(lock):
            if time.monotonic() > deadline:
                raise CardError(f"{volume} is in use: close what has it open, then eject it")
            time.sleep(0.5)
        if not control(dismount):
            raise CardError(f"{volume} did not dismount")
        control(removal, b"\x00")  # PREVENT_MEDIA_REMOVAL { FALSE }
        if not control(eject):
            raise CardError(f"{volume} did not eject")
        log(f"{volume} ejected")
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def write_card(plan: dict, config: dict) -> int:
    """The administrator's part: checks the disk again, writes it with Imager, reads the seed
    back and ejects the card. Everything goes to the plan's log."""
    log = Log(plan["log"])
    try:
        start = time.monotonic()
        disk = check_disk_again(plan, config, log)
        log(f"writing {Path(plan['image']).name} to {disk.device} with Raspberry Pi Imager")
        result = subprocess.run(
            imager_command(plan, disk.device),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        log(f"Imager ended with status {result.returncode} after {time.monotonic() - start:.0f} s")
        if result.returncode != 0:
            # Imager's CLI writes its error to a console that it opens itself, not to a pipe
            # (src/windows/platformquirks_windows.cpp, v2.0.12).
            raise CardError(
                "Imager failed. To see why, write the same image from its own window "
                f"(Use custom): {plan['image']}"
            )
        root = boot_partition(plan, config["flash"]["mount_wait_s"])
        read_back(root, plan, log)
        log("the card is written and checked: ejecting it")
        eject_windows(str(root)[:2], config["flash"]["eject_wait_s"], log)
        log(f"done in {time.monotonic() - start:.0f} s: the card is ready")
        return 0
    except CardError as e:
        log(f"stopped: {e}")
        return 1
    except Exception as e:  # said in the log, which the person reads
        log(f"stopped: {type(e).__name__}: {e}")
        return 1
    finally:
        log.close()


def run_elevated(arguments: list[str], log: Path) -> int:
    """This script again, as an administrator (ShellExecuteExW with "runas", shellapi.h),
    showing its log while it runs. A declined prompt is an answer: it is not asked again."""
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):  # SHELLEXECUTEINFOW
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    no_close_process, no_async = 0x40, 0x100  # SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC
    show_minimised = 7  # SW_SHOWMINNOACTIVE
    cancelled = 1223  # ERROR_CANCELLED
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = no_close_process | no_async
    info.lpVerb = "runas"
    info.lpFile = sys.executable
    info.lpParameters = subprocess.list2cmdline([str(Path(__file__).resolve()), *arguments])
    info.lpDirectory = str(HERE)
    info.nShow = show_minimised
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.get_last_error() == cancelled:
            raise CardError("the administrator's prompt was declined: nothing was written")
        raise CardError("Windows did not start the write as an administrator")
    unknown = f"Windows does not say how the write ended: read {log}"
    if not info.hProcess:
        raise CardError(unknown)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ended, still_running = 0, 0x102  # WAIT_OBJECT_0, WAIT_TIMEOUT
    shown = 0
    try:
        waited = still_running
        while waited == still_running:
            # Ctrl-C stops this process only, not the administrator's, which still needs the
            # seed that this one deletes once it ends.
            try:
                waited = kernel.WaitForSingleObject(wintypes.HANDLE(info.hProcess), 1000)
                shown = _show_log(log, shown)
            except KeyboardInterrupt:
                print("The write goes on as an administrator: waiting for it to end.", flush=True)
        code = wintypes.DWORD()
        if waited != ended or not kernel.GetExitCodeProcess(
            wintypes.HANDLE(info.hProcess), ctypes.byref(code)
        ):
            raise CardError(unknown)
        return code.value
    finally:
        kernel.CloseHandle(wintypes.HANDLE(info.hProcess))


def _show_log(log: Path, shown: int) -> int:
    try:
        text = log.read_text(encoding="utf-8")
    except OSError:
        return shown
    print(text[shown:], end="", flush=True)
    return len(text)


# ---------------------------------------------------------------------------------------------
# Commands


def render(config: dict, local: Local, out: Path, password: str) -> tuple[Path, Path]:
    """Writes user-data and network-config into out, a folder of the person's own."""
    hashed = password_hash(password, config["password"]["rounds"])
    public_key = read_public_key(local.ssh_public_key)
    ssid, psk = wifi(local)
    out.mkdir(parents=True, exist_ok=True)
    ud, nc = out / "user-data", out / "network-config"
    for path, text in (
        (ud, user_data(local, hashed, public_key, write_files(config))),
        (nc, network_config(ssid, psk, local.country)),
    ):
        # A new file, since one that is there keeps its mode, which others may read.
        path.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
    return ud, nc


# The folders of one run in the temporary folder: tempfile adds eight of these characters to the
# prefix (its _RandomNameSequence).
WORK_PREFIX = "ai-robot-card-"
WORK_NAME = re.compile(re.escape(WORK_PREFIX) + "[a-z0-9_]{8}")


def _wipe(folder: Path) -> None:
    inside = folder.resolve()
    with contextlib.suppress(OSError):  # the walk's own, which Python 3.11 raises
        for path in folder.rglob("*"):
            with contextlib.suppress(OSError):
                # Never what a link leads to, nor a file that has a name elsewhere too.
                alone = path.stat().st_nlink == 1
                if path.is_file() and alone and path.resolve().is_relative_to(inside):
                    path.write_bytes(b"\0" * path.stat().st_size)
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        print(
            f"card.py: delete {folder}, which could not be deleted: it may hold the password's "
            "hash and the Wi-Fi's key",
            file=sys.stderr,
        )


def delete_leftovers(config: dict) -> None:
    """Deletes what a run that was cut short, by a closed window or a power cut, left in the
    temporary folder: the seed may be there. Only a folder of this user's with the whole name
    of a run's, no link, and too old for a run that still goes on."""
    temp = Path(tempfile.gettempdir()).resolve()
    user = getattr(os, "getuid", lambda: 0)()  # Windows gives every file the owner 0
    before = time.time() - config["flash"]["leftovers_h"] * 3600
    for folder in temp.glob(WORK_PREFIX + "*"):
        try:
            found = folder.lstat()
            if not WORK_NAME.fullmatch(folder.name) or not folder.is_dir():
                continue
            if folder.resolve() != folder or found.st_uid != user or found.st_mtime > before:
                continue
        except OSError:
            continue
        _wipe(folder)
        if not folder.exists():
            print(f"Deleted {folder}, left by a run that was cut short.", flush=True)


def command_disks(config: dict) -> int:
    for disk in list_disks():
        reasons = refusals(disk, config)
        print(describe(disk))
        print("   can be the card" if not reasons else f"   not the card: {'; '.join(reasons)}")
    return 0


def confirm(disk: Disk, expect_labels: list[str] | None, stream=None) -> None:
    """The person's word that this is the disk to erase. On a terminal it is asked, as
    cryptsetup's luksFormat asks it. A script has said what the disk holds instead: its
    labels, which are read from the disk before the write."""
    stream = stream or sys.stdin
    print(f"Everything on this disk will be erased:\n  {describe(disk)}", flush=True)
    if stream.isatty():
        print("Are you sure? (Type 'yes' in capital letters): ", end="", flush=True)
        if stream.readline().strip() != "YES":
            raise CardError("not confirmed: nothing was written")
    elif expect_labels is None:
        raise CardError("no terminal to confirm the disk on: give --expect-labels")


def command_flash(config: dict, local: Local, args) -> int:
    disk = next((d for d in list_disks() if d.id == args.disk), None)
    if disk is None:
        raise CardError(f"there is no disk {args.disk}: see card.py disks")
    imager = find_imager(local)
    cache = cache_dir(local)
    reasons = refusals(disk, config)
    needed = [HERE, cache, tempfile.gettempdir(), imager, sys.executable]
    reasons += [
        f"it holds {path}, which the write needs"
        for path in held_paths(disk, [Path(p).resolve() for p in needed])
    ]
    if reasons:
        raise CardError(f"disk {disk.id} cannot be the card: {'; '.join(reasons)}")
    expect_labels = None if args.expect_labels is None else args.expect_labels.split(",")
    confirm(disk, expect_labels)
    password = read_password()
    image, digest = fetch_image(config, local)
    print(f"Image: {image.name}, SHA-256 {digest}")
    log = cache / time.strftime("flash-%Y%m%d-%H%M%S.log")
    work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX))
    try:
        ud, nc = render(config, local, work / "seed", password)
        del password
        plan = {
            "disk": dataclasses.asdict(disk),
            "image": str(image),
            "imager": imager,
            "user_data": str(ud),
            "network_config": str(nc),
            "log": str(log),
            "expect_labels": expect_labels,
        }
        plan_path = work / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        print(f"Log: {log}", flush=True)
        if is_admin():
            code = write_card(plan, config)
            _show_log(log, 0)
        else:
            code = run_elevated(["_write", str(plan_path)], log)
        if code != 0:
            raise CardError(f"the card is not ready: {log} says why")
        return 0
    finally:
        _wipe(work)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The robot's Pi's card (tools/pi/README.md).")
    parser.add_argument("--local", default=str(LOCAL), help="the local values' file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("disks", help="the disks the card could be")
    sub.add_parser("image", help="fetch Ubuntu's image and check it")
    rend = sub.add_parser("render", help="write the seed into a folder; password on stdin")
    rend.add_argument("out")
    flash = sub.add_parser("flash", help="make the card on the disk named; password on stdin")
    flash.add_argument("disk")
    flash.add_argument(
        "--expect-labels",
        metavar="LABEL,LABEL",
        help="refuse unless the disk's partitions have these labels",
    )
    write = sub.add_parser("_write")
    write.add_argument("plan")
    args = parser.parse_args(argv)
    try:
        config = load_config()
        if args.command == "_write":
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
            return write_card(plan, config)
        try:
            delete_leftovers(config)
        except OSError as e:  # tidying never stops the command asked for
            print(f"card.py: what an earlier run left was not looked for: {e}", file=sys.stderr)
        if args.command == "disks":
            return command_disks(config)
        local = load_local(Path(args.local), dict(os.environ))
        if args.command == "image":
            path, digest = fetch_image(config, local)
            print(f"{path}\nSHA-256 {digest}")
            return 0
        if args.command == "render":
            ud, nc = render(config, local, Path(args.out), read_password())
            print(f"{ud}\n{nc}")
            return 0
        return command_flash(config, local, args)
    except CardError as e:
        print(f"card.py: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # A disk's label may hold what the console's code page does not.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
