#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# PipeWire's echo canceller for the robot (docs/decisions/0032-echo.md): writes its
# configuration from the robot's, restarts PipeWire, and makes the canceller's source and
# sink PipeWire's default input and output. It runs as the robot's user, whose PipeWire it
# sets up, and never asks for root. How to use it: tools/pi/README.md.

set -euo pipefail

TREE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
readonly TREE
readonly PYTHON=$TREE/software/.venv/bin/python
readonly CONFIG_DIR=$TREE/software/config
# A drop-in of the user's PipeWire, whose arrays are appended to PipeWire's own
# (pipewire.conf(5)).
readonly DROP_IN=${XDG_CONFIG_HOME:-$HOME/.config}/pipewire/pipewire.conf.d/50-ai-robot-echo-cancel.conf
# The user's services that serve sound on Ubuntu 26.04.
readonly -a SERVICES=(pipewire.service pipewire-pulse.service wireplumber.service)
# The default nodes a person chose, by name, which WirePlumber keeps in the metadata named
# "default", follows and remembers (WirePlumber 0.5, src/scripts/default-nodes).
readonly SOURCE_KEY=default.configured.audio.source
readonly SINK_KEY=default.configured.audio.sink
readonly JSON_TYPE=Spa:String:JSON
# Seconds to wait for WirePlumber to offer that metadata again, after the restart.
readonly WAIT_SECONDS=10

# What the robot's configuration says: nothing, unless the profile selects PipeWire's echo
# canceller; then its source's and its sink's values for that metadata, one a line, and the
# drop-in.
readonly READ_CONFIG='
import json
import sys
from pathlib import Path

from ai_robot.adapters import create_adapter
from ai_robot.adapters.portaudio.audio import PortAudioIn
from ai_robot.adapters.portaudio.pipewire import configuration
from ai_robot.core.config import load_config

table = load_config(sys.argv[1], Path(sys.argv[2]))["ports"]["audio_in"]
audio_in = create_adapter("audio_in", table)
if isinstance(audio_in, PortAudioIn) and audio_in.canceller is not None:
    print(json.dumps({"name": audio_in.canceller.source}))
    print(json.dumps({"name": audio_in.canceller.sink}))
    print(configuration(audio_in.canceller), end="")
'

usage() {
    cat >&2 <<EOF
Usage, as the robot's user:
  ${0##*/} install PROFILE
      Set up PipeWire's echo canceller as the robot of this tree, run with PROFILE, has it:
      write its configuration, restart PipeWire, and make its source and sink PipeWire's
      default input and output. When the profile does not select it, remove its
      configuration, if there is one.

Exit status: 0 done, 1 something went wrong (the messages say what), 2 usage.
EOF
    exit 2
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

restart() {
    systemctl --user restart "${SERVICES[@]}" ||
        fail "cannot restart the user's PipeWire: is this the robot's user, logged in?"
}

# Sets one of WirePlumber's chosen defaults; fails while it has no metadata for them yet.
set_default() {
    local output
    output=$(pw-metadata 0 "$1" "$2" "$JSON_TYPE" 2>/dev/null) || return 1
    [[ $output == *"set property"* ]]
}

install_canceller() {
    [[ $EUID -ne 0 ]] || fail "run it as the robot's user, not as root: PipeWire runs as that user"
    [[ -x $PYTHON ]] || fail "$PYTHON not found: set up the robot's software first (software/README.md)"
    local values source sink
    values=$("$PYTHON" -I -c "$READ_CONFIG" "$profile" "$CONFIG_DIR") ||
        fail "cannot read the robot's configuration for this profile"
    if [[ -z $values ]]; then
        if [[ -e $DROP_IN ]]; then
            rm -- "$DROP_IN"
            restart
            echo "The profile does not select PipeWire's echo canceller: its configuration is removed."
        else
            echo "The profile does not select PipeWire's echo canceller: nothing to do."
        fi
        return
    fi
    command -v pw-metadata >/dev/null || fail "pw-metadata not found: install PipeWire (apt install pipewire)"
    { read -r source && read -r sink; } <<<"$values" ||
        fail "the robot's configuration for this profile lacks a value audio.sh needs"
    mkdir -p -- "${DROP_IN%/*}"
    printf '%s\n' "$(tail -n +3 <<<"$values")" >"$DROP_IN.new"
    mv -- "$DROP_IN.new" "$DROP_IN"
    restart
    local waited
    for ((waited = 0; ; waited++)); do
        set_default "$SOURCE_KEY" "$source" && set_default "$SINK_KEY" "$sink" && break
        ((waited < WAIT_SECONDS)) || fail "WirePlumber did not take the canceller as the default input and output"
        sleep 1
    done
    echo "PipeWire's echo canceller is set up, as PipeWire's default input and output."
    echo "The robot finds it when its microphones open: restart it, as root, if it runs:"
    echo "  systemctl restart ai-robot.service"
}

case ${1:-} in
install)
    [[ $# -eq 2 ]] || usage
    profile=$2
    install_canceller
    ;;
*) usage ;;
esac
