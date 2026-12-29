# 0040 — The robot's Wi-Fi profiles have UUIDs of its own, and are kept only once they work

- **Status:** Proposed
- **Date:** 2026-12-26
- **Amends:** [ADR-0023](0023-factory-reset.md): how the `files` adapter finds the Wi-Fi profiles that set-up made (decision 6)

## Context

The `files` reset forgets the Wi-Fi networks that set-up joined. It finds their NetworkManager profiles by a mark that set-up puts in each one's `user.data` ([ADR-0023](0023-factory-reset.md), decision 6). A network and its password can then outlive the reset (NetworkManager 1.54.3-2ubuntu3.2 and netplan 1.2-1ubuntu5.1, Ubuntu 26.04's, read and tried 2026-12-26):

- **Ubuntu drops the mark.** Its NetworkManager keeps each profile as netplan's YAML, and netplan writes the key `ai-robot.setup` of the setting `user` back as the key `setup` of a setting `user.ai-robot` (`write_fallback_key_value`, `src/nm.c`). The reset there forgot no network.
- **NetworkManager may refuse the robot its own profile.** `GetSettings` answers `PermissionDenied` for a profile that another user keeps private, and also when the bus does not say within two seconds who asks (`_bus_get_unix_user`, `nm-dbus-manager.c`). The robot cannot tell the two apart, and passes over the profile.
- **A profile may come after the reset has looked.** NetworkManager adds the profile that it was asked for even when who asked has gone (`_add_and_activate_auth_done`, `nm-manager.c`), as when the reset ends the session of an app that joins a network.

## Decision

1. **The robot's profiles have UUIDs of its own:** 256 of them, UUIDv5 (RFC 9562, 5.5) of `wifi-0` to `wifi-255` in a namespace of the robot's, in `adapters/networkmanager/profiles.py`. A new profile takes the first that no profile has. They never change, and never become fewer, or a profile that an earlier release made would stay after a reset. A robot whose 256 are taken joins no new network, and its log says so.
2. **The reset asks for each of them** (`GetConnectionByUuid`), and deletes the profiles there are. It reads no other profile for that. That no profile has a UUID is an answer of its own, `InvalidConnection`, which NetworkManager gives before it looks at who asks (`impl_settings_get_connection_by_uuid`, `nm-settings.c`). Any other failure, `PermissionDenied` included, fails the reset, which goes on at the next start, as ADR-0023 has it.
3. **A new profile is in NetworkManager's memory only, until the robot is on its network** (`AddAndActivateConnection2` with `persist` = `volatile`, then `Save`). Until then it goes with its activation, and with NetworkManager.
4. **A join that did not end does not count.** When one fails or is cut short, the robot waits for the profile that it asked for, and deletes it, within `undo_timeout`. A robot that died as it joined does so at its next start, when its device is on a profile of its own that is in memory only.
5. **Profiles made before this:** the reset still forgets those whose mark stayed. Where netplan dropped it, nothing tells them from a person's own: `nmcli connection delete` forgets them. Only development machines have any.

## Alternatives considered

| Alternative | Why not |
|---|---|
| The profiles' UUIDs, kept in the robot's state | The record can be lost or damaged, and a profile whose record never landed would stay. It is one more save to hold against the erase. UUIDs that never change need no record. |
| A mark that netplan keeps | Every key of `user.data` holds a dot (nm-settings-dbus(5)), and netplan splits each at its last one. A mark also needs every profile's settings, which NetworkManager may refuse. |
| The profile's name | People and other programs choose names too, and it needs every profile's settings. |
| Ask again after `PermissionDenied` | Another user's private profile always answers it: the reset would never end, or would pass over the robot's own after a bound. |
| Forget every Wi-Fi profile | Some are not the robot's (ADR-0023). |
| Keep the profile on the disk from the start, and delete it when the join fails | One added after the reset has looked would stay, with its password. |

