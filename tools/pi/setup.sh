#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# What Ubuntu needs on a new card before the robot's own set-up: cloud-init off and its seed
# gone, the packages the robot uses, avahi's settings, polkit's rule, the kiosk's snaps, and
# NetworkManager in charge of the network. It runs as the robot's user, after the card's
# first boot, and never asks for root. How to use it: tools/pi/README.md.

set -euo pipefail

SETUP=$(cd "$(dirname "${BASH_SOURCE[0]}")/setup" && pwd)
readonly SETUP
# The tree whose files check reads: the machine's own, or a copy in the tests.
readonly ROOT=${AI_ROBOT_SETUP_ROOT:-}

# The seed Raspberry Pi Imager wrote for cloud-init (tools/pi/card.py). It holds the
# Wi-Fi's key and the password's hash, and goes once cloud-init is off: cloud-init runs at
# no boot while its file exists (cloud-init 26.1, "How to disable cloud-init").
readonly -a SEED=(/boot/firmware/user-data /boot/firmware/network-config /boot/firmware/meta-data)
readonly CLOUD_INIT_OFF=/etc/cloud/cloud-init.disabled
readonly SOURCES=/etc/apt/sources.list.d/ubuntu.sources
# Seconds apt waits for dpkg's lock, which unattended-upgrades holds on a card's first
# morning (apt-get(8): DPkg::Lock::Timeout).
readonly LOCK_TIMEOUT=1800
readonly -a PACKAGES=(
    avahi-daemon            # the robot's name on the network, <host name>.local
    network-manager         # Wi-Fi for set-up: [ports.network] of the pi profile
    python3-venv            # the robot's venv (software/README.md)
    g++                     # the robot's C++ extension (software/README.md)
    libportaudio2           # the microphones and the speaker
    pipewire pipewire-pulse pipewire-alsa wireplumber # sound and its echo canceller (audio.sh)
    devscripts dpkg-dev fakeroot # the patched BlueZ's build (patched-bluez.sh)
)
# Avahi renames the robot <host name>-2.local after a link event, unless it publishes no
# address of one family over the other (docs/devlog/2026-11.md, 2026-11-02; avahi#982).
readonly AVAHI_CONF=/etc/avahi/avahi-daemon.conf
readonly -a AVAHI_SETTINGS=(publish-aaaa-on-ipv4=no publish-a-on-ipv6=no)
readonly RULE=etc/polkit-1/rules.d/50-ai-robot.rules
readonly -a SNAPS=(ubuntu-frame chromium)
# A file in /run/netplan stands in for the one of its name in /etc/netplan, and is gone at
# the next boot (netplan-generate(8), 1.2).
readonly RENDERER=netplan/01-network-manager-all.yaml
readonly TRIAL_MINUTES=5
readonly UNDO=ai-robot-network-undo

