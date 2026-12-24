# 0033 — Set-up without the touch screen: the power button, a lost network, the app

- **Status:** Accepted.
  - The owner set on 2026-12-23 that the robot assumes no one microphone or speaker ([ADR-0032](0032-echo.md)), and ADR-0019's way into set-up rested on one array's mute button.
  - The coordinator's brief of 2026-12-24 decides the five ways below, from prior art. The technical choices were delegated.
- **Date:** 2026-12-24
- **Supersedes:** [ADR-0019](0019-setup-button.md), wholly.
- **Amends:** [ADR-0015](0015-set-up.md): the owner opens set-up on the robot from its settings panel or with two presses of its power button, and a bound robot that has lost its network opens it by itself once set-up's protocol allows it (decision 3).
- **Amended by:** [ADR-0034](0034-the-words-of-a-refused-shutdown.md): a refused shutdown also shows a notice of the screen's protocol, which says the robot cannot shut down and names what blocks it.
- **Amended by:** [ADR-0035](0035-set-up-on-a-lost-network.md): decisions 1 and 4 are built, on set-up 2.3 and the cloud link 3.16, with the details it decides.

## Context

- **When set-up opens** (set-up 2.2, "When set-up is open"): from start while the robot is not bound, and when the owner asks on the robot. SEC-16 keeps it open "only on request and for a limited time". A bound robot opens it again to join a new Wi-Fi network, after its router or its password changes.
- **Today the robot's only way to ask is its touch screen**, and touch layers fail often (the owner, 2026-10-29). The code stays on the display: a robot whose display is dead goes to repair ([ADR-0019](0019-setup-button.md)).
- **ADR-0019 chose a hold of the XVF3800's mute button.** Since [ADR-0032](0032-echo.md), that array is one option among any microphones, and a robot may have no such button. Its adapter was never built.
- **The holds that ADR-0019 cites are resets**, not ways to open set-up: an Echo Dot's 20 s hold erases its owner's data, and PineVoice's 15 s hold resets its Wi-Fi set-up. Home Assistant Voice PE's 10 s and 22 s holds are a factory reset too.
- **Products that open set-up without their app:**
  - **Vector:** on its charger, a double tap of its back button, which is also its power button, opens pairing with a PIN on its screen;
  - **ESPHome**, which Voice PE runs: Improv starts by itself once Wi-Fi has been lost for `wifi_timeout`, 90 s by default, and stops once Wi-Fi connects again;
  - Apple, Google and Sonos change a device's network through their phone apps only. No source says what they do once their network is lost.
- **A spoken phrase:** no product found opens Wi-Fi set-up from one. Local wake words exist, but the commands after them go to a server, which a robot without its network cannot reach.
- **The Pi 5's power button,** on the board or a normally open switch on its J2 pads, which "perform the same actions":
  - the OS sees it as the `pwr_button` input device, a `gpio-keys` device that sends `KEY_POWER`, debounced for 50 ms, without autorepeat ([Pi 5 notes](../../hardware/components/raspberry-pi-5.md));
  - Raspberry Pi OS Lite shuts down on one press. Its Desktop shuts down on two quick presses;
  - holding it forces the power off, for a time Raspberry Pi does not give: 5 s by a forum user, unverified;
  - logind powers the system off on a press by default (`HandlePowerKey=poweroff`). A `handle-power-key` inhibitor lock in `block` mode stops it from acting, for as long as the lock's descriptor stays open. Taking the lock needs polkit's `org.freedesktop.login1.inhibit-handle-power-key`, which only a local session has by default;
  - a restart of logind keeps the lock: it keeps each lock's state and FIFO in `/run/systemd/inhibit` and opens them again, and drops a lock only once its holder has closed it. logind's own handling of the key refuses a shutdown that a `block` lock on `shutdown` inhibits, as `PowerOff` does.
- **A double press:** Android's `SingleKeyGestureDetector` counts a press as the next of a series when it goes down within the multi-press timeout of the press before it, from one key down to the next. The timeout is 300 ms by default (`ViewConfiguration`), whose comment speaks of the time "between the first tap's up event and the second tap's down event", but the detector compares the presses' down times. It acts on the second press at once, and on a single press once that time has passed after its release. Presses beyond the gesture's count do nothing.
  - The power button's double press, in `GestureLauncherService`, is also 300 ms from one press to the next.
  - Android times each event as the kernel stamped it, on `CLOCK_MONOTONIC`, which its input system asks each device for (`EVIOCSCLOCKID`), not as it reads it.

## Decision

1. **A bound robot that has lost its network opens set-up by itself**, with its code on the display, once it has not reached its saved Wi-Fi for a time, and keeps trying that network meanwhile. The time is a setting of the `setup` module: ESPHome's 90 s.
   - Once the network comes back while set-up is open, set-up closes, as ESPHome's Improv stops. A session that runs goes on, and set-up closes once it ends, as it does when its window has passed: the owner may be giving the robot another network.
   - Set-up's protocol does not allow it yet: its "Opens" row and SEC-16 open set-up only on request. ai-platform changes them first, as set-up 2.3; the robot builds this way after that change.
