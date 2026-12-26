# SPDX-License-Identifier: MIT
"""The connection profiles NetworkManager keeps, and those the robot made: set-up gives
each profile it makes one of the UUIDs that are the robot's own, so that the factory reset
finds those, and no other, by asking for each
(docs/decisions/0040-the-robots-own-wi-fi-profiles.md).

Nothing else tells the robot's profiles for sure. A mark in a profile needs every
profile's settings, which NetworkManager may refuse (``PRIVATE``), and Ubuntu's drops the
one the robot made until 2026-12-26 (``MARK``): it keeps each profile as netplan's YAML,
and netplan writes the key ``ai-robot.setup`` of ``user`` back as the key ``setup`` of
another setting, ``user.ai-robot`` (``write_fallback_key_value`` in netplan's src/nm.c;
NetworkManager 1.54.3-2ubuntu3.2 with netplan 1.2-1ubuntu5.1, tried 2026-12-26). The UUID
stays: netplan keeps it by name.
"""

from __future__ import annotations

import uuid

from dbus_fast import Variant
from dbus_fast.aio import MessageBus

from ai_robot.adapters.dbus import CallError, call, gone, owner_of

# NetworkManager's D-Bus API (networkmanager.dev/docs/api/latest/).
NM = "org.freedesktop.NetworkManager"
SETTINGS_PATH = "/org/freedesktop/NetworkManager/Settings"
SETTINGS = f"{NM}.Settings"
CONNECTION = f"{NM}.Settings.Connection"
# A profile another user keeps to themselves: ListConnections lists every profile, and
# GetSettings refuses a caller outside a profile's connection.permissions with this
# (impl_settings_list_connections in nm-settings.c, auth_start in
# nm-settings-connection.c, NM_SETTINGS_ERROR in nm-errors.c; NetworkManager 1.54.0, read
# 2026-11-21). It answers the same when the bus does not tell it the caller's user within
# two seconds (_bus_get_unix_user in nm-dbus-manager.c), which the robot cannot tell apart.
PRIVATE = f"{SETTINGS}.PermissionDenied"
# No profile has the UUID that GetConnectionByUuid was given: NetworkManager looks for it
# before it looks at who asks, so a UUID that it answers otherwise is a profile's, even one
# it refuses (impl_settings_get_connection_by_uuid in nm-settings.c, 1.54.3, read
# 2026-12-26). It answers calls only once it has read its profiles (main.c).
NO_PROFILE = f"{SETTINGS}.InvalidConnection"

# The UUIDs of the robot's own profiles: from names in a namespace of the robot's own (RFC
# 9562, 5.5), as cloud-init gives its own (CI_NM_UUID, cloudinit/net/network_manager.py,
# 25.3). Never changed, nor made fewer: a profile that an earlier release made would stay
# after a reset. 256 is more than the networks a robot keeps at once.
NAMESPACE = uuid.UUID("bb5c015d-d9fe-44e3-88e4-4bd13e84cc1f")
OWN = tuple(str(uuid.uuid5(NAMESPACE, f"wifi-{number}")) for number in range(256))

# The mark of the profiles set-up made before they had these UUIDs, in user.data
# (nm-settings-dbus(5)).
MARK = "ai-robot.setup"
MADE = "joined"

Profile = dict[str, dict[str, Variant]]  # a profile's settings, by setting name


def marked(profile: Profile) -> bool:
    """Whether the robot made ``profile`` before its profiles had UUIDs of their own."""
    data = profile.get("user", {}).get("data")
    return data is not None and data.value.get(MARK) == MADE


async def find(bus: MessageBus, nm: str, own: str) -> str | None:
    """The path of the profile whose UUID is ``own`` in the NetworkManager ``nm``, a unique
    name; ``None`` if there is none. ``CallError`` for any other answer: one that ``nm``
    refuses to show is there all the same."""
    try:
        (path,) = await call(bus, nm, SETTINGS_PATH, SETTINGS, "GetConnectionByUuid", "s", [own])
    except CallError as error:
        if error.name == NO_PROFILE:
            return None
        raise
    return str(path)


async def free(bus: MessageBus, nm: str) -> str | None:
    """One of the robot's UUIDs that no profile of ``nm`` has; ``None`` if each has one."""
    for own in OWN:
        try:
            if await find(bus, nm, own) is None:
                return own
        except CallError as error:
            if error.name != PRIVATE:
                raise
    return None


async def listed(bus: MessageBus, nm: str) -> list[tuple[str, Profile]]:
    """Every profile the NetworkManager ``nm`` keeps that the robot may read, with its
    settings (secrets left out). ``nm`` is a unique name: a profile's path means nothing
    to another NetworkManager, which numbers the profiles anew as it starts. It passes
    over a profile deleted as it lists, and one another user keeps private;
    ``ConnectionError`` for any other failure, such as ``nm`` that stops, so that a part
    of the profiles is never taken for all of them."""
    (paths,) = await call(bus, nm, SETTINGS_PATH, SETTINGS, "ListConnections")
    found = []
    for path in paths:
        try:
            (settings,) = await call(bus, nm, path, CONNECTION, "GetSettings")
        except CallError as error:
            if gone(error) or error.name == PRIVATE:
                continue
            raise
        found.append((path, settings))
    return found


async def forget_made(bus: MessageBus) -> int:
    """Delete each profile the robot made; how many. Each call goes to the NetworkManager
    that ran as it began, so that a path never reaches another. ``ConnectionError`` if
    NetworkManager does not run, or stops, or a profile cannot be deleted, or may be there
    all the same."""
    nm = await owner_of(bus, NM)
    forgotten = 0
    for own in OWN:
        path = await find(bus, nm, own)
        if path is None:
            continue
        try:
            await call(bus, nm, path, CONNECTION, "Delete")
        except CallError:  # NetworkManager, or a join that ended, may have deleted it first
            if await find(bus, nm, own) is not None:
                raise
        forgotten += 1
    for path, profile in await listed(bus, nm):  # those made before, where the mark stayed
        if marked(profile):
            await call(bus, nm, path, CONNECTION, "Delete")
            forgotten += 1
    return forgotten


def ssid_of(profile: Profile) -> bytes | None:
    """The network name of a Wi-Fi profile, as bytes; ``None`` for another kind."""
    wireless = profile.get("802-11-wireless")
    if wireless and "ssid" in wireless:
        return bytes(wireless["ssid"].value)
    return None
