# Screen protocol

Between the robot software (`software/`: the `screen` module and the `web` adapter of its `screen` port) and the screen renderer (`ui/`: a page in a browser). Version **1** ([ADR-0006](../../docs/decisions/0006-screen-renderer.md)).

The software decides **what** the screen shows; the renderer decides **how**. The renderer runs the animation on its own (transitions, blinking, glances, breathing), so the face stays alive while the software is busy, and it lays the face out for whatever screen it runs on. The software therefore sends changes, never frames.

[`vocabulary.json`](vocabulary.json) holds the version, the expressions and scenes every renderer must draw, the data each scene takes (types, allowed values, lengths in characters, and the fields it needs, `required`), the notices and the data each takes, the colour names, and the kinds of items a panel holds. Both sides test against it (`software/tests/test_screen.py`, `test_system.py`, `test_web_screen.py`; `ui/tests/runtime.js`).

The renderer also plays a start-up animation of its own when a page opens (the `boot` scene), before it shows the software's state; it is not part of the protocol.

## Connection

- The software serves the renderer's files at `http://<host>:<port>/` (the page `screen.html` at `/`) and the WebSocket at `/ws` on the same address. The page connects to the address it was loaded from. The software refuses a connection from a page of another site, which its browser names in `Origin` (RFC 6455, 4.1), with 403: that page would drive the robot as the owner's finger does.
- The software answers, on every path, only to the host names it knows: an IP address, `localhost` and the names under it (RFC 6761, 6.3), the computer's own mDNS name (`<hostname>.local`, unless it listens on a loopback address only), the name it listens on, and those its `allowed_hosts` setting lists. Any other name gets 403: a page of another site whose name points at the robot's address (DNS rebinding) would otherwise be the screen's own page, with its `Origin` matching its `Host`. Vite's `server.allowedHosts` decides so too. A request is for the host its target names when the target is a whole URL, as a client sends to a proxy, or else for its `Host` (RFC 9112, 3.2.2), and `Origin` is compared with that same host; a request that names none is no browser's, and is for the address it reached.
- Every answer says `Content-Security-Policy: frame-ancestors 'none'` and `X-Frame-Options: DENY`: no page shows the screen in a frame, where another site could lay it under a decoy and have the owner's finger drive the robot (clickjacking).
- Each WebSocket text frame carries one JSON object with a `type`. A side ignores types and fields it does not know, so either side can add optional fields without breaking the other.
- Several pages may connect at once (the robot's screen and a developer's browser); each receives every message.
- The software sends the whole state when a page connects and whenever it changes, and again, unchanged, when a panel is asked for again ([Panels](#panels)). A page that connects before the software has a state receives only `hello`, and the state when there is one. The page keeps no history: if the connection drops, it keeps animating the last state until the screen is dark ([ADR-0021](../../docs/decisions/0021-sleep-and-wake.md)), and reconnects, with growing delays up to 5 s.
- Numbers are finite (JSON has no NaN or infinity), and data is plain JSON: strings, numbers, booleans, null, arrays and objects with string keys. The software checks scene data when a request is made, not when it is sent.
- The software reads each of the page's frames as JSON that every side can hold ([ai-platform's ADR-0014](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0014-json-every-side-can-hold.md)): a frame that is not, such as one nested deeper than 64, it logs and ignores, and the page stays connected.

## Software → renderer

### `hello`

Sent first, on every connection.

```json
{"type": "hello", "protocol": 1, "revision": "45dbb837332b4e9c", "time": 1792130400.25}
```

| Field | Meaning |
|---|---|
| `protocol` | The version. A renderer that speaks another one logs it and carries on with what it understands. |
| `revision` | A fingerprint of the renderer's files as the software serves them. A page that sees it change between two connections reloads itself, so that a software update never leaves an old page running. |
| `time` | The software's clock, in Unix seconds. The renderer reads the times it is sent (a timer's end) and shows the time of day on this clock, in the robot's time zone (`state`'s `time_zone`), so a browser on another device agrees with the robot. |