Prior art: cloud-init gives its NetworkManager profiles UUIDv5 in a fixed namespace (`CI_NM_UUID`, `cloudinit/net/network_manager.py`, 25.3), as nmstate does those that it generates (`uuid_from_name_and_type`, 2.2.52). iwd writes a network's settings once they work (`network_sync_settings`, `src/network.c`, 3.10).

## Consequences

- Positive:
  - The reset finds every network set-up joined, on any distribution, and never takes a refusal for none.
  - A password that does not work is never on the disk.
- Negative / accepted trade-offs:
  - Every robot has the same UUIDs. What NetworkManager derives from a profile's UUID, a MAC address, a DHCP identifier or an IPv6 address, also takes the host's own key (`nm_utils_host_id_get`, `nm-core-utils.c` and `nm-device.c`), so two robots on one network still differ.
  - What NetworkManager keeps under a profile's UUID outlives its profile. Its DHCP client saves the address that it was given in `/var/lib/NetworkManager/internal-<uuid>-<iface>.lease` (`nm_dhcp_utils_get_leasefile_path` and `lease_save`, `nm-dhcp-nettools.c`), which `Delete` leaves, and asks for that address again when its profile next joins, in INIT-REBOOT. The next owner's first network thus asks for the last owner's address: one private address of the last owner's network is sent on the new one, and n-dhcp4 waits up to 2 s for an answer (`ns_reinit`, `n-dhcp4-c-probe.c`) before it starts over with a DISCOVER, which still names that address: well within a join's time.
  - A reset asks 256 questions: 60 ms on a computer with 4 cores, not measured on the Pi.
- Follow-up, for the image ([ADR-0014](0014-updates.md), [ADR-0025](0025-power-loss.md), decision 5): NetworkManager's connections, which the data partition holds, are on Ubuntu netplan's files, `/etc/netplan/90-NM-<uuid>.yaml`, root's and mode 0600, with their passwords. That folder is thus among those of `/etc` that persist, and the image's reset wipes it with the partition. The profiles are the system's: NetworkManager keeps no record of who made one. The image decides too whether its reset wipes `/var/lib/NetworkManager`, with the DHCP leases kept under the robot's UUIDs.

## References

- NetworkManager's [D-Bus API](https://networkmanager.dev/docs/api/latest/spec.html): `AddAndActivateConnection2` and its `persist`, `GetConnectionByUuid`, and `Save`, `Delete` and `Flags` of a connection; [nm-settings-dbus(5)](https://networkmanager.dev/docs/api/latest/nm-settings-dbus.html), `user.data`.
- Ubuntu 26.04's source packages, with their patches: [network-manager 1.54.3-2ubuntu3.2](http://archive.ubuntu.com/ubuntu/pool/main/n/network-manager/), [netplan.io 1.2-1ubuntu5.1](http://archive.ubuntu.com/ubuntu/pool/main/n/netplan.io/) and [iwd 3.10](http://archive.ubuntu.com/ubuntu/pool/universe/i/iwd/).
- [RFC 9562](https://www.rfc-editor.org/rfc/rfc9562), 5.5, UUID version 5.
- [cloud-init 25.3](https://github.com/canonical/cloud-init/blob/25.3/cloudinit/net/network_manager.py) and [nmstate 2.2.52](https://github.com/nmstate/nmstate/blob/v2.2.52/rust/src/lib/nm/settings/connection.rs).
- NetworkManager 1.54.0: [`nm-dhcp-utils.c`](https://github.com/NetworkManager/NetworkManager/blob/1.54.0/src/core/dhcp/nm-dhcp-utils.c), [`nm-dhcp-nettools.c`](https://github.com/NetworkManager/NetworkManager/blob/1.54.0/src/core/dhcp/nm-dhcp-nettools.c) and [`n-dhcp4-c-probe.c`](https://github.com/NetworkManager/NetworkManager/blob/1.54.0/src/n-dhcp4/src/n-dhcp4-c-probe.c), read 2026-12-29 (the review of #114, finding 2).
- All others read 2026-12-26.
