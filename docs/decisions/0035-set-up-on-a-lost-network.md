# 0035 — Set-up on a lost network and from the app: the robot's side of set-up 2.3

- **Status:** Accepted, 2026-12-24, delegated: the coordinator's brief of 2026-12-24 asks the robot to build set-up 2.3 and the cloud link 3.16 ([ai-platform ADR-0029](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/docs/decisions/0029-opening-set-up-again.md)), and leaves the details below to the developer.
- **Date:** 2026-12-24
- **Amends:** [ADR-0033](0033-set-up-from-the-power-button.md): its decisions 1 and 4 are built, as below.

## Context

- **Set-up 2.3** ([When set-up is open](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/protocols/setup/README.md#when-set-up-is-open), ai-platform `7c61a9f`, read 2026-12-24):
  - a device already bound opens set-up by itself once it has reached none of its networks for `network_lost`, counted from when it started or lost them;
  - while the loss lasts, `window` does not close it, however it opened; it closes once the device is on one of its networks again, unless a request's `window` still runs, and a session that runs goes on;
  - after `attempts` failed attempts in the windows it opened by itself, counted across them and kept across restarts, it opens by itself no more until someone asks, on the device or from the app, or a session ends in `finish`; after `finish`, it counts `network_lost` again;
  - after a cancel on the device, it waits until it has been on one of its networks and lost them again.
- **The cloud link 3.16** ([Opening set-up](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/protocols/cloud/README.md#opening-set-up)): the cloud relays the app's `:openSetup` as `setup.open`. The device opens set-up as when someone asks on it, with a new code and its own `window`; already open, it keeps its code and window and answers the same. It reports `setup`, `{"open": …}`, in its `hello` and in `device.changed`; a device without it answers `not_supported`.
- **ADR-0033, decision 1:** the loss is of the robot's saved Wi-Fi. Its set-up screen has no cancel: set-up ends on its window, on `finish` and after `attempts` wrong codes.
- **The robot's network port** answers `status()` with `connected`, `connecting` or `disconnected`. NetworkManager says a device changed through `StateChanged` signals, which can come faster than the robot reads them.

## Decision

1. **On one of its networks** means the robot's Wi-Fi is `connected`, as NetworkManager's `ACTIVATED`; `connecting` counts as lost, as ESPHome's `wifi_timeout` runs until Wi-Fi connects. A network service that does not answer changes nothing: the robot keeps what it last knew.
2. **The network port says when it may have changed** (`changed()`), a hint after which the robot reads `status()` again; changes that come together may be said once. So no rule waits for a short change, such as a network that came back and went again: once set-up closes on a session's end (`finish`, or `attempts` spent) while the network is lost, `network_lost` counts again from then.
3. **The windows:**
   - set-up open by itself has no `window`; it closes once the network is back, unless a session runs;
   - a window asked for (the settings panel, the power button, the app) keeps its `window`, and closes once that has passed and the network is back; while the network is lost, it stays open past its `window`, as set-up 2.3 says of every window;
   - only a bound robot (`bound` true) holds set-up open on a lost network: one not bound, or whose binding is not known, keeps `window`, as before.
4. **The failures** in the windows set-up opened by itself count across them, in a new port, `setup_record`: a JSON file in the robot's state directory, `~/.local/state/ai-robot/setup.json`, which the factory reset erases with that directory. A file that cannot be read counts from zero, and is logged, as after someone asked. The failures of a window asked for count only in it, as before; once that window closes while the network is lost, set-up opens by itself `network_lost` later.
5. **Someone asks** when they ask on the robot or from the app: either sets the count back to zero. On the robot, a request opens set-up, or gives the one open its `window` again, as before. From the app (`setup.open`):
   - closed, set-up opens with a new code and its `window`;
   - open, on a request or by itself, it keeps its code and its window, as the cloud link 3.16 says: set-up open by itself still closes once the network is back;
   - either way it answers `setup` as it then is; one that cannot open answers `{"open": false}`.
   The answer is the `device.changed` that says set-up opened, with `reply_to`, as in `setup-open.json`: one message, not two.
6. **One set-up, whoever opens it.** The panel, the power button (ADR-0033, decision 2), the app and the lost network all open the same set-up, with one code, one window and one session at a time; the panel and the power button count as asking on the robot.
7. **The cancel rule has nothing to act on:** the robot has no cancel.
8. **The setting** `network_lost` is in `[modules.setup]` of `config/base.toml`, 90 s, ESPHome's `wifi_timeout`, as ADR-0033 chose it. The simulated robot starts on its simulated network (`connected` of `[ports.network.sim]`), so that, bound by default, it opens nothing by itself.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Waiting for the network's return before opening set-up by itself again, after a request's window spent while lost | The robot reads its network through a hint that may say a return and a new loss once (decision 2), and would then wait for good; a test met it. |
| Counting `connecting` as on a network | A robot that tries a network it cannot reach is not on it; ESPHome's `wifi_timeout` runs until Wi-Fi connects. |
| Keeping the count in the binding's file | It is the binding's, and a binding written for a count would risk the binding. A port of its own, as the update record's, keeps them apart. |
| Keeping set-up open by itself on the app's request, with no window | The network's return would close it under the person who asked from the app and is on their way to the robot. |
| Answering `setup.open` before set-up's change, then the change | The example sends one `device.changed` with `reply_to`; two would also tell the app twice. |

## Consequences

- Positive:
  - a robot whose router or password changed opens set-up by itself, and a person of its home opens it from the app, without the touch screen;
  - failures in windows opened by itself are bounded across restarts, as SEC-16 asks.
- Negative / accepted trade-offs:
  - a robot whose network flaps faster than the robot reads it may count a loss from a later time than it began;
  - the NetworkManager adapter's change hint is tested against the fake NetworkManager only, on Linux.
- Follow-up:
  - on the Pi: a router turned off, set-up open 90 s later and closed once it is back; the record's file across a restart.

## References

Retrieved 2026-12-24, at ai-platform `7c61a9f` (app/v1.20):

- Set-up 2.3, [When set-up is open](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/protocols/setup/README.md#when-set-up-is-open).
- The cloud link 3.16, [Opening set-up](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/protocols/cloud/README.md#opening-set-up), and its example `setup-open.json`.
- [ai-platform ADR-0029](https://github.com/trungnguyen278/ai-platform/blob/7c61a9f/docs/decisions/0029-opening-set-up-again.md), and ESPHome's `wifi_timeout`, as it cites it.