2. **Two presses of the power button open set-up**, as Vector's double tap opens pairing. The robot reads the button through a `buttons` port, with an `evdev` adapter for the Pi and a simulated one.
   - **The gesture:** a second press that goes down within `double_press` seconds of the first opens set-up at once, and wakes the robot: 0.3 s, Android's, counted from one press to the next as its detector counts. Presses past the second, each within that time of the one before, do nothing.
   - **A single press shuts the robot down cleanly**, as on Raspberry Pi OS Lite, once `double_press` has passed after its release, or as soon as a press comes too late to be its second, since nothing can change it then: through a `shutdown` port, with a `logind` adapter and a simulated one.
   - **The presses are timed as they came:** each event of the `buttons` port carries the time the button changed, on the event loop's clock. The `evdev` adapter asks the kernel for `CLOCK_MONOTONIC` stamps (`EVIOCSCLOCKID`), as Android does, and a device that refuses them is not read. Before acting on a single press whose time has come, the robot takes any press that came as it did: a robot busy past the window's end still counts a second press made within it.
   - **Presses before the robot reads the button:** once the lock is taken, logind no longer acts on the key, so the adapter keeps each press, with its time, until the system module reads it, once every module has started. The presses count by their times: two presses a second apart are two single presses, and the first shuts the robot down as soon as it is read, since its time has passed; two within 0.3 s open set-up.
   - **A shutdown that the system refuses is answered on the screen:** the robot wakes, and its face shows `refused_expression`, `confused`, for `refused_seconds`, the robot's cue without words, as it shows when it cannot talk. Words on the screen would need a scene of the screen's protocol, which does not have one. The robot keeps the key rather than give it back to logind. logind would refuse a shutdown that a lock blocks as well, and with the key given back, two presses would shut the robot down rather than open set-up, the way in that this decision exists for. The board's forced power-off on a hold stays.
   - **No hold has a meaning.** A hold would meet the board's forced power-off, which stays as it is.
   - **The robot takes the key from logind with a `handle-power-key` lock, never with `HandlePowerKey=ignore`.** It holds the lock while its software reads the button, and lets it go once it stops or can no longer read it: logind then shuts the Pi down on a press again.
   - **The Pi's configuration:** a polkit rule lets the robot's user take the lock and shut down from a service; a group of its own, given to the robot's service, reads the button's device through a udev rule, never the `input` group ([tools/pi](../../tools/pi/README.md#the-power-button)).
   - **The buttons are optional:** the robot runs without them, and reads them once they open.
3. **A mute button, such as the XVF3800's, is an adapter of the same `buttons` port**, added when such an array is chosen. Two presses of it open set-up, as the power button's do: a press mutes in the array itself, so two presses leave the microphones as they were. Nothing is built now.
4. **The app's way in:** a bound robot's paired app asks it to open set-up, as Apple, Google and Sonos change their devices' networks through their apps. This is a separate step, which starts with a change to set-up's protocol in ai-platform.
5. **A spoken phrase is rejected:** no product does it, and the commands after a wake word need the network that is lost.

## Alternatives considered

| Alternative | Why not |
|---|---|
| A hold of the power button, with a countdown on the screen | The board forces its power off on a hold, after a time not documented; the holds of other products are resets. A double press stays well short of it. |
| `HandlePowerKey=ignore` in a logind drop-in | The button would no longer shut down a Pi whose software has stopped. The lock gives the key back whenever the robot does not read it. |
| The `input` group for the robot's user | It may also write events into every input device, and so type into the kiosk's Chromium, which runs as root (`evdev_write`). |
| Two quick presses that shut down, as on Raspberry Pi Desktop | Desktop shows a dialog on the first press, which the robot does not have. Lite shuts down on one press, and Vector opens pairing on two. |
| Counting from the first press's release, as `ViewConfiguration`'s comment says | Android's detector, and its power button's double press, count from one press to the next. |
| Timing the presses by when the robot reads them | A robot busy past the window's end shut down on a double press, and presses made while it started, a second apart, opened set-up (the review of #91). |
| Giving the key back to logind once a shutdown is refused | logind refuses a shutdown that a lock blocks as well; with the key back, two presses would shut the robot down, not open set-up. |
| The mute button alone (ADR-0019) | It assumes one array, which the robot no longer does ([ADR-0032](0032-echo.md)). |
| Opening set-up whenever the network is lost, with no time | A short drop of the router would open set-up, against SEC-16's "limited time". |

## Consequences

- Positive:
  - set-up opens without the touch layer and without any audio part: it needs only the Pi and its display;
  - the button still shuts the robot down, by the robot while it runs and by logind otherwise;
  - the same port takes other buttons later, such as a mute button;
  - the presses count as they came, however busy the robot is.
- Negative / accepted trade-offs:
  - a single press shuts down 0.3 s later than logind would;
  - a robot whose software hangs while it holds the lock shuts down only on the forced hold;
  - a press made while the robot starts acts once its software reads the button, seconds later;
  - a refused shutdown shows a face, not why: a scene that says it waits for a change to the screen's protocol;
  - the Pi needs a polkit rule, a group and a udev rule;
  - until ai-platform's set-up 2.3, a robot whose network is lost opens set-up only on the button or the panel.
- Follow-up:
  - ai-platform: set-up 2.3, which opens set-up on a lost network ("Opens", "Closes", SEC-16 and its sentence on a bound device), then the robot's decision 1;
  - ai-platform: the app's way in (decision 4);
  - on the Pi: the forced power-off's hold, measured; the events that the button's device sends on Ubuntu 26.04, and its `CLOCK_MONOTONIC` stamps; the lock under polkit, from the robot's service; the udev rule;
  - the J2 switch, chosen with the shell ([notes](../../hardware/components/pi5-j2-power-button.md)).

## References

Retrieved 2026-12-24:

- Set-up 2.2, [When set-up is open](https://github.com/trungnguyen278/ai-platform/blob/0f5508b/protocols/setup/README.md#when-set-up-is-open), and the cloud link's [requirements](https://github.com/trungnguyen278/ai-platform/blob/0f5508b/protocols/cloud/requirements.md), SEC-16, at ai-platform `0f5508b`.
- [Troubleshooting Vector's connection](https://support.anki.bot/article/104-troubleshooting-vectore28099s-connection), Anki support, article 104.
- ESPHome: [Improv via BLE](https://esphome.io/components/esp32_improv/) (`wifi_timeout`, 90 s), its [source](https://github.com/esphome/esphome/blob/b986bb5682/esphome/components/improv_ble/improv_ble_component.cpp) at `b986bb5682` (`improv_ble`, which stops once Wi-Fi connects), and [Home Assistant Voice PE's firmware](https://github.com/esphome/home-assistant-voice-pe/blob/dev/home-assistant-voice.yaml) (the factory reset's holds).
- Amazon's help: [Reset your Echo Dot](https://digprjsurvey.amazon.com/csad/help/node/GK84VTU42NKF2E8E); [PineVoice](https://pine64.org/documentation/PineVoice/_full/), Pine64.
- Raspberry Pi: [power button](https://github.com/raspberrypi/documentation/blob/df51d428b9/documentation/asciidoc/computers/raspberry-pi/power-button.adoc) at `df51d428b9`; [the forced power-off's hold](https://forums.raspberrypi.com/viewtopic.php?t=365889), forums, 2024-02-17 (secondary); Ubuntu's [`bcm2712-rpi-5-b.dts`](https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-raspi/+git/resolute/plain/arch/arm64/boot/dts/broadcom/bcm2712-rpi-5-b.dts?h=Ubuntu-raspi-7.0.0-1022.22) at `Ubuntu-raspi-7.0.0-1022.22`.
- systemd v259: [logind.conf(5)](https://github.com/systemd/systemd/blob/v259/man/logind.conf.xml), [org.freedesktop.login1(5)](https://github.com/systemd/systemd/blob/v259/man/org.freedesktop.login1.xml) (`Inhibit`, `PowerOff`, `CanPowerOff`), and [logind's polkit policy](https://github.com/systemd/systemd/blob/v259/src/login/org.freedesktop.login1.policy).
- Android, frameworks/base at `1cdfff5`: [`SingleKeyGestureDetector`](https://android.googlesource.com/platform/frameworks/base/+/1cdfff5/services/core/java/com/android/server/policy/SingleKeyGestureDetector.java) (lines 282-323 and 379-386), [`GestureLauncherService`](https://android.googlesource.com/platform/frameworks/base/+/1cdfff5/services/core/java/com/android/server/GestureLauncherService.java) (`CAMERA_POWER_DOUBLE_TAP_MAX_TIME_MS`, lines 535-591) and [`ViewConfiguration`](https://android.googlesource.com/platform/frameworks/base/+/1cdfff5/core/java/android/view/ViewConfiguration.java) (`DEFAULT_MULTI_PRESS_TIMEOUT`); frameworks/native at `4f463a6b1de9`, [`EventHub.cpp`](https://android.googlesource.com/platform/frameworks/native/+/4f463a6b1de9198963dc6aff74154a504ba3f8f6/services/inputflinger/reader/EventHub.cpp) (`EVIOCSCLOCKID`, `processEventTimestamp`).
- Linux v7.0: [`drivers/input/evdev.c`](https://github.com/torvalds/linux/blob/v7.0/drivers/input/evdev.c) (`evdev_set_clk_type`) and [`include/uapi/linux/input.h`](https://github.com/torvalds/linux/blob/v7.0/include/uapi/linux/input.h) (`EVIOCSCLOCKID`). CPython 3.13.0: [`Python/pytime.c`](https://github.com/python/cpython/blob/v3.13.0/Python/pytime.c) (`time.monotonic` on `CLOCK_MONOTONIC`) and [`Lib/asyncio/base_events.py`](https://github.com/python/cpython/blob/v3.13.0/Lib/asyncio/base_events.py) (`loop.time()`).
- systemd v259: [`logind-inhibit.c`](https://github.com/systemd/systemd/blob/v259/src/login/logind-inhibit.c) (a lock kept across a restart) and [`logind-action.c`](https://github.com/systemd/systemd/blob/v259/src/login/logind-action.c) (the key's handling, refused by a `block` lock).
