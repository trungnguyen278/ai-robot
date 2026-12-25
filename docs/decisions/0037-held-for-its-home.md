# 0037 — Held for its home: the robot names its registration, and serves no one while its home holds it

- **Status:** Accepted, 2026-12-25, delegated: the coordinator's brief of 2026-12-25 asks the robot to build the cloud link 3.17 and 3.18, and the review of #96 (can-follow 1) asks that set-up's service refuse a stranger on every path; the choices below were left to the assistant. Decision 3's last sentence, that held is not kept across restarts, superseded by [0038](0038-a-held-robot-keeps-its-hold.md).
- **Date:** 2026-12-25
- **Amends:** [ADR-0015](0015-set-up.md): a robot that its home holds is not bound, and opens set-up only when someone asks, not by itself (decision 3).
- **Amended by:** [ADR-0038](0038-a-held-robot-keeps-its-hold.md): set-up that a held robot opened by itself, before it learnt that its home holds it, closes once it learns it (decision 8).

## Context

- **The cloud link 3.17** ([Held for its home](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/cloud/README.md#held-for-its-home), [ai-platform ADR-0032](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/docs/decisions/0032-a-device-that-lost-its-data-set-up-again.md)): each assertion names, in `registration`, the `jti` of the registration that the device signed last, which it keeps across its restarts and loses with its data. The token endpoint answers `400` `authorization_pending` to a device whose home holds it: one that names another registration than the one that bound it, as after a set-up by someone outside its home. The device held asks again "between half of `reconnect_max` and `reconnect_max`", serves no one, says on its screen, once its set-up session has ended, that it belongs to a home, that a person of that home brings it back or removes it in their app, and that a factory reset makes it a new device, keeps its `server` and its `registration`, and still opens set-up on request. A set-up by a person of its home, or a confirmation in the app, lifts the hold; after `invalid_client`, it has been removed, and offers set-up.
- **SEC-5:** neither side logs an assertion or the `registration` it names.
- **RFC 8628**, §3.5: `authorization_pending` says that "the end user hasn't yet completed the user-interaction steps", and the client "SHOULD repeat the access token request". The spec takes the code for a device that waits for a person, as here.
- **The cloud link 3.18** ([`hello`](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/cloud/README.md#hello)): the cloud ends a resumed session older than both sides with `bye` `newer_version`, and the device connects again for a new session, as after any other reason. Discord's gateway likewise invalidates a session, and its client identifies anew (the spec's sources, read 2026-12-25).
- **The robot before:** a robot not bound refuses everything but set-up (ADR-0022, PROV-3), its binding file keeps its server, whether it is bound and its Drop In setting, and the setup scene of the screen protocol had five states, `closed` saying "Tap to set me up".
- **dbus-fast 5.2.0** (`message_bus.py`, `_process_message` and `_find_message_handler`): the handlers a connection adds run first; dbus-fast then answers `Introspect`, the `Properties` and `Peer` methods and `GetManagedObjects` itself, on any path, `/` included, `GetManagedObjects` with every object and property beneath the path. Set-up's sender check covered its own objects only (#96), so another program could still read them through `/`.

## Decision

1. **The registration is kept with the binding.** Set-up's registration and `ai-robot provision` store its `jti` in the binding file, as `registration`, when they store the server: the robot's data partition, which a factory reset and a recreated partition erase, as the spec asks. A file of before has none, and the robot then names none. A value that is not a non-empty string counts as none, logged without the value. The `Binding` keeps it out of its `repr`, and nothing logs it (SEC-5).
2. **Each assertion names it** (`assertion`, `adapters/websocket/tokens.py`), and only when the robot keeps one: a robot that never registered at 3.17 names none, as a device of 3.16 does.
3. **Held is not bound, and held.** On `400` `authorization_pending`, the link reports `bound` false and `held` true; the cloud module saves the binding unbound, keeping its server and its registration, and tells the other modules (`BindingChanged.held`). Not bound, the robot serves no one, as ADR-0032 of ai-platform has it ("Not bound, it refuses everything but set-up"); its Drop In setting goes back to off and the updates module forgets its owner's choices, as on any unbinding, and the cloud gives the choices back once the hold is lifted. Held is not kept across restarts: the robot learns it again at its first request for a token.
4. **The band is the one of `update_required`** (`_long_wait`): a random wait between half of `reconnect_max` and `reconnect_max`, drawn each time, not the backoff. The spec fixes it in terms of `reconnect_max`, so no new setting.
5. **A held robot still goes on leaving,** before a factory reset: it is still in its home, so its `leave` waits, and the reset goes on after `leave_timeout`, as after any refusal (ADR-0023).
6. **Its screen says so in a new state of the setup scene, `held`:** "I belong to a home", "Ask them to confirm or remove me in the app", "A factory reset makes me a new robot" and "Tap to set me up again", in the catalogs, with the app's words for confirming, removing and the factory reset. A new value of a field keeps the screen protocol at version 1 (protocol/screen/README.md), and a renderer of before draws it as `closed`, "Tap to set me up", which stays true. It is cyan, as `closed` is: a hold is no fault of the robot's, while `unavailable` is orange.
7. **It shows once set-up has ended.** While set-up is open, the code or the session shows. After a registration, `connecting` shows for `bind_timeout`, 120 s, longer than `reconnect_max`, 60 s, within which the app of a person of its home relays the registration: a robot set up by its home is not shown held before the relay.
8. **A held robot does not open set-up by itself,** since a person of its home acts in the app; it opens set-up on a tap, from the settings, on the power button, as a robot not bound does. Removed from its home, after `invalid_client`, it opens set-up by itself, as a robot revoked does.
9. **The robot speaks 3.18.** It handles `bye` `newer_version` as any reason that changes nothing on the robot: a new session after the backoff, logged at `info`, since nothing failed. It already sends again what the cloud lacks before its first `ping`, which follows its `device.changed` (#96).
10. **Set-up's service refuses every method call that BlueZ did not send, on every path,** with `AccessDenied`, before dbus-fast answers anything itself: its connection serves BlueZ alone, as GNOME's Bluetooth agent refuses every caller but BlueZ's owner.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep the hold across restarts | The robot would say that it is held while offline, after its home may have confirmed it; its first request tells it again within seconds of a connection. |
| A setting of its own for the band | The spec sets the band in `reconnect_max`'s terms, the same as `update_required`'s: a second setting could only disagree with it. |
| `held` as a scene of its own | The setup scene already holds what a robot not bound shows, with its priority and its tap; a state of it keeps the screen protocol at version 1. |
| Orange, as `unavailable` | Orange says that something is wrong with the robot; a hold is its home's protection working. |
| Open set-up by itself when held | No one of its home is likely at hand to scan the code, and the person who is gets a code that leads to another hold; a tap opens set-up for a person of its home. |
| Refuse a stranger on the paths set-up exports only (#96) | dbus-fast answers `GetManagedObjects` on `/` with every object beneath it before any check on the robot's paths. |
| Show `held` at once after a registration | A set-up by a person of its home asks before the app relays it, as set-up allows: the screen would say "held" for a set-up that is about to succeed. |

## Consequences

- A robot whose data was lost, or whose card was flashed, and that someone outside its home sets up, gets no token until a person of its home acts, and says so on its screen.
- The binding file gains `registration`; a release before reads past it, and a robot that falls back to such a release names none, and is held once until its home confirms it, as the spec says.
- ai-platform's `Implemented:` lines owe: the robot's 3.17 and 3.18 in the cloud link's, and its set-up 2.5 (review of #96, can-follow 2).

## References

- ai-platform, [the cloud link](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/protocols/cloud/README.md), 3.17 and 3.18 (cloud/v3.18, a65e7d4), and [ADR-0032](https://github.com/trungnguyen278/ai-platform/blob/a65e7d4/docs/decisions/0032-a-device-that-lost-its-data-set-up-again.md).
- [RFC 8628](https://www.rfc-editor.org/rfc/rfc8628), §3.5.
- dbus-fast 5.2.0, `src/dbus_fast/message_bus.py` (read 2026-12-25).
- gnome-bluetooth 47.1, `lib/bluetooth-agent.c`, `handle_method_call`.
- [ADR-0022](0022-a-removed-robot-keeps-its-data.md), [ADR-0023](0023-factory-reset.md), [ADR-0035](0035-set-up-on-a-lost-network.md).
