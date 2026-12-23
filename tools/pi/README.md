# tools/pi/ — the robot's Raspberry Pi

What the robot's Pi needs beyond Ubuntu 26.04's own image ([ADR-0017](../../docs/decisions/0017-ros-2.md)). The Pi's facts are in [`hardware/components/raspberry-pi-5.md`](../../hardware/components/raspberry-pi-5.md), and the checklist for changing its set-up in [`.claude/skills/pi5-platform`](../../.claude/skills/pi5-platform/SKILL.md).

## A patched BlueZ

Ubuntu 26.04's `bluez` 5.85 has a bug: when an app that is not bonded disconnects, BlueZ closes the notification channel of the app that subscribed first, instead of the one leaving. A second app turned away from set-up then ended the first app's session.

The robot therefore runs Ubuntu's `bluez`, rebuilt with upstream's fix, until Ubuntu's own package has it ([ADR-0020](../../docs/decisions/0020-patched-bluez.md)). The fix is kept in [`../third_party/bluez/`](../third_party/bluez/README.md), and [`patched-bluez.sh`](patched-bluez.sh) builds the package.

### Build it

Once, as root, so that apt offers `bluez`'s source and its build dependencies are installed:

1. In `/etc/apt/sources.list.d/ubuntu.sources`, make each `Types: deb` line `Types: deb deb-src`.
2. Then:
   ```sh
   apt-get update
   apt-get build-dep bluez
   apt-get install devscripts dpkg-dev fakeroot
   ```

Then, as an ordinary user, into a new folder:

```sh
tools/pi/patched-bluez.sh build ~/bluez-build
```

What it does:
- it fetches the newest `bluez` source that apt offers (`apt-get source`), or the version given after the folder;
- it adds the patches to the source's `debian/patches`, and gives the version the suffix `+local1`;
- it builds the packages with `dpkg-buildpackage -b`. On the Pi 5 that took 12 minutes (2026-11-13). Ubuntu's packaging does not run BlueZ's own tests (its `debian/rules` empties `override_dh_auto_test`), so the robot's test on the Pi is what checks the build;
- it ends with the commands that install and hold the packages this machine has installed.

### Install it and hold it

As root, with the files the build named:

```sh
apt-get install ~/bluez-build/bluez_5.85-4ubuntu0.4+local1_arm64.deb
apt-mark hold bluez
```

The package restarts `bluetooth.service` as it installs (its `postinst`, from `dh_installsystemd`). The robot's software does not register again with a BlueZ that restarted, so restart it after, when it runs with the `pi` profile.

`tools/pi/patched-bluez.sh check` then says that the installed `bluez` is the patched build of Ubuntu's newest, and held.

### Notice a new Ubuntu `bluez`

The hold keeps apt and `unattended-upgrades` from replacing the build. `unattended-upgrades` skips held packages, so Ubuntu's fixes to `bluez`, security fixes included, wait for a rebuild. Once Ubuntu publishes a new `bluez`, `tools/pi/patched-bluez.sh check` says that the installed build is not Ubuntu's newest, and exits with status 1.

`check` reads apt's lists, which the Pi refreshes daily (`APT::Periodic::Update-Package-Lists "1"`, run by `apt-daily.timer`; checked 2026-11-13). Then build again into a new folder, and install the build as above. The hold stays.

### When Ubuntu's `bluez` has the fix

The build stops with `Ubuntu's bluez <version> already has <patch>: drop it`. Then:

