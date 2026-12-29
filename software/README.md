# software/ — robot software on the Raspberry Pi 5

> **Status:** skeleton. Every port has a simulated adapter, so the whole robot already runs on any computer; real adapters are added as the hardware arrives.
>
> **Platform:** this code follows [ADR-0005](../docs/decisions/0005-pi-software-platform.md): one Python process with its own message bus. [ADR-0017](../docs/decisions/0017-ros-2.md) supersedes it: ROS 2 Lyrical on Ubuntu 26.04, every module a node. The [migration](../docs/architecture.md#migration) moves this code there. Its modules keep their logic, ports, adapters and tests.

Python 3.11 or later (asyncio), with an optional C++ extension. Runtime dependencies:
- [aiohttp](https://docs.aiohttp.org/), for the `web` adapter of the screen, the `websocket` adapter of the link to the cloud, and the `https` adapter of the update channels, with [yarl](https://yarl.aio-libs.org/), which reads its addresses;
- [LiveKit's Python SDK](https://docs.livekit.io/reference/python/) (`livekit`), for the rooms of conversations, over WebRTC;
- [jsonschema](https://python-jsonschema.readthedocs.io/), to check data against the protocols' JSON Schemas;
- [cryptography](https://cryptography.io/), for the robot's key kept in software on a development computer, and set-up's encryption;
- [PyCryptodome](https://www.pycryptodome.org/), for set-up's SPAKE2+, which needs arithmetic on P-256 points that `cryptography` does not offer ([ADR-0015](../docs/decisions/0015-set-up.md));
- [dbus-fast](https://github.com/bluetooth-devices/dbus-fast), on Linux only, to reach BlueZ (Bluetooth LE), NetworkManager (Wi-Fi), systemd-timedated (the time zone and the clock), systemd (the factory reset) and logind (the power button and the shutdown) over D-Bus;
- [pymicro-wakeword](https://github.com/OHF-Voice/pymicro-wakeword), for wake words, and [pysilero-vad](https://github.com/rhasspy/pysilero-vad), for voice ([ADR-0013](../docs/decisions/0013-listening-on-the-robot.md));
- [sounddevice](https://python-sounddevice.readthedocs.io/), for the microphones and the speaker, through PortAudio: `libportaudio2` on Debian and Raspberry Pi OS;
- [tpm2-pytss](https://github.com/tpm2-software/tpm2-pytss), the `tpm` extra, for the robot's key in its TPM. It builds against the TCG software stack's libraries: `libtss2-dev` on Debian and Raspberry Pi OS.

## How it fits together

```
modules    system · settings · motion · voice · vision · screen · setup · cloud · reset · behavior
             │  talk to each other only through messages on the bus
             │  each one owns some ports
ports      audio_in · audio_out · wake_word · voice_activity · camera · screen · display_power
           setup_link · network · setup_record · cloud · identity · binding · settings · factory_reset
           buttons · shutdown
           daylight · time_zone · clock · update_channels · updater · update_record
           body (chassis · joints · emergency stop) · range · power · lights
             │  implemented by
adapters   sim (any computer, CI)  |  real (on the robot), chosen per profile
```

| Module | Owns ports | Responsibility (planned) |
|---|---|---|
| `system` | `power`, `lights`, `time_zone`, `buttons`, `shutdown` | Battery reports, with whether the battery is low; status light; the charging scene when plugged in; the robot's languages, a setting, and its time zone, the system's, both of which set-up can give; the power button: two presses open set-up, one shuts the robot down ([ADR-0033](../docs/decisions/0033-set-up-from-the-power-button.md)), and a shutdown the system refuses is named on the screen, with what blocks it ([ADR-0034](../docs/decisions/0034-the-words-of-a-refused-shutdown.md)); planned: clean shutdown on low battery |
| `motion` | `body`, `range` | Tracks, neck and arms, which the body refuses to move from the press of its emergency stop until a person restarts it ([ADR-0036](../docs/decisions/0036-the-emergency-stop.md)); obstacle checks |
| `voice` | `audio_in`, `audio_out`, `wake_word`, `voice_activity` | Conversations with the cloud: the wake word opens them, the robot streams what it hears and plays the answers, barge-in, the limits that end them; where the conversation is (the interaction state). Any microphone and speaker that PipeWire offers; PipeWire's canceller, the device's own or none clears the echo, as the configuration says ([ADR-0011](../docs/decisions/0011-audio-voice-processor.md), [ADR-0013](../docs/decisions/0013-listening-on-the-robot.md), [ADR-0018](../docs/decisions/0018-conversations.md), [ADR-0032](../docs/decisions/0032-echo.md)) |
| `vision` | `camera` | People and object detection, face tracking |
| `screen` | `screen`, `display_power` | What the screen shows: the expression and the scene asked with the highest priority, the gaze, the voice, the battery and whether the microphones are off; the robot's languages and time zone, in which the renderer writes; panels over the face, such as the settings; notices over everything, the newest shown, for the time asked; taps and holds; when the robot sleeps, and lighting a dark screen when it wakes ([ADR-0021](../docs/decisions/0021-sleep-and-wake.md)) |
| `settings` | `settings` | The owner's settings: what the modules offer, shown as one panel on the screen; what the owner chose, kept, and handed to their modules before they run ([ADR-0016](../docs/decisions/0016-settings.md)) |
| `setup` | `setup_link`, `network`, `setup_record` | Set-up with the owner's app over Bluetooth LE: when it opens, by request or on a lost network, the code on the screen, the session, the Wi-Fi network ([set-up](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/setup/README.md), in ai-platform; [ADR-0035](../docs/decisions/0035-set-up-on-a-lost-network.md)) |
| `updates` | `update_channels`, `updater`, `update_record`, `clock` | The robot's updates, as the cloud and its owner see them: the channel its updater follows, a version that it offers newer than the robot's, and the install under way; a failed install stays, across restarts, until another starts. When the cloud requires an update, the settings' About section says so, and the updater looks for one at once ([ADR-0014](../docs/decisions/0014-updates.md), [Updates](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#updates)) |
| `cloud` | `cloud`, `identity`, `binding` | The link to `ai-cloud`, which the robot's identity proves: the cloud calls the capabilities the modules offer, and hears the events they declare; it tells the cloud the robot's languages and time zone, which `system` gives, and its updates, which `updates` gives, and carries conversations, turns and answers with their audio, for `voice` ([the cloud link](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md), in ai-platform). It signs the robot's registration at set-up, and keeps whether the robot is bound. Its settings say what the cloud may do, by safety class |
| `reset` | `factory_reset` | The factory reset the owner asks for in the settings: the robot leaves its home, erases itself even offline, and starts again as a new robot; a reset cut short goes on at the next start ([ADR-0023](../docs/decisions/0023-factory-reset.md), [ADR-0039](../docs/decisions/0039-the-erase-waits-for-the-saves.md)) |
| `behavior` | `daylight` | Decides what the robot does: for now, reactions to taps, the clock when nobody interacts (taps and conversations count), a sleepy face from sunset to sunrise |

- **Module:** one function of the robot (`core/module.py`). It owns some ports and talks to the other modules only through the bus. One that waits for another's answers on the bus names it in `needs`, and the robot does not start without it. One that can run without a port it owns names it in `optional`: if that port's adapter does not open, the robot starts all the same, and the module asks `opened`. The robot then tries that port again, less and less often (`[app]`, `reopen_first` and `reopen_max`), and tells the module once it opens (`PortOpened`). Any other port that does not open stops the robot. It runs its tasks in a `TaskGroup`, whose failure stops the robot; one that runs beside it, outside a group, is started with `core/tasks.py`'s `start_task`, which logs its failure at once. One that saves what a factory reset erases does so through `core/saves.py`'s `Saves`: the saves land in the order asked, a stop waits for the last, and none begins once a reset began.
- **Message:** what a module tells the others; a frozen dataclass in `messages.py`, whose class is the topic. Each subscriber keeps `[app]` `bus_queue` unread messages of a type (100), unless it asks for another number; one that falls further behind loses the oldest, and the log says so once (`core/bus.py`).
- **Port:** the interface to one piece of hardware or one service (`ports/`).
- **Adapter:** an implementation of a port, simulated or real (`adapters/`).
- **Profile:** which adapter each port uses, and its settings (`config/profiles/`).

Lifecycle: open every adapter → `start()` each module in the configured order → run all the modules' `run()` together → on Ctrl+C, SIGTERM or a failing module (also during startup), `stop()` the modules in reverse order → close the adapters. Each shutdown step gets at most `[app] shutdown_step_timeout` seconds; a second Ctrl+C forces the exit.

## Layout

```
software/
├── pyproject.toml          Package, development tools, pytest and ruff settings
├── config/
│   ├── base.toml           Settings shared by every profile, including the robot's display name
│   ├── profiles/           desktop.toml (everything simulated), pi.toml (Raspberry Pi 5)
│   └── local.example.toml  Template for local.toml: settings for one machine (git-ignored)
├── src/ai_robot/
│   ├── __main__.py         Command line (ai-robot)
│   ├── app.py              Builds the robot from the configuration and runs it
│   ├── provision.py        ai-robot provision: sets the robot up on a developer's own cloud
│   ├── messages.py         Messages between modules
│   ├── native.py           C++ functions, with pure-Python fallbacks
│   ├── core/               Configuration, bus, module base class, factory
│   ├── ports/              Port interfaces
│   ├── adapters/           Adapter registry; sim/ (simulated), portaudio/ (microphones and speaker), microwakeword/ (wake words), silero/ (voice), web/ (aiohttp: the screen served to a browser), websocket/ (the link to the cloud), https/ (the update channels' files, from their publisher), keys/ (keys kept in software), tpm/ (keys in the robot's TPM), files/ (state kept in files), bluez/ (Bluetooth LE), networkmanager/ (Wi-Fi), sun/ (sunrise and sunset), wake/ (ai-robot-wake, which lights the kiosk's screen, and the robot's client of it)
│   └── modules/            Module registry and the modules
├── native/                 Optional C++ extension (pybind11 + scikit-build-core)
└── tests/
```

## Run and test

On any computer with Python 3.11 or later (Raspberry Pi OS "Trixie" ships Python 3.13 and Ubuntu 26.04 ships 3.14, as of October 2026):

```sh
cd software
python3 -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

ai-robot --profile desktop        # Ctrl+C to stop
pytest
ruff check . && ruff format --check .
```

On the Raspberry Pi, use `--profile pi` or set `AI_ROBOT_PROFILE=pi`. It keeps the robot's identity in its TPM, and runs the simulated adapters for the ports without a real one yet. It needs:
- the TCG software stack's libraries and the `tpm` extra: `sudo apt install libtss2-dev`, then `pip install -e ".[dev,tpm]"`;
- the TPM's overlay in `/boot/firmware/config.txt`: `dtoverlay=tpm-slb9670` ([TPM notes](../hardware/components/letstrust-tpm.md));
- PortAudio, for the microphones and the speaker: `sudo apt install libportaudio2`;
- PipeWire's echo canceller as PipeWire's default input and output, in front of the microphone and the speaker, so that everything the robot plays reaches it: `tools/pi/audio.sh install pi`, as the robot's user ([tools/pi](../tools/pi/README.md#pipewires-echo-canceller)). With a device that cancels its own echo, such as the XVF3800, put `echo_canceller = "device"` under `[ports.audio_in]` in `config/local.toml`, run `audio.sh` again, and make that device the default input and output instead: find its two nodes with `wpctl status`, then `wpctl set-default <id>` for each;
- access to `/dev/tpmrm0` for the user who runs the robot, through the `tss` group: `sudo usermod -aG tss "$USER"`, then log in again;
- for set-up, the Wi-Fi through NetworkManager, and the time zone through systemd-timedated. NetworkManager's polkit policy lets a user in a desktop session scan and join networks, and Debian's own rule lets the `netdev` and `sudo` groups save them; timedated asks an administrator before it sets the time zone (`org.freedesktop.timedate1.set-timezone`). For the power button, logind lets a process take the power key from it only from a local session (`org.freedesktop.login1.inhibit-handle-power-key`), and shut the system down when someone else is logged in (`power-off-multiple-sessions`) ([ADR-0033](../docs/decisions/0033-set-up-from-the-power-button.md)). A robot run from SSH, or as a service, needs a rule of its own for the user who runs it, which this writes:

  ```sh
  sudo tee /etc/polkit-1/rules.d/50-ai-robot.rules > /dev/null <<EOF
  polkit.addRule(function (action, subject) {
      if (subject.user == "$USER" && (
              action.id == "org.freedesktop.NetworkManager.network-control" ||
              action.id == "org.freedesktop.NetworkManager.wifi.scan" ||
              action.id == "org.freedesktop.NetworkManager.settings.modify.system" ||
              action.id == "org.freedesktop.timedate1.set-timezone" ||
              action.id == "org.freedesktop.login1.inhibit-handle-power-key" ||
              action.id == "org.freedesktop.login1.power-off" ||
              action.id == "org.freedesktop.login1.power-off-multiple-sessions")) {
          return polkit.Result.YES;
      }
  });
  EOF
  ```

  BlueZ's D-Bus policy lets any user offer the set-up service. These are the policies of Debian Trixie's `network-manager` 1.52.1 and `bluez` 5.82 packages, and of Ubuntu 26.04's 1.54.3 and 5.85 (checked 2026-10-27), and systemd's own for timedated (checked 2026-10-28) and logind (v259, checked 2026-12-24); the robot's image will carry its own rule ([ADR-0014](../docs/decisions/0014-updates.md)).

  The robot follows BlueZ and NetworkManager on the bus, and acts only on the signals they sent. The set-up service answers only BlueZ's calls, and another program's with `AccessDenied` on every path, the standard interfaces that dbus-fast answers itself included, as GNOME's Bluetooth agent refuses every caller but BlueZ (`handle_method_call` in `lib/bluetooth-agent.c`, gnome-bluetooth 47.1): the bus's policy may let another program call it, and only BlueZ speaks for the apps. When `bluetoothd` restarts, as installing or upgrading `bluez` makes it do, set-up's apps are dropped, and the robot registers its service and advertisement again once BlueZ offers the controller's managers: it need not be restarted. When Bluetooth is switched off (`bluetoothctl power off`), the app's session ends, and set-up advertises again once it is on. When NetworkManager restarts, a scan, a join or a factory reset under way fails, and the next one asks the new NetworkManager, which numbers the device and the networks it keeps anew; the robot takes up a reset it began as it starts again.

- read access to the power button's input device, through a group of its own and a udev rule that gives it that device alone ([tools/pi](../tools/pi/README.md#the-power-button)).

On a Pi without its TPM, select the `file` identity in `config/local.toml` (see `local.example.toml`).

`ai-robot --help` lists the options; `--duration SECONDS` stops the robot after a while, which is handy for quick checks. `ai-robot provision` sets the robot up on a cloud of your own instead of running it ([On your own cloud](#on-your-own-cloud)). The environment variables are listed in [`.env.example`](.env.example).

Install with `-e` from this checkout, cloned with its submodule (`git clone --recurse-submodules`, or `git submodule update --init` after a plain clone): the configuration is then read from `software/config`, the robot's own protocols from `protocol/`, and those it shares with the cloud and the app from ai-platform, pinned at `platform/`. With any other kind of install, point:
- `--config-dir` or `AI_ROBOT_CONFIG_DIR` at a configuration directory;
- `AI_ROBOT_PROTOCOL_DIR` at the `protocol` folder;
- `AI_ROBOT_PLATFORM_DIR` at ai-platform's `protocols` folder;
- the screen's `ui_dir` setting at the `ui` folder.

### The screen

While the robot runs, its screen is at <http://127.0.0.1:8770/>: open it in a browser to watch the face follow the robot. On the robot, Chromium shows that page full screen (kiosk mode). The screen answers only to an IP address, `localhost`, the computer's `<hostname>.local` and the names listed in `allowed_hosts` (`[ports.screen.web]`), so that a web page of another site cannot reach it by a name pointed at the robot (DNS rebinding); with `host = "0.0.0.0"` in `local.toml`, list there any other name the computer is reached by. No page may show it in a frame (`frame-ancestors 'none'`), where another site could lay it under a decoy. The page is the renderer in [`ui/`](../ui/README.md); the `screen` module decides what it shows, over the [screen protocol](../protocol/screen/README.md).

The robot sleeps after "Sleep after" minutes with nothing going on, a setting of the screen's (1, 2, 5, 10 or 30 minutes, or never; 5 as shipped). Its face grows sleepy and closes its eyes, and then the kiosk turns the screen off ([ADR-0021](../docs/decisions/0021-sleep-and-wake.md)):
- **Nothing counts** during a conversation, while a scene that keeps the robot awake shows (set-up's, and the timer until it rings), or while a panel is open.
- **It wakes** on a `WakeUp` message, which every wake source publishes: a touch, its wake word, its own events, and later a person seen by the camera and the owner's app. The tap that wakes it does nothing else.
- **A dark screen is lit** through the `display_power` port: the `helper` adapter asks `ai-robot-wake`, which [`tools/pi/kiosk.sh`](../tools/pi/README.md#the-kiosk) installs, and `sim` lights nothing.

### Voice

The `voice` module holds the robot's conversations ([ADR-0013](../docs/decisions/0013-listening-on-the-robot.md), [ADR-0018](../docs/decisions/0018-conversations.md)):
- **Opening.** The wake word opens a conversation, when the cloud takes them; without the cloud, or when the conversation cannot start, the face shows that the robot cannot talk. The cloud may open one too, to listen or only to talk; a wake word ends one that does not listen, and opens another.
- **Listening.** The robot streams what it hears for the whole conversation. The cloud takes the turns, and the face shows them: listening, thinking, speaking, and attentive between them.
- **Barge-in:** voice over an answer (`barge_in`) stops it at once, and tells the cloud, which already has the words. Without a canceller (`echo_canceller` of `[ports.audio_in]`, or PipeWire's found out of place, or passed by a speaker on another device than `"default"`), the robot streams nothing while it plays and for `echo_tail` seconds after, as long as what it plays is loud enough to echo (`echo_db`), and no voice interrupts it; in a Drop In, the robot and the person take turns the same way.
- **Limits.** The robot ends a conversation when nobody has spoken since it opened (`nothing_heard`), after a silence of `idle` seconds, after `longest` seconds, or when its microphones go off. Speech that the cloud drops as not meant for the robot counts as silence.

Its settings are the volume, the microphones (off, the robot hears nothing, not even its wake word, and the screen shows it), and the silence that ends a conversation, which trades privacy for ease.

On a computer the simulated adapters hear silence, so no conversation opens. To talk to the robot on a computer with a microphone, select `portaudio` for `audio_in` and `audio_out`, `micro` for `wake_word` and `silero` for `voice_activity` in `config/local.toml`; its own voice is not cancelled (`echo_canceller = "none"`), so it takes turns with you; with headphones, which carry no echo, put `echo_canceller = "device"` under `[ports.audio_in]` to talk over it. The wake word is a model of `[ports.wake_word.micro] models`; the robot's own is trained for its name, once the name is chosen.

### The cloud

By default the robot talks to a simulated cloud (the `sim` adapter of the `cloud` port). It opens a session once the robot has said what it is, and asks for nothing, so the robot runs without a server.

The real link is the `websocket` adapter: the control channel of the [cloud link](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md) 3.18, a WebSocket to `ai-cloud` that stays open ([ai-platform ADR-0006](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0006-two-channels.md)). Before each connection, the robot asks `ai-cloud` for an access token, and proves who it is with its `identity` port: an identifier, and a key that signs for it ([ADR-0010](../docs/decisions/0010-device-identity.md)).
- **Its key.** On the robot, the `tpm` adapter keeps it in the robot's TPM, which makes the key and never lets it out. A factory reset clears the TPM, which gives the robot a new identity, to be set up again. If the TPM does not answer, the robot starts without its identity, so without the cloud and set-up, keeping its data: About shows the identifier as unavailable, and a robot not set up says on its screen that it cannot be, and what to do ([ADR-0026](../docs/decisions/0026-a-reset-clears-the-tpm.md), decision 7); one that is set up says it when its owner asks for set-up in the settings. The robot tries its TPM again, and has its cloud and set-up once it answers, without a restart. On a development computer, the `file` adapter keeps it in a file of your choosing, made on first use, whole or not at all (a power cut leaves no key cut short), and readable only by you; like SSH, it refuses a key file that others can open. The `sim` adapter, the default, makes a new key at each start, which no server knows.
- **Its tokens.** Only a refusal that says `invalid_client`, with 401, means the server does not know the robot, which must then be set up again. After any other refusal, of a token or of the WebSocket's handshake, the robot waits as long as its `Retry-After` asks, a day at most. It reads at most 1 MiB of the endpoint's answer.
- **What it reads and sends** is JSON that every side can hold ([ai-platform ADR-0014](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0014-json-every-side-can-hold.md)): `core/data.py`'s `read_json` reads it, in time that grows with its length only, and refuses a repeated name and an integer past a double's range, and `write_json` checks what the robot sends, which is logged and not sent when the cloud could not hold it. A message that the cloud numbered and that fails the schema gets an `error`, and the session goes on. A frame that the robot cannot answer ends the session with a `bye` `invalid_message`, which says why and names no value: one that is binary or not JSON, one with no type or no number, or a `hello`, `ping`, `pong` or `reconnect` that fails. A first message that is not the cloud's `hello` gets `bye` `no_hello` at once. A message over 1 MiB closes the connection with WebSocket's 1009, text that is not UTF-8 with its 1007, and a frame past WebSocket's own rules with its 1002, which end the session too; one of 1 MiB is taken, whole or in fragments. The cloud's 1002, 1007 and 1009 end the session as well, and so does its 1008, which it may send over frames past the link's rules; any other close leaves the session to resume, but for 4000, below. The robot sends each message in one frame, and no WebSocket Ping. It sets no limit of its own on the cloud's frames: aiohttp joins fragments before the robot sees a message, and bounds what they hold. A schema's problem is the first rule broken, so that a 1 MiB message is checked in time that grows with its length.
- **ai-platform's test vectors** (`platform/vectors/`) run in `tests/test_vectors.py`: texts that `read_json` must read or refuse; messages that `Schema` must find valid or invalid, naming the rule broken where a vector names it; and versions that `core/versions.py` orders by SemVer 2.0.0's precedence, or cannot read, and that the link's `$defs/semver` takes exactly when SemVer reads them; each within its file's `seconds`, as the cloud and the app run them.
- **Its session** outlives a lost connection. The robot numbers what it sends and keeps it until the cloud has it, and pings at the pace the cloud sets, from when it reads the cloud's `hello`: between its own `hello` and the cloud's, it sends nothing but a `bye` (since 3.11). Its pings are the link's messages; it sends no WebSocket Ping, which the cloud does not send either. It gives a connection up when the pong of a ping has not come by the next, so within two of the cloud's intervals, where the cloud waits three, and it then waits for nothing on that connection, WebSocket's closing handshake least of all, which a connection that carries nothing never completes (since 3.10). It connects again after a random wait that grows with each failure, up to `reconnect_max` however many there are, resuming its session; an error that the link does not expect is logged, and the robot then waits and connects again, a wait that leaving its home cuts short. If its handling of the cloud's messages fails, or stops though the session did not close, the robot logs it and ends the session with `bye` `error`, the reason that every side takes an unknown one as, and its next `hello` asks for a new session, also when the failure came while it was offline. That `hello` gives the robot's time zone, languages, allowed classes and updates as they are now, but what the robot then sends again is older, and the cloud applies it after the `hello`: so, after it, the robot sends a `device.changed` with each of those that differs from what the cloud then holds (since 3.8), as it does whenever one changes. Its resuming `hello` repeats the terms that opened the session, its version, `device`, `conversations` and `media`, so that conversations offered since wait for its next session. Another connection with the robot's credentials, such as a second copy of its software, takes the session: the cloud ends it on the robot's with `bye` `replaced`, or, when the other resumes it, closes the robot's with 4000, "taken over". The robot then forgets the session and waits up to `reconnect_max` before it connects again, since resuming at once would take the session back. If the cloud no longer speaks its version (410), or no longer serves its software (`bye` `update_required`), the robot logs that it needs an update, tells its modules (`CloudStatus`), and connects again only after a wait drawn anew each time between half of `reconnect_max` and all of it, as the link requires (Update required), each `hello` saying how its update goes.
- **A later minor's messages:** in a session of an earlier version, the robot ignores the cloud's message types and fields that a later minor added, as it ignores any that it does not know ([Messages](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#messages)): the update notices and requests before 3.9 (`SINCE` in `adapters/websocket/session.py`); before 3.15, `drop_in.configure`, the `drop_in` of the `hello`'s `choices`, and a `conversation.start`'s, which then opens a conversation as any other; before 3.16, `setup.open`, and the robot sends `setup` in no `device.changed`. A cloud sends none of them before their version. A resumed session keeps its version: a resuming `hello` of the cloud that names another gets `bye` `no_hello`, as one that resumes a session the robot did not name.
- **Conversations** are asked for and ended on the session, and held in a LiveKit room of their own, which the cloud names ([ADR-0009](../docs/decisions/0009-cloud-link-webrtc.md), [ADR-0018](../docs/decisions/0018-conversations.md)). Only agents may hear the robot's microphone, and they hear first what it heard from its wake word on, as LiveKit's pre-connect audio. The robot plays only agents' voices, and takes the turns and answers only from agents. It refuses a conversation the cloud opens to listen while its owner does not allow the cloud to listen, or its microphones are off. While the robot knows that its connection is down, until its next `hello`, a conversation that ends, by `idle` or another of its timers, ends on the robot only: it sends no `conversation.end`, and its `hello` names no conversation, which ends the cloud's (in a session of 3.10 or later; a cloud of 3.9 gets the end on the resumed session). One that ends after a `hello` named it gets its end once the exchange is complete, and a late `conversation.start` for a request given up while the connection was down gets `conversation.end` `no_answer`.
- **Drop In** (since 3.15, [Drop In](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#drop-in), [ai-platform ADR-0027](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0027-drop-in.md), [ADR-0031](../docs/decisions/0031-drop-in-chime-and-sign.md)): a person of the home talks through the robot from the app, with no one to accept. The robot reports its setting, `drop_in`, in its `hello` and, in a session of 3.15 or later, in `device.changed`, with `default` while it holds only its default, off; it keeps it with its binding, so it goes with the registration; the owner turns it on and off in the app (`drop_in.configure`); a cloud of 3.15 to 3.17 gives it back in its `hello`'s `choices` after a loss of data, unless it was turned off on the robot since, and the robot takes it; a cloud of 3.18 or later gives none back, so a robot that lost its data starts from off until a person of the home turns it on in the app (PRIV-1). The robot's settings only turn it off (`cloud.drop_in`). It refuses a Drop In with `not_allowed`, one message whatever the guard (the `privacy` class off, the setting off, the microphones off), `busy` in another conversation, and `not_supported` from a robot with no conversations. A Drop In shows its sign (the screen's `drop_in` scene) and plays its chime before the microphone is published; nothing covers the sign while it lasts (`ScreenPriority.PRIVACY`, above every other request, and no panel over it: the settings close and open for nothing, and the robot refuses the cloud's `settings.open`, as a capability that `covers_screen`). Only the person's identity may hear the microphone; the robot plays only that person, with no messages, no pre-connect audio, and no camera. It ends by the person, a touch on the screen (`user`), the mute (`muted`), `longest`, the setting or the `privacy` class turned off (`not_allowed`), the person gone for `agent_timeout` (`no_person`) or a lost room (`media_lost`), never by `idle`; one ends at once with `error` if its chime cannot play, and with `muted` if it comes while the microphones are off, before the link heard of it; while it lasts the robot refuses the cloud's `physical` and `privacy` calls with a tool error, and opens no conversation of its own.
- **Opening set-up** (since 3.16, [Opening set-up](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#opening-set-up), [ADR-0035](../docs/decisions/0035-set-up-on-a-lost-network.md)): the robot reports `setup`, whether set-up is open, in its `hello` and, in a session of 3.16 or later, in `device.changed`, also in the correction after a resumed session. The cloud's `setup.open` goes to the `setup` module, which opens set-up as when someone asks on the robot, and answers with the `device.changed` that says so; a robot without the `setup` module answers `not_supported`, and one whose module does not answer within `call_timeout`, `internal`.
- **Leaving its home,** before a factory reset: in a session of 3.2 or later, the robot sends `leave`, and asks again after the backoff while the cloud answers `internal`. `bye` `left` or `revoked`, or `invalid_client` from the token endpoint, mean it is out. After `leave_timeout` seconds without one, or without a session of 3.2 or later, it gives up, and the reset goes on. It holds no conversation from the moment it asks.
- **Held for its home** (since 3.17, [Held for its home](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#held-for-its-home), [ADR-0037](../docs/decisions/0037-held-for-its-home.md)): each assertion names, in `registration`, the registration that the robot signed last, which it keeps in its binding, so across restarts, and loses with its data; it is never logged. A token endpoint that answers `400` `authorization_pending` holds the robot: not bound, it serves no one, asks again between half of `reconnect_max` and all of it, keeps its server and its registration, and opens set-up on request or on a tap. Its screen says that it belongs to a home, that a person there confirms or removes it in the app, and that a factory reset makes it a new robot. A set-up again by a person of its home, or a confirmation in the app, lifts the hold at its next request; removed from its home, it opens set-up by itself. It keeps the hold in its binding, so across restarts, and its screen says so from its start, while it asks its server again at once; set-up that it opened by itself before it learnt of the hold, as from a binding file of before, closes once it learns it, unless someone asked for it or a session runs ([ADR-0038](../docs/decisions/0038-a-held-robot-keeps-its-hold.md)). `bind_timeout` must outlast `reconnect_max`, the longest a held robot waits to ask again, which set-up logs at its start if not, and a test checks for each profile.
- **A session older than both sides** (3.18): the cloud ends it with `bye` `newer_version`, and the robot opens a new session after the backoff, as after any other reason, logged as no failure. It sends again what the cloud lacks before its first `ping`, and pings after its `device.changed`.
- **Removed in the app,** the robot only unbinds: it keeps its Wi-Fi networks, its name, its settings, its key and its server, and offers set-up again ([ADR-0022](../docs/decisions/0022-a-removed-robot-keeps-its-data.md), PROV-4).
- **Its server** is [ai-cloud](https://github.com/trungnguyen278/ai-cloud). The tests run the link against a fake of it (`tests/fake_cloud.py`); a developer runs it against a cloud of their own, below.

The server is the one in `server` until the robot is set up with another: set-up registers the robot with the server the owner's app names, and the robot then uses that one.

The cloud sees only the capabilities whose safety class is listed in `[modules.cloud] allowed_classes`, a setting the cloud cannot change. The tests of conversations' rooms run against a real LiveKit server when one is found: the path to `livekit-server` in `LIVEKIT_SERVER`, or the program on the `PATH`. The tests of the `tpm` adapter run against a software TPM, with the `tpm` extra installed: the path to `swtpm` in `SWTPM`, or the program on the `PATH` (`sudo apt install swtpm`).

#### On your own cloud

To run the robot against an `ai-cloud` of your own, on this computer and without Bluetooth ([ADR-0024](../docs/decisions/0024-provisioning-for-development.md)):

1. **Start the cloud** as [ai-cloud's README](https://github.com/trungnguyen278/ai-cloud#readme) says: its PostgreSQL and Redis in Docker, its tables, then its `api` and its `worker`. In its development environment, the `api` listens on `http://127.0.0.1:8000`, and test people sign in without Google or Apple.
2. **Select the real link** in `config/local.toml`: the cloud block of [`local.example.toml`](config/local.example.toml), with `server = "http://127.0.0.1:8000"`. It selects the `websocket` cloud, and the `file` identity and binding, which last from one start to the next.
3. **Set the robot up** with `ai-robot provision`, which plays the owner's app:

   ```sh
   ai-robot provision --cloud http://127.0.0.1:8000 --email test@example.com \
     --home Home --time-zone Asia/Ho_Chi_Minh --language vi --language en
   ```

   It signs the test person in with the cloud's development sign-in, finds their home of that name, or creates it with that time zone and those languages, has the robot sign its registration as at set-up, keeps the robot's binding as set-up does, relays the registration, and signs out. The robot keeps its own languages and time zone, which set-up's `configure` would have taken from the home: set them in `config/local.toml` (`[modules.system] languages`, `[ports.time_zone.sim] zone`) or on its screen. Options for the robot, such as `--profile` and `--config-dir`, come before `provision`; `ai-robot provision --help` lists its own.
4. **Start the robot** (`ai-robot`): it asks that cloud for its token, opens its session, and is bound. ai-app, signed in with the development sign-in and the same email, shows the robot in that home.

So that it is never a way around set-up, the command refuses: a cloud without the development sign-in, as one in production is, since it takes no token or password of any kind; a robot already bound, which passes to another owner only through its factory reset; a robot whose identity, binding or cloud is simulated, which could never use its registration; a robot name that the cloud would refuse; and an address other than `https://`, or `http://` to this computer. It keeps no token, and signs out as it ends. Its settings are `[provision]` in `config/base.toml`. The renderer's studio takes port 8771 ([ui/](../ui/README.md)), which leaves 8000 to the cloud.

### Updates

The `updates` module tells the cloud the robot's `update`, in its `hello` and in `device.changed` in a session of 3.8 or later, with `channels` and `waiting_for` in one of 3.9 or later, `defaults` in one of 3.12 or later, and `progress` in one of 3.13 or later, from 0 in each of `downloading` and `installing`: a robot that downloads first cannot count a whole install as a session below has it. Its `hello` carries no `progress`: it comes before the session's version is agreed, and a cloud of 3.12 would read it as how far the whole install is; a session of 3.13 or later gets it in a `device.changed` once the robot has read the cloud's `hello` (3.14) ([Updates](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#updates), [ADR-0014](../docs/decisions/0014-updates.md), decision 8). It answers its owner's requests from the app, and shows how its update goes in the settings' About section:
- **Four ports.** `update_channels` lists the channels that the robot may follow and reads a channel's file, as the [update channels](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/updates/README.md) 1.0 have it; `updater` downloads a release whole, keeping what it holds across pauses and restarts, then writes it, as RAUC installs a file, which has no channels of its own and cannot stop a write ([ADR-0029](../docs/decisions/0029-download-then-install.md)); `update_record` keeps the owner's choices, an install that waits, the last one that failed, the version that started last and its hold on its own installs; `clock` gives the time once the system has synchronized it, which the `timedated` adapter, the `pi` profile's, asks systemd-timedated (`NTPSynchronized`). Their `sim` adapters, the default, offer the releases in their settings, and download and write nothing, in the times that their settings give; RAUC's adapter comes with the robot's image. The `https` adapter of `update_channels` reads each channel's file from its publisher, at the address that `[ports.update_channels.https.channels]` names. It verifies the host's certificate, follows redirects to `https` addresses only, and says nothing of the robot: no cookie, and no `User-Agent`. It names the copy that it holds (`If-None-Match`), which a `304` keeps. A file over 4 MiB, or one that the protocol refuses, leaves the copy it holds, and a log says which rule it broke. None of its logs names an address. Only a device that updates itself reports its updates, so the `pi` profile, whose robot has no updater until then, leaves the module out (`modules.disabled`): its `hello` carries no `update`.
- **What it installs.** It reads its channel's file every `check_period`, on a notice of a version that it does not know, when its owner moves it to another channel, when the cloud requires an update, and again before an install starts. A file that it could not read, as at a start before its network is up, it reads again `reread_first` seconds later, then ever less often, up to every `reread_max`, and from `reread_first` again once a read fails after one that did not; one that it refused waits for the next check. After a notice, if the copy it got lacks the version announced, it reads once more when that copy goes stale, as its host's `Cache-Control` and `Age` say (`stale_in`): a cache may have held an older one. What the file offers it is `available`, whatever the release's phase. By itself, if its owner allows it (`automatic`), it installs the highest release whose phase takes it in, above a version whose install its owner cancelled, once it is idle on its charger; what its owner asks for, once it is idle; and what the cloud requires, whatever the switch, idle on its charger. `waiting_for` tells the app which it lacks. "Idle" means in no conversation, until a motion state is on the bus.
- **Its owner's requests** (`update.install`, `update.cancel`, `update.configure`) are answered at once, with the robot's `update`, or an error: `update_unavailable` for a version that is not `available`, `update_in_progress` once an install has started, `unknown_channel` for a channel that it cannot follow, and, from a robot without the module, `not_supported`. Cancelling a waiting install skips that version, until a higher one comes; moving the robot to another channel reads that channel's file at once, and an install that waits then starts only once that file passes its release, but one that the cloud requires.
- **A robot that lost its data** ([A device that lost its data](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/cloud/README.md#a-device-that-lost-its-data)) names in `defaults` the choices, `channel` and `automatic`, that it holds only as its defaults. A cloud's `hello` of 3.12 or later gives back the owner's choices that it keeps (`choices`): the robot takes each that it still holds only as its default, before it sends anything else, and then reports its `update`. From its first start or the loss of its data, while it holds a default, it installs nothing by itself until it reads a cloud's `hello`, or until `defaults_hold` seconds have passed on a synchronized clock since the first check that held a release back ([ADR-0029](../docs/decisions/0029-download-then-install.md), decision 8); what its owner asks for, or the cloud requires, installs as always.
- **Download, then write** ([ADR-0029](../docs/decisions/0029-download-then-install.md), decisions 3 to 5). An install downloads its release, from what the robot holds of it, then writes it; it goes straight to the write when the robot holds it whole. Once the robot leaves the state that the install waits for, a conversation or off its charger, the download pauses: the install waits again, which the owner may cancel or replace, and goes on from what the robot holds once back in that state, after reading the file again. A write never pauses. A restart during a download pauses it; one during a write asks the updater how the write ended, and a write that a cut stopped is written again, once, a second cut failing it. The robot deletes the download that no install wants: an install cancelled or replaced, a failure that the same release would meet again, or one that it would not try again by itself. Its bye says `updating` when it stops to restart into an update.
- **A fallback:** a robot that starts on an older version than the one that started last went back from that version, and reports it as an install that failed, `rolled_back`.
- **A failed install** is tried again by itself at the next check, one that the robot found as it started at the check of the next `check_period`, or, after one that the same release would meet again (`invalid_update`, `rolled_back`), only for a newer version; its owner may ask for it again at any time.
- **Versions** are SemVer 2.0.0's (`core/versions.py`): the robot's `software` is its package's version, which PEP 440 spells as `0.8.0rc1`, given as `0.8.0-rc.1`, in the same order. The port's types refuse a version that the link cannot carry, past 64 characters: an updater logs it, and neither offers nor installs it. A test checks that the robot's own version is one that the cloud link and set-up carry.
- **What it keeps** across restarts (OPS-1), the owner's choices, an install that waits and the last failed one until another starts or the robot runs that version or a newer one, the version that started last, the hold, and the version whose write a cut stopped, the `update_record` port writes when it changes, not at each step of an install, in `~/.local/state/ai-robot/update.json` with the `file` adapter, the `pi` profile's, which a factory reset erases. The owner's choices go once the robot is no longer bound. A record of another release is read for the fields that every release writes, past those that the robot does not know ([ADR-0025](../docs/decisions/0025-power-loss.md), decision 5).
- **When the cloud requires an update** (`bye` `update_required`, or 410), the About section says so, and the robot reads its channel's file at once and installs what it offers, as above. Once the cloud takes its software again, an install that still waits is the robot's own, which the switch governs.

### Set-up

The `setup` module sets the robot up with the owner's app, over Bluetooth LE ([set-up](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/setup/README.md), in ai-platform; [ADR-0015](../docs/decisions/0015-set-up.md)):
- **When.** Set-up opens by itself while the robot is not bound and its home does not hold it, or when someone asks: at the robot, on its settings panel or with two presses of its power button, or from the app, through the cloud (`setup.open`). It shows a code and its QR code on the screen, and closes after `window` seconds, when it is done, or after `attempts` wrong codes, 20 at most, as Matter's nodes (set-up 2.5). A tap opens it again while the robot is not bound.
- **A lost network** (set-up 2.3, [ADR-0035](../docs/decisions/0035-set-up-on-a-lost-network.md)). A bound robot that has not been on its Wi-Fi for `network_lost` seconds (90) opens set-up by itself. While the network is lost, no window closes set-up; once it is back, set-up closes, unless a window someone asked for still runs, and a session goes on. Failures in the windows it opened by itself count together, kept across restarts by the `setup_record` port (a file in the state directory on the robot), and after `attempts` of them it opens by itself no more until someone asks or a session finishes.
- **The session.** The code secures it, through SPAKE2+ (`core/spake2plus.py`, checked against RFC 9383's test vectors), then AES-GCM (`core/setup_session.py`). The app scans for networks, joins one, and asks for the robot's registration, which the `cloud` module signs with the robot's key. The robot answers each request within `join_timeout` seconds of reading it, 60 at most, undoing a failed join included (set-up 2.4): the `networkmanager` adapter keeps `undo_timeout` of a join's time to undo it (10 s, what `nmcli` waits for a connection to go down; a `join_timeout` no longer than it fails every join, and the log says so), and a network service that does not answer in time gets the app the error `network`. NetworkManager keeps a new network, with its password, only once the robot is on it, and in its memory until then: a join that fails or is cut short leaves nothing ([ADR-0040](../docs/decisions/0040-the-robots-own-wi-fi-profiles.md)).
- **One app at a time.** The session belongs to the first app whose `hello` comes. Another app's `hello` gets `busy`, sent to that app only, and the robot drops it. Messages are read as JSON that every side can hold (`core/data.py`'s `read_json`, [ai-platform ADR-0014](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0014-json-every-side-can-hold.md)).
- **Bound.** The robot is bound once the server it was registered with accepts it; the `binding` port keeps that, so that the robot knows it while offline (a file on the robot).

On a computer, the `sim` adapters stand in: no app connects, and the simulated binding says that the robot is bound. The tests play the app through the simulated link (`tests/test_setup.py`). The `bluez` and `networkmanager` adapters are tested against fake BlueZ and NetworkManager services on a private D-Bus (`tests/test_bluez_setup.py`, `tests/test_networkmanager.py`), which needs Linux and `dbus-daemon` (`sudo apt install dbus-daemon`). The fake BlueZ takes each app's channel for indications as BlueZ does, a socket passed over D-Bus by `AcquireNotify`. The `bluez` link ran a whole session on the robot's Pi, with a Windows PC as the app, when it still indicated through the characteristic's `Value` (2026-10-28, [dev log](../docs/devlog/2026-10.md)). Through `AcquireNotify`, it ran on the Pi with a PC and a phone on 2026-11-13, a second app turned away with `busy` included ([dev log](../docs/devlog/2026-11.md)). That needs a BlueZ with upstream's commit `f7e2cd91`, first in 5.88: on Ubuntu 26.04, the patched build of [ADR-0020](../docs/decisions/0020-patched-bluez.md). With Ubuntu's own 5.85, the first app's session ends when the robot drops the second app.

### Settings

The owner changes the robot's settings on its screen. A press held still on the face opens them, and so can the cloud (`settings.open`), so that "open the settings" works by voice ([ADR-0016](../docs/decisions/0016-settings.md)):
- **Declared by their modules.** Each module offers its own settings on the bus, as it offers capabilities, and applies them. The `settings` module shows them all, as one panel the screen draws.
- **Kept.** The `settings` port keeps what the owner chose: a file on the robot (the `file` adapter), nothing on a computer (`sim`). At start, the `settings` module hands each module its kept values before the modules run, so that a choice holds from the first moment, such as what the cloud may not do.
- **Changed.** A change shows at once. The module that owns the setting applies it or refuses it; a refused value goes back.

The settings so far: set-up with the app and the Wi-Fi network (`setup`), the volume and the microphones (`voice`), what the cloud may do, by safety class (`cloud`), the robot's name, software, account and identifier, and its factory reset (`reset`).

### Factory reset

The owner erases the robot on its screen: Settings, About, Reset to factory settings ([ADR-0023](../docs/decisions/0023-factory-reset.md)). A second screen says what goes and that it cannot be undone, with Cancel and Erase. On a robot whose identity did not open, it also says that the robot cannot be set up again until that part responds.
- **Refused.** If the system cannot reset the robot now, nothing changes: the screen says so for `note` seconds, and the owner may ask again. A reset in the boot that finished a first one goes on ([ADR-0028](../docs/decisions/0028-a-second-reset-goes-on.md)).
- **Leaving.** The `reset` module keeps that a reset began, then the robot leaves its home, so that the app no longer lists it (`cloud`). Set-up and the settings close, and stay closed.
- **Offline,** it erases itself anyway; its screen first says, for `note` seconds, to remove the robot in the app.
- **Saves under way** land before it erases itself, or they would put back what it erased: once a reset began, no module begins a save of what it erases, and the `reset` module waits for the last of each. Past `saves_timeout` seconds, as on a disk that does not answer, the robot erases nothing and stops with an error; the reset goes on at its next start ([ADR-0039](../docs/decisions/0039-the-erase-waits-for-the-saves.md)).
- **Erasing.** The `factory_reset` port erases it, and the robot starts again in set-up, as a new robot. The `systemd` adapter, the `pi` profile's, has the robot's image do it, once systemd says it can, and once in a boot: systemd's `factory-reset.target` wipes the data partition and clears the TPM in early boot, then the system restarts. The `files` adapter erases the files and folders its settings list, which must be the robot's own (in a folder named `ai-robot`, as the record's is), and the Wi-Fi profiles set-up made, which it finds by the UUIDs that are the robot's own ([ADR-0040](../docs/decisions/0040-the-robots-own-wi-fi-profiles.md)); the robot then starts again in its process. It does not find the profiles that set-up made on Ubuntu before those UUIDs (2026-12-26): forget them with `nmcli connection delete`. On a Pi that runs the robot from its repository with a `file` identity, select `files` in `local.toml`, with the key file in its list (`local.example.toml`).
- **Cut short,** by a power cut or an error, a reset goes on at the next start, before set-up can open. Only the robot's own record does that: a file of anything else at its path is logged, and starts nothing. Neither does a settings file: an action is done only when it is pressed.

The tests run it on the desktop profile with the `files` adapter (`tests/test_factory_reset.py`), and the `systemd` adapter against a fake systemd on a private D-Bus.

### C++ extension

```sh
pip install ./native              # needs a C++17 compiler; pip fetches CMake, pybind11 and scikit-build-core if needed
```

Run it again after changing the C++ code. `ai_robot.native.AVAILABLE` tells whether the extension is in use; without it, the pure-Python fallbacks give the same results (`tests/test_native.py`).

## Configuration

Files are merged in order: `config/base.toml`, then `config/profiles/<profile>.toml`, then `config/local.toml` if present. Tables merge key by key; any other value, lists included, is replaced, but `modules.disabled`, which each file adds to. So a profile lists there the modules it leaves out, without repeating `modules.enabled`, and `local.toml` adds those that one machine leaves out. An empty string in that list drops what the files before it listed, as an empty assignment resets a list in systemd's units and git's `credential.helper`: `disabled = ["", "vision"]` in `local.toml` runs the profile's modules again, but `vision`. `--config-dir` or `AI_ROBOT_CONFIG_DIR` selects another configuration directory.

```toml
[ports.camera]
adapter = "sim"          # the adapter that implements this port
fps = 15.0               # passed to every adapter of this port

[ports.screen.web]       # passed only to the "web" adapter
port = 8770

[modules.system]
battery_interval = 5.0   # passed to the module
```

Settings become keyword arguments of the adapter's or module's constructor, so a misspelt or missing key, or a value of the wrong type, stops the robot at startup with a message that names the table. Secrets such as API keys never go into these files: read them from environment variables.

**Every value worth tuning is in `config/base.toml`**, with a comment: timings, rates, limits, thresholds, colours, hardware values, and what the simulated hardware reports. The code takes each one as a required setting, with no default, so the file shows the values the robot really uses, and a test builds every module and every adapter from it (`tests/test_registry.py`). To change one value on one machine, copy its key into `local.toml`, which git ignores; `local.example.toml` shows how.

What stays in the code, named once at the top of its file:
- values a protocol fixes, with a pointer to its spec in `protocol/`;
- facts, with their source.

## Extending

- **A module:** create `src/ai_robot/modules/<name>.py` with a `Module` subclass that lists its ports in `owns`; register it in `MODULES` (`modules/__init__.py`); add it to `[modules] enabled` in `config/base.toml`; add tests. When the file grows, turn it into a package (`modules/<name>/__init__.py` importing the class); the registry entry stays the same.
- **A message:** add a frozen dataclass that derives from `Message` to `messages.py`.
- **A port:** add an abstract class that derives from `Port` under `ports/` and register it in `PORT_TYPES`; add a simulated adapter; give the port to one module; configure it in `config/base.toml`.
- **A capability or an event for the cloud:** do it in the module that owns what it touches.
  1. Create a `CapabilityHost` (`core/capabilities.py`) in `__init__`.
  2. `add` each `Capability` with its handler. A capability has a name that starts with the module's name, JSON Schemas for its arguments and its result, and a safety class.
  3. `add_event` each `EventKind`.
  4. `offer()` them in `start`.
  5. Run `serve()` in `run`, and `emit()` the events.

  The cloud module passes them on, and the protocol does not change.
- **A setting the owner can change:** also in the module that owns what it changes.
  1. Create a `SettingsHost` (`core/settings.py`) in `__init__`.
  2. `add` each `Setting` with its handler. A value has a JSON Schema: a boolean shows as a switch, a number between two bounds as a slider, one of several constants, each with a title, as a choice. An action shows as a button, an information as a line.
  3. `offer()` them in `start`.
  4. In `run`, `await apply_pending()` before anything uses the values, then run `serve()`.

  A handler that cannot apply a value raises `ValueError`, and the panel puts the value back.
- **An adapter:** implement the port in `adapters/<technology>/` (for example `adapters/alsa/`), register it in `ADAPTERS` (`adapters/__init__.py`) and select it in a profile. Import its libraries only inside that folder, so that the other profiles keep working without them.

## Rules

- Each port has exactly one owner; modules talk only through the bus; hardware and services are reached only through ports.
- Never block the event loop: run blocking library calls with `asyncio.to_thread`, and heavy computation in C++ or in another process.
- No hard-coded values: anything worth tuning lives only in the configuration, and the code takes it as a required setting, with no default (see [Configuration](#configuration)). The full rule is in [AGENTS.md](../AGENTS.md).
- Motion commands expire (`ttl`, at most `max_ttl`), so a hung caller can never leave the robot moving; `motion` is the first module to stop.
- Every C++ function has a pure-Python fallback with the same behavior, and a test that compares them.
- The robot's display name lives only in `config/base.toml` ([ADR-0003](../docs/decisions/0003-neutral-repo-naming.md)).