### `state`

What to show. Sent on connection and on every change, with the software's `time` as in `hello`.

```json
{"type": "state",
 "face": {"expression": "listening", "tone": null},
 "scene": {"name": "weather", "data": {"condition": "rain", "temperature": 18}},
 "status": {"battery": 82.0, "charging": false, "low": false, "muted": false},
 "panel": null,
 "notice": null,
 "asleep": false,
 "languages": ["vi", "en"],
 "time_zone": "Asia/Ho_Chi_Minh",
 "time": 1792130401.5}
```

| Field | Meaning |
|---|---|
| `face.expression` | An expression of the vocabulary. The renderer blends into it from wherever the face is; an unknown name shows `neutral`. |
| `face.tone` | A colour of the vocabulary, or `null` for the expression's own. |
| `scene` | A scene of the vocabulary and its data, or `null` for none. The scene fills the screen while the face, keeping its expression, watches from a corner. New data for the scene on screen updates it without starting it again; an unknown name shows no scene. Optional: a missing field means `null`. |
| `status.battery` | Battery charge in percent, from 0 to 100, or `null` if unknown. |
| `status.charging` | `true`, `false`, or `null` if unknown. |
| `status.low` | `true` when the robot judges the battery low (the renderer shows it in red), `false`, or `null` if unknown. Optional: a missing field means `null`. The robot decides, by its own threshold; the renderer has none. |
| `status.muted` | `true` while the microphones are off: the status row shows it. `false`, or `null` if unknown. Optional: a missing field means `null`. |
| `panel` | An interactive panel over the face, such as the settings ([Panels](#panels)), or `null` for none. Optional: a missing field means `null`. |
| `notice` | A short message over the face, such as why the robot cannot shut down ([Notices](#notices)), or `null` for none. Optional: a missing field means `null`. |
| `asleep` | `true` while the robot sleeps ([Sleep](#sleep)), else `false`. Optional: a missing field means `false`. |
| `languages` | The robot's languages, BCP 47 tags in the owner's order ([ai-platform ADR-0002](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0002-languages.md)). The renderer writes each text in the first of them that has it, then in English, and formats dates and times by the language it writes in. Optional: a missing field, or one without a well-formed tag, means the page's own, its browser's languages; the software sends it once the robot's `system` module tells them. |
| `time_zone` | The robot's time zone, an IANA name, in which the renderer shows the time of day and dates. Optional: a missing field, or a zone its browser does not know, means the page's own; the software sends it with `languages`. |

The scenes and their data:

| Scene | Data |
|---|---|
| `charging` | none: shows the battery from `status`. The software shows it for a few seconds when the robot is plugged in, which only the robot knows. |
| `clock` | none: the time of day on the software's clock, in the robot's time zone and language |
| `drop_in` | `name` (optional, up to 100 characters): the person of the home who dropped in, from the app, through the cloud link's Drop In. It shows from before the microphone opens until the Drop In ends, and says that a touch ends it. See [ADR-0031](../../docs/decisions/0031-drop-in-chime-and-sign.md). |
| `reset` | `state`: `leaving` (the robot leaves its home, so that the app no longer lists it), `not_left` (it could not, being offline: the owner must remove it in the app, and it erases itself anyway a few seconds later), `erasing` or `refused` (the system cannot reset the robot now, and nothing was changed: the owner may try again later; it shows for a few seconds). See [ADR-0023](../../docs/decisions/0023-factory-reset.md) and [ADR-0028](../../docs/decisions/0028-a-second-reset-goes-on.md). |
| `setup` | `state`: `code` (the code and its QR code), `connected` (an app is setting the robot up), `connecting` (set up, waiting for the server), `closed` (not set up: a tap opens set-up) or `unavailable` (set-up cannot open, since a part inside the robot is not responding: it says to turn the robot off and on again, and that it needs service if this keeps happening. It stays on a robot that is not set up, and shows for a few seconds on one that is, when its owner asks for set-up; [ADR-0026](../../docs/decisions/0026-a-reset-clears-the-tpm.md), decision 7) or `held` (its home holds it, as after a set-up by someone outside that home: it says that it belongs to a home, that a person there confirms or removes it in their app, that a factory reset makes it a new robot, and that a tap opens set-up; [ADR-0037](../../docs/decisions/0037-held-for-its-home.md)). With `code`: `code` (8 digits), `discriminator` (4 hexadecimal digits) and `link` (what the QR code holds, up to 256 characters). See the [set-up protocol](https://github.com/trungnguyen278/ai-platform/blob/main/protocols/setup/README.md), in ai-platform. |
| `timer` | `ends_at` (Unix time in seconds, on the software's clock, when it rings), `duration` (seconds), `label` (optional, up to 16 characters). The renderer counts down on its own, so the timer is sent once; at zero it pulses until the scene is taken away. It makes no sound: the module that runs the robot's timers shows it, and rings. The robot has no such module yet. |
| `weather` | `condition` (`clear`, `partly-cloudy`, `cloudy`, `rain`, `storm`, `snow`, `fog`), `temperature`, `unit` (`C` or `F`), `night` (optional, `true` for the moon), `place` (optional, up to 18 characters). Its data are real measurements, or a forecast, that the caller has, never an estimate. |

A scene marked `robot_only` in the vocabulary, `setup`, `reset`, `drop_in`, `charging` and `timer`, is the robot's own: the cloud is not offered it and cannot ask for it, so that a set-up code, a reset, a Drop In's sign, a charging battery or a timer on the screen is always the robot's. Drawn for the cloud, a battery would fill up on a robot that is not plugged in, and a timer would count down and never ring.

The cloud is offered a tool for each other scene, `screen.show_clock` and `screen.show_weather`, whose arguments are the scene's data, and `seconds`, how long it shows: a scene offered to the cloud has no field of that name. The software refuses the cloud a scene without the fields that the vocabulary lists in `required`. `screen.clear_scene` takes the cloud's scene away.

A scene with `keeps_awake_until` in the vocabulary, `timer`, keeps the robot awake while it shows, as something going on, until the time in the field of its data that `keeps_awake_until` names: the timer's `ends_at`, when it rings. The software does not put the robot to sleep under it before then, and counts from then on: a timer left ringing lets the robot sleep a whole "Sleep after" later. A scene whose field is missing, is not a number, or names a time passed, does not keep the robot awake.

A renderer draws a scene even with missing or malformed data, with placeholders (a timer without `ends_at` shows `--:--`). A scene asked for again with new data is updated in place, without starting over.

### Sleep

The software decides when the robot sleeps, and says so with `asleep` ([ADR-0021](../../docs/decisions/0021-sleep-and-wake.md)).

- While `asleep` is `false`, a renderer that is the robot's screen holds a [Screen Wake Lock](https://www.w3.org/TR/screen-wake-lock/), so that the system keeps the screen on. It asks for it again whenever the page shows again.
- When `asleep` turns `true`, the face grows sleepy and then closes its eyes, with an expression of the renderer's own (`asleep`, outside the vocabulary). Then the renderer releases the lock, and the system turns the screen off a while later.
- While asleep, `face`, `scene`, `panel` and `notice` are kept but not shown.
- When `asleep` turns `false`, the face, scene, panel and notice show again, and the lock is held again.

A tap on a sleeping robot only wakes it: the software does not act on it. A tap on a dark screen does not reach the page at all: the robot's kiosk lights the screen with a key instead, and the page reports it as `wake`. The software also lights a dark screen itself when the robot wakes from anything else, such as its wake word, and when a page sends `ready` while the robot is awake.

### Panels

A panel is a screen the owner acts on, drawn over the face: the settings, for one ([ADR-0016](../../docs/decisions/0016-settings.md)). The software describes it, as data; the renderer draws it, and reports what the owner does (`action`, `close`). The renderer keeps no state of its own beyond what is on screen.

```json
{"name": "settings", "title": "Settings", "sections": [
  {"title": "Sound", "items": [
    {"id": "voice.volume", "kind": "slider", "label": "Volume", "value": 80,
     "min": 0, "max": 100, "step": 5, "unit": "%"},
    {"id": "voice.microphones", "kind": "toggle", "label": "Microphones", "value": true,
     "help": "Off, the robot hears nothing"}]},
  {"title": "What the cloud may do", "items": [
    {"id": "cloud.physical", "kind": "toggle", "label": "Move the robot", "value": false,
     "confirm": "Let the cloud move the robot?"}]},
  {"title": "Wi-Fi and app", "items": [
    {"id": "setup.start", "kind": "button", "label": "Set up with the app"},
    {"id": "setup.network", "kind": "info", "label": "Wi-Fi", "value": "Home, connected"}]}]}
```

| Field | Meaning |
|---|---|
| `name` | Which panel. Actions name it. |
| `title` | Shown at its top. |
| `sections` | Its sections, in order: each a `title` and its `items`, in order. |
| `items[].id` | What an action names; unique in the panel. |
| `items[].kind` | `toggle` (on or off), `slider` (a number between two bounds), `choice` (one of several), `button` (an action), or `info` (a line to read). |
| `items[].label` | Its title. |
| `items[].help` | A line under the label. Optional. |
| `items[].value` | A toggle's boolean, a slider's number, the value of the choice made, or an info's text. A button has none. |
| `items[].min`, `max`, `step` | A slider's bounds and step. |
| `items[].unit` | Shown after a slider's value, such as `%`. Optional. |
| `items[].choices` | A choice's options: each a `value` and a `label`. |
| `items[].confirm` | A question the renderer asks before it switches a toggle on, or before a button acts. Optional. |
| `items[].confirm_lines` | Lines the renderer shows under the question, such as what an action erases. Optional, with `confirm` only. |
| `items[].confirm_label` | The label of the answer that goes ahead, such as `Erase`; `Yes` without it. Cancel is always the other answer. Optional, with `confirm` only. |

- The renderer shows the panel while `state.panel` is not `null`, over the face, which keeps animating. A panel sent again with the same `name` is updated in place, where the owner left it.
- A change shows at once. A state that takes it shows the panel with the new value; when the robot refuses it, the software sends the panel again as it is, even if nothing else changed, and the value goes back. While the owner drags a slider, the renderer leaves the slider where the finger is.
- While the connection is down, the renderer hides the panel, since nothing done on it would reach the robot; the state sent on reconnection shows it again if it is still open.
- Touch targets are at least 48 pixels high.
- After a while without a touch (the renderer's setting, a minute as shipped), the renderer closes the panel itself, with `close`.

### Notices

A notice is a short message over the face: a title and a few lines, which the software shows for a time and then takes away, such as why the robot cannot shut down ([ADR-0034](../../docs/decisions/0034-the-words-of-a-refused-shutdown.md)). The software names the notice and gives its data; the renderer writes its words, in the robot's languages, as it writes a scene's.

```json
{"name": "shutdown_refused", "data": {
  "blockers": [
    {"who": "Backup", "why": "Copying the photos to the server"},
    {"reason": "power_key"}],
  "more": 2}}
```

| Field | Meaning |
|---|---|
| `name` | A notice of the vocabulary. An unknown name shows no notice. |
| `data` | Its data, as the vocabulary lists it. Optional: a missing field means `{}`. |

- The renderer shows the notice at the top of the screen, where GNOME shows its notifications, over the face, the scene and a panel. It takes no touch: a tap lands on what lies under it.
- The software takes the notice away once its time has passed, with a state without it; the renderer does not time it. A notice sent again is updated in place.
- While the connection is down, the renderer hides the notice, since the software could no longer take it away; the state sent on reconnection shows it again if it still stands.
- A renderer draws a notice even with missing or malformed data, as it draws a scene: an item of a list that it cannot read is left out.
- Every notice is the robot's own: the cloud cannot ask for one. The software sends none over a Drop In's sign, which shows alone ([ADR-0031](../../docs/decisions/0031-drop-in-chime-and-sign.md)).

The notices and their data:

| Notice | Data |
|---|---|
| `shutdown_refused` | `blockers` (optional): the programs that block the shutdown, in the order the system lists them, up to the robot's count. Each is another program's lock, with `who` (up to 64 characters) and `why` (up to 160, empty if it gave none) as it gave them, or one of the robot's own, with its `reason` (`power_key`), whose words are the renderer's. `more` (optional, a whole number): how many more block it. The renderer writes "Cannot shut down", then, in KDE Plasma's two forms, "*who* is currently blocking shutdown: *why*" when one blocks it, or "The following applications are currently blocking shutdown:" and a "*who*: *why*" line for each when several do, then how many more; with none named, that something on the robot is preventing it. The software sends it too when the system does not answer the shutdown, with none named. |

### `look`

Where the eyes look. Sent on connection and on every change.

```json
{"type": "look", "target": {"x": 0.4, "y": -0.2}}
{"type": "look", "target": null}
```

`x` and `y` go from -1 to 1 across the screen as one faces it: (-1, -1) is the top left corner, (0, 0) straight ahead. `null` lets the eyes roam on their own.

### `voice`

The loudness of the voice the face reacts to, from 0 to 1: the person's voice while the robot listens; the robot's own voice while it speaks, once that is measured. Sent up to 25 times a second while it changes, then 0. The renderer treats a level older than half a second as silence.

```json
{"type": "voice", "level": 0.42}
```

## Renderer → software

### `ready`

Sent on every connection, after it opens.

```json
{"type": "ready", "protocol": 1, "width": 1024, "height": 600, "shape": "rect",
 "expressions": ["neutral", "listening", "…"], "scenes": ["boot", "clock", "…"],
 "notices": ["shutdown_refused"]}
```

`width` and `height` are in CSS pixels; `shape` is `rect` or `round`. `expressions`, `scenes` and `notices` list every expression, scene and notice the renderer can draw, which may be more than the vocabulary requires. The software warns when it asks for one that no connected page knows.

### `touch`

A tap on the screen, as fractions of its width and height from the top left corner.

```json
{"type": "touch", "x": 0.42, "y": 0.61}
```

### `hold`

A press held still on the face for the renderer's hold time (3 s as shipped), where it began. The press was already reported as a `touch` when it began. The robot opens its settings on it.

```json
{"type": "hold", "x": 0.42, "y": 0.61}
```

### `wake`

A touch lit the dark screen, while the robot sleeps. The robot's compositor passes on no touch from a screen that is off, so the kiosk presses the key that lights it, and the page reports that key (`KeyboardEvent.code` `"WakeUp"`) instead of a `touch` ([ADR-0021](../../docs/decisions/0021-sleep-and-wake.md)). The robot wakes as from a tap, and does nothing else. A renderer sends it only while `asleep` is `true`: awake, the software lit the screen itself.

```json
{"type": "wake"}
```

### `action`

The owner acted on an item of a panel: switched a toggle, released a slider, made a choice (`value`, as the item takes it), or pressed a button (no `value`), after confirming if the item asks.

```json
{"type": "action", "panel": "settings", "item": "voice.volume", "value": 60}
{"type": "action", "panel": "settings", "item": "setup.start"}
```

### `close`

The owner closed a panel, or left it untouched for a while.

```json
{"type": "close", "panel": "settings"}
```

## Changing the protocol

Adding an optional field, a message type, an expression or a new value of a scene's field keeps the version: update this file and `vocabulary.json`, then both sides, in the same pull request. The renderer reads a value it does not know as another of that field's, which its scene's file names, so an older page shows something less exact and never breaks; and none stays, since a page loads itself again when the software serves another `revision`. Changing or removing something either side relies on raises the version in `vocabulary.json`, `PROTOCOL` in `software/src/ai_robot/adapters/web/screen.py` and `PROTOCOL` in `ui/src/link.js`.