1. Delete the patch, and its rows in [`../third_party/bluez/README.md`](../third_party/bluez/README.md) and [`THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md).
   - If none is left, delete this section and the script, and note in the dev log that ADR-0020 has ended.
2. On each Pi, as root:
   ```sh
   apt-mark unhold bluez
   apt-get install bluez
   ```
   Ubuntu's version sorts above the patched build.

### In CI

The script asks for no root and nothing of the machine but apt's sources and the build dependencies. The images of [ADR-0014](../../docs/decisions/0014-updates.md) are to be built the same way:
- on arm64, in an Ubuntu 26.04 container prepared as above;
- the image then installs the packages the build made, in place of Ubuntu's.

## The kiosk

The robot's screen is a kiosk: Ubuntu Frame (the `ubuntu-frame` snap) shows Chromium (the `chromium` snap, run as its daemon), which opens the page the robot's software serves. The screen sleeps and wakes with the robot ([ADR-0021](../../docs/decisions/0021-sleep-and-wake.md)):
- while the robot is awake, the page holds a Screen Wake Lock, and Frame keeps the screen on;
- once the robot sleeps and its face has closed its eyes, the page lets the lock go, and Frame turns the screen off 15 s later (`idle-timeout`). The page lets it go too once its link to the robot has been down for a while (`ui/src/settings.js`), and a touch still lights the screen;
- when the robot wakes, the software asks `ai-robot-wake` to light the screen. That helper presses `KEY_WAKEUP` on a keyboard of its own, which has no other key, at most once a second;
- a touch on the dark screen lights it too. Mir passes on no touch from a screen that is off, so the helper reads the touch screens, and presses the key when a touch begins while no display is on. The page reports the key to the robot, which wakes as from a tap.

[`kiosk.sh`](kiosk.sh) sets all of this up from the files in [`kiosk/`](kiosk/):

| File | Installed as | What it does |
|---|---|---|
| `frame.config` | Frame's `config` option | no pointer; the screen off after 15 s without input or a wake lock; the idle-inhibit protocol, which the wake lock needs and Mir does not offer by default |
| `chromium.conf` | a drop-in for `snap.chromium.daemon.service` | Chromium starts after Frame and the robot, once the robot serves its page; it stops and restarts with Frame, and starts again whenever it exits on its own |
| `frame-daemon.conf` | a drop-in for `snap.ubuntu-frame.daemon.service` | Chromium starts whenever Frame starts, as when snapd stops and starts Frame to refresh it: systemd passes a stop or a restart on to Chromium, never a start |
| `ai-robot.service` | `/etc/systemd/system/` | the robot's software, as its user with the `ai-robot-buttons` group added, from this tree, with the profile given |
| `ai-robot-wake.socket` | `/etc/systemd/system/` | the helper's socket, at the robot's `[ports.display_power.helper] path`, for root and the robot's group only |
| `ai-robot-wake.service` | `/etc/systemd/system/` | the helper, as a dynamic user with the `uinput` and `touchscreen` groups only, allowed to write to no device but `/dev/uinput` and to read none but the input devices; its program is copied to `/usr/local/libexec/ai-robot-wake`, where only root may change it |
| `70-ai-robot-uinput.rules` | `/etc/udev/rules.d/` | `/dev/uinput` for root and the `uinput` group |
| `70-ai-robot-touchscreen.rules` | `/etc/udev/rules.d/` | the touch screens for root, and for the `touchscreen` group to read |
| `70-ai-robot-buttons.rules` | `/etc/udev/rules.d/` | the power button for root, and for the `ai-robot-buttons` group to read ([The power button](#the-power-button)) |

The robot's own user leaves the `uinput` and `input` groups, if it was in them: with either, it could type into the kiosk's Chromium, which runs as root without its sandbox.

### Set it up

The robot's software first ([`software/README.md`](../../software/README.md)), and the snaps:

```sh
sudo snap install ubuntu-frame chromium
```

The profile must light the screen through the helper. The `pi` profile does; for another, such as `desktop` on a Pi without the robot's hardware, add this to `software/config/local.toml`:

```toml
[ports.display_power]
adapter = "helper"
```

Then, as the robot's user, in its tree, into a new folder:

```sh
tools/pi/kiosk.sh install pi ~/kiosk
```

It asks for no root:
- it reads the screen's port and the helper's socket from the profile's configuration;
- it writes the files above into the folder, laid out as they go on the machine (`etc/`, `usr/`), and Frame's config option beside them;
- it prints the root commands that create the helper's groups and the power button's, install the files, apply the udev rules, remove the robot's user from `uinput` and `input`, and restart the helper, the robot, Frame and Chromium;
- when the robot's user was in either group, or a process of it still holds one, it prints a last step: end that user's sessions, with `loginctl terminate-user`, or reboot.

Run those commands as root, in their order. Changing Frame's config restarts Frame (its configure hook), and Chromium with it.

The last step is needed because leaving a group reaches no process already running: a login reads the user's groups once (initgroups(3)), and its processes keep them until they end, the user's systemd manager among them. Ending the sessions of the robot's user also ends yours if you are logged in as that user, so `kiosk.sh` never does it on its own.

### Check it

```sh
tools/pi/kiosk.sh check pi
```

It says what differs from what `install` sets up, and exits with status 1 if anything does:
- Frame's config, as Frame's own config file holds it, and the page that Chromium shows, from its command line;
- each installed file, and the helper's copy, against this tree's;
- the groups of the robot's user, and whether any of its processes still holds one; the owner and mode of `/dev/uinput`, of each touch screen and of the power button;
- whether the units run and start at boot.

Run it again after pulling a change to `tools/pi/kiosk/` or to the helper, and `install` again if it reports one. It needs no root either.

## The power button

Two presses of the Pi 5's power button open set-up, and one shuts the robot down cleanly ([ADR-0033](../../docs/decisions/0033-set-up-from-the-power-button.md)). The button is the one on the board, or a switch on its J2 pads; the kernel offers it as the `pwr_button` input device, which sends `KEY_POWER`. The robot reads it, and takes it from logind with a `handle-power-key` inhibitor lock, which it holds while it runs: once the robot stops, or can no longer read the button, logind shuts the Pi down on a press again, as `HandlePowerKey=` says (logind.conf(5), systemd v259, read 2026-12-24).

It needs:
- read access to the button's device. `kiosk.sh install` sets it up: the `ai-robot-buttons` group, the udev rule that gives the device to it, and the group added to the robot's service alone. udev's default rule gives every input device to the `input` group (`50-udev-default.rules`), which may also write events into them and so type into the kiosk; the robot's user stays out of it;
- logind's permission to take the lock, and to shut down from a service: the polkit rule in [`software/README.md`](../../software/README.md). logind lets a process take the lock only from a local session (`org.freedesktop.login1.inhibit-handle-power-key`), and a service has none.

To run the robot by hand, as from SSH, with the kiosk installed, add its user to the group, then log in again:

```sh
sudo usermod -aG ai-robot-buttons "$USER"
```

Check that the robot holds the lock while it runs:

```sh
systemd-inhibit --list
```

lists `ai-robot` for `handle-power-key`. A press then leaves the Pi on, and the robot's log says what it did.

## PipeWire's echo canceller

Without a microphone that cancels its own echo, the robot hears itself: its answers, its chime, and the person's voice in a Drop In. PipeWire's echo canceller, WebRTC's, clears it from whichever microphone and speaker PipeWire offers, and the `pi` profile selects it (`echo_canceller` of `[ports.audio_in]`, [ADR-0032](../../docs/decisions/0032-echo.md)). The canceller must sit in front of both: everything the robot plays goes through its sink, and the robot hears through its source.

As the robot's user, in its tree:

```sh
tools/pi/audio.sh install pi
```

It asks for no root:
- it writes the canceller's PipeWire configuration from `[ports.audio_in.portaudio.pipewire]` of the profile's configuration, into a drop-in of that user's PipeWire (`~/.config/pipewire/pipewire.conf.d/50-ai-robot-echo-cancel.conf`), and restarts that user's PipeWire and WirePlumber;
- it makes the canceller's source and sink PipeWire's default input and output, by name, which WirePlumber remembers;
- when the profile selects no canceller, as with `echo_canceller = "device"` in `software/config/local.toml`, it removes the drop-in instead.

Restart the robot afterwards. Each time its microphones open, the robot asks PipeWire whether the defaults are still the canceller's; when they are not, or when its speaker plays through another device than `"default"` (`[ports.audio_out.portaudio]`), past the canceller, it says so in its log and takes turns with its own voice, as without a canceller. Run `install` again after changing those settings, or after choosing another microphone or speaker in them (`microphones` and `speaker`, PipeWire's node names, which `wpctl status` and `pw-dump` list; empty for PipeWire's choice).