usage() {
    cat >&2 <<END
Usage, as the robot's user, after the card's first boot:
  ${0##*/} install DIR
      Write the files Ubuntu needs for the robot into DIR, a new or empty folder, laid out
      as they go on this machine. Then print the root commands that set Ubuntu up.
  ${0##*/} check
      Say whether this machine is as install sets it up.

Exit status: 0 done or as set up, 1 something to do (the messages say what), 2 usage.
END
    exit 2
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

install_ubuntu() {
    local dir=$1 user status=0
    user=$(id -un)
    [[ $user =~ ^[a-z][-a-z0-9_]*$ ]] || fail "the user's name holds a character polkit's rule cannot take"
    # Status 2 is a recoverable error, such as the first boot's apt update while the clock
    # was behind: cloud-init has finished all the same (cloud-init status --help).
    cloud-init status --wait >/dev/null || status=$?
    [[ $status -eq 0 || $status -eq 2 ]] || fail "cloud-init ended with status $status: see cloud-init status --long"

    if [[ -e $dir ]]; then
        [[ -d $dir && -z $(ls -A "$dir") ]] || fail "$dir is not an empty folder"
    fi
    mkdir -p "$dir/$(dirname "$RULE")" "$dir/etc/$(dirname "$RENDERER")"
    dir=$(cd "$dir" && pwd)
    [[ $dir =~ ^[A-Za-z0-9._/-]+$ ]] || fail "the folder's path holds a character the root commands cannot take"
    sed "s/@USER@/$user/g" "$SETUP/${RULE##*/}" >"$dir/$RULE"
    cp "$SETUP/${RENDERER##*/}" "$dir/etc/$RENDERER"

    local setting settings=""
    as_root() { printf '  %s\n' "$*"; }
    # In a unit of its own, a command goes on when the SSH session ends.
    in_unit() { as_root "systemd-run --collect --wait --unit=ai-robot-setup $*"; }
    apt_get() {
        in_unit "--setenv=DEBIAN_FRONTEND=noninteractive apt-get -y" \
            "-o DPkg::Lock::Timeout=$LOCK_TIMEOUT -o Dpkg::Options::=--force-confold $*"
    }

    printf 'Wrote the files for %s to %s.\n' "$user" "$dir"
    printf 'To set Ubuntu up, as root, each command once the one before it has worked:\n'
    # Off before the seed goes: without its seed and still on, cloud-init would take the next
    # boot for a new machine's.
    as_root "touch $CLOUD_INIT_OFF"
    as_root "rm -f ${SEED[*]}"
    # apt-get build-dep needs the sources' deb-src (tools/pi/README.md, "Build it").
    as_root "sed -i 's/^Types: deb\$/Types: deb deb-src/' $SOURCES"
    apt_get update
    apt_get full-upgrade
    # The rule that keeps NetworkManager off networkd's Wi-Fi counts from the interface's next
    # event (netplan 1.2, src/nm.c), and Ubuntu starts NetworkManager as it installs it: this is
    # that event, as netplan apply sends it (netplan_cli/cli/commands/apply.py).
    as_root "udevadm trigger --action=move --subsystem-match=net --settle"
    apt_get install "${PACKAGES[@]}"
    apt_get build-dep bluez
    for setting in "${AVAHI_SETTINGS[@]}"; do
        settings+="${settings:+; }s/^#?${setting%%=*}=.*/$setting/"
    done
    as_root "sed -i -E '$settings' $AVAHI_CONF"
    as_root "systemctl restart avahi-daemon.service"
    as_root "install -D -m 0644 $dir/$RULE /$RULE"
    as_root "snap install ${SNAPS[*]}"

    printf 'Then hand the network to NetworkManager, on trial. If it is gone, it comes back as\n'
    printf 'it was after %s minutes, or when the Pi starts again. As root:\n' "$TRIAL_MINUTES"
    as_root "install -D -m 0600 $dir/etc/$RENDERER /run/$RENDERER"
    as_root "systemd-run --collect --unit=$UNDO --on-active=${TRIAL_MINUTES}min" \
        "sh -c 'rm -f /run/$RENDERER && netplan apply'"
    as_root "systemd-run --collect --unit=ai-robot-network netplan apply"
    printf 'Log in again within those minutes, maybe at another address, and keep it, as root:\n'
    as_root "systemctl stop $UNDO.timer"
    as_root "install -D -m 0600 $dir/etc/$RENDERER /etc/$RENDERER"
    as_root "systemctl reboot"
    printf 'Then check it: %s check\n' "$0"
}

check_ubuntu() {
    local problems=0 name setting action missing
    problem() {
        printf '%s\n' "$*" >&2
        problems=$((problems + 1))
    }
    [[ -e $ROOT$CLOUD_INIT_OFF ]] || problem "cloud-init still runs at boot: there is no $CLOUD_INIT_OFF"
    for name in "${SEED[@]}"; do
        [[ ! -e $ROOT$name ]] || problem "$name is still there: the seed holds the Wi-Fi's key and the password's hash"
    done

    for name in "${PACKAGES[@]}"; do
        [[ $(dpkg-query -W -f='${db:Status-Status}' "$name" 2>/dev/null) == installed ]] ||
            problem "the package $name is not installed"
    done
    # Of every stanza: the second one's are the security updates.
    if awk '/^Types:/ { n++; if (!/ deb-src( |$)/) lacks = 1 } END { exit lacks || !n }' "$ROOT$SOURCES" 2>/dev/null; then
        # A simulation needs no root, and names what it would install (apt-get(8), -s).
        if missing=$(apt-get --simulate build-dep bluez 2>/dev/null | awk '$1 == "Inst" { printf " %s", $2 }'); then
            [[ -z $missing ]] || problem "build dependencies of bluez are not installed:$missing"
        else
            problem "apt cannot say what bluez's build depends on: apt-get --simulate build-dep bluez"
        fi
    else
        problem "$SOURCES does not offer every source: bluez's newest cannot be built"
    fi
    # Each by itself: of several, snap list passes over the missing ones (snapd 2.78, cmd_list.go).
    for name in "${SNAPS[@]}"; do
        snap list "$name" >/dev/null 2>&1 || problem "the snap $name is not installed"
    done

    for setting in "${AVAHI_SETTINGS[@]}"; do
        grep -qxF "$setting" "$ROOT$AVAHI_CONF" 2>/dev/null || problem "$AVAHI_CONF does not set $setting"
    done
    for name in avahi-daemon.service NetworkManager.service; do
        systemctl is-active --quiet "$name" || problem "$name is not running"
        systemctl is-enabled --quiet "$name" || problem "$name does not start at boot"
    done

    # Only root and polkitd may read the rules' folder, so polkit is asked about the rule's
    # actions, for this process.
    while read -r action; do
        pkcheck --action-id "$action" --process $$ >/dev/null 2>&1 || problem "polkit does not let $(id -un) do $action"
    done < <(sed -n 's/.*action\.id == "\([^"]*\)".*/\1/p' "$SETUP/${RULE##*/}")

    if [[ ! -e $ROOT/etc/$RENDERER ]]; then
        problem "NetworkManager is not kept as the network's renderer: there is no /etc/$RENDERER"
    fi
    grep -qxE '(wifi|ethernet):connected' < <(LC_ALL=C nmcli -g TYPE,STATE device 2>/dev/null) ||
        problem "NetworkManager has no Wi-Fi or Ethernet connected"
    [[ ! -e $ROOT/run/reboot-required ]] || problem "Ubuntu waits for a reboot: as root, systemctl reboot"

    ((problems == 0)) || exit 1
    echo "Ubuntu is as install sets it up."
}

case "${1:-}:$#" in
install:2 | check:1) ;;
*) usage ;;
esac
# polkit lets root do everything, so check would find no rule missing.
[[ $(id -u) -ne 0 ]] || fail "run it as the robot's user, not as root: it prints the root commands"
"$1_ubuntu" "${@:2}"
