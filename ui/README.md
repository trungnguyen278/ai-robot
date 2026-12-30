# ui/ — the robot's screen

> **Status:** the face works on any screen and the robot software drives it: 14 expressions, 8 scenes (clock, weather, timer, charging, set-up, the factory reset, start-up, a Drop In) and the settings panel. 30 of the previous library's 33 scene categories are still to port. Architecture: [ADR-0006](../docs/decisions/0006-screen-renderer.md).

The renderer that draws the robot's face. On the robot, a full-screen browser shows `screen.html`, served and driven by the robot software over the [screen protocol](../protocol/screen/README.md). The software says **what** to show: an expression, a scene, the gaze, the voice level, the battery, and panels such as the settings. The renderer decides **how**: it blends from one expression to the next and keeps the face alive on its own, with blinking, glances and breathing. A scene (the time, the weather, a timer…) fills the screen while the face watches from a corner, keeping its expression. A panel is drawn in HTML over the face, and the owner works it by touch ([ADR-0016](../docs/decisions/0016-settings.md)); a press held still on the face asks the robot for its settings.

Plain JavaScript modules drawing on a 2D canvas: no build step, no framework, nothing to install. The same files run on the robot, in any browser and in the tests. For hosts that refuse separate script files, such as a claude.ai Artifact, `tools/single_file.py` inlines them into one page.

When the robot's page opens, it plays its start-up (a line of light opening into the eyes) to the end before it shows the software's state. It reloads itself when the software serves a new revision of these files, and shows the time on the software's clock. It writes its texts in the robot's languages and shows the time of day in the robot's time zone, both of which the software sends; without them, the browser's own.

## See it

The pages load JavaScript modules, which browsers refuse from `file://`, so serve the repository over HTTP:

```sh
python3 -m http.server 8771
```

Port 8771 sits beside the robot's screen (8770), and leaves 8000 to ai-cloud's `api`, which a developer runs on the same computer to try the robot with its cloud ([software/](../software/README.md#the-cloud)).

- <http://localhost:8771/ui/> — the **studio**: every expression and scene on any screen, driven by hand (expression, scene and its data, colour, the robot's language and time zone, gaze, voice, life layers, slow motion, the status row), and the settings panel at the screen's own size. `#happy`, `#weather` or `#round-360` at the end of the address opens it on that expression, scene or screen.
- <http://localhost:8771/ui/tests/runtime.html> — the tests, and every expression and scene side by side. They read ai-platform's catalog tests and vectors from `platform/` (`git submodule update --init`), and the folders from the server's listings, which `http.server` gives.

To take the studio elsewhere, build it as one file that opens without a server, from disk or attached to a message (`--fragment` leaves out the document skeleton, for hosts that add their own, such as claude.ai Artifacts). Modules must then keep to the import and export forms the tool's header lists; CI runs the tests on a one-file build of their page to check it:

```sh
python3 ui/tools/single_file.py --out studio.html
```

With the robot software running (`ai-robot --profile desktop`, see [software/](../software/README.md)), its screen is at <http://127.0.0.1:8770/>. On the robot, Ubuntu Frame shows that address in Chromium, in kiosk mode ([ADR-0017](../docs/decisions/0017-ros-2.md); [a web kiosk with Ubuntu Frame](https://ubuntu.com/frame/docs/26/tutorial/make-a-secure-ubuntu-web-kiosk/)). Chromium is also the engine that runs the tests below. Add `#round` to the address on a round display.

## How it fits together

```text
software ──state, look, voice──▶ link.js ──▶ animator.js ──▶ draw.js ──▶ canvas
         ◀─ready, touch, hold, wake │                │
         ◀──action, close──────┐    │   expressions.js · motions.js · effects.js · pose.js · scenes/
                               │    ▼
                               └─ panel.js: panels in HTML, over the canvas
```

| File | Role |
|---|---|
| `src/pose.js` | The face model: two eyes (size, corners, lids, pupils, brows) and a mouth, all numbers |
| `src/expressions.js` | Expressions as data: the numbers that differ from rest, a colour, a motion, an effect, how much life |
| `src/motions.js` | What gives an expression its movement: bounce, sway, shake, droop… |
| `src/effects.js` | What an expression draws around the eyes: hearts, a tear, Zzz… |
| `src/scenes/` | Scenes: one file each (`clock.js`, `weather.js`, `timer.js`, `charging.js`, `setup.js`, `reset.js`, `boot.js`, `drop_in.js`), the registry with `sceneTone`/`sceneSlot` (`index.js`), and shared tools (`kit.js`: the face's corner, time, the battery, shapes, a spinner, a cache for static drawing) |
| `src/text.js`, `src/math.js` | Text (one font, steady digits, text that shrinks to its room, cutting by characters) and small maths shared by every module |
| `src/catalog.js`, `locales/` | Every text the screen writes, from Unicode MessageFormat 2 messages, one catalog per language (`en.json`, the source, and `vi.json`), looked up along the robot's languages, then English; dates and times from CLDR, in the robot's time zone ([ai-platform's catalogs](https://github.com/trungnguyen278/ai-platform/blob/main/catalogs/README.md)) |
| `src/names.js` | What the screen shows of a value people wrote, such as a name: without the characters that could turn the text around it ([ai-platform ADR-0021](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0021-values-people-write.md)) |
| `src/animator.js` | Blends expressions and scenes over time, moves the face to a scene's corner, and adds the life layers: breathing, glances, gaze, voice, blinking |
| `src/draw.js` | Draws a frame: scenes, face, glow, effects, status row |
| `src/layout.js` | Fits the face to any screen size and shape; the studio's screen profiles |
| `src/player.js` | Runs an animator on a canvas, at the display's refresh rate; its clock holds back a slow frame, while real time, kept apart, times the software's voice levels |
| `src/link.js` | The screen protocol: applies the software's messages, reports the page, its taps and holds, what the owner does on a panel, and a touch that lit the dark screen while the robot slept (`wake`, [ADR-0021](../docs/decisions/0021-sleep-and-wake.md)) |
| `src/sleep.js` | The robot's sleep on the page: a Screen Wake Lock while the robot is awake; asleep, a sleepy face, closed eyes, and then the lock let go so that the screen turns off; the lock let go too once the link has been down for `grace`; once the kiosk has turned the screen off (`dark`), no frames until a touch or the wake key lights it ([ADR-0021](../docs/decisions/0021-sleep-and-wake.md)) |
| `src/panel.js` | Draws a panel the software describes, such as the settings, in HTML over the face: switches, sliders, choices, buttons and lines to read, with a question before what asks for one; focus moves as in WAI-ARIA's modal dialog pattern |
| `src/notice.js`, `src/notices/` | A notice the software sends: a title and short lines on a card at the top of the screen, over the face, a scene and a panel, in the words of the catalogs, for as long as the software keeps it ([ADR-0034](../docs/decisions/0034-the-words-of-a-refused-shutdown.md)); `notices/index.js` registers each notice and holds the look they share, and each notice's file turns its data into words |
| `src/press.js` | Tells a press held still, a hold, from a tap |
| `src/tones.js` | The colour palette |
| `src/settings.js` | How the face moves and responds, in one place: transitions, blinks, breathing, glances, gaze, voice, holds, panels, falling asleep and a dark screen, reconnecting, and the caches |
| `screen.html` | The robot's screen |
| `index.html`, `src/studio.js` | The studio |
| `tests/` | The tests |
| `tools/single_file.py`, `tools/test_single_file.py` | Builds the studio as one HTML file, every module inlined; its checks |
| `third_party/` | Code from other projects, with where it comes from: a QR code generator, for the set-up scene, and `messageformat`, for the catalogs |
| `legacy/` | The previous library: 256 designs to port from, then delete ([legacy/README.md](legacy/README.md)) |

## Screens

A rectangular screen keeps a status row along its top, a twelfth of its height: the time, the battery and, while the microphones are off, a struck microphone. The face fills the rest at the largest scale that keeps its proportions: on the previous generation's 320 × 240 screen it is exactly its design size, and on the 7" 1024 × 600 LCD it is 2.5 times larger. A round screen centres the face on the disc, at design size on a 360 px disc, and draws inside the disc only; a panel keeps to the square inside the disc. The face is designed in face units on a 320 × 220 area (`src/pose.js`).

## Editing

- **An expression:** add or change an entry in `src/expressions.js`; the studio shows it at once. Use the numbers of `src/pose.js`, a tone of `src/tones.js`, a motion of `src/motions.js`, an effect of `src/effects.js`. An expression the software relies on must also be listed in [`protocol/screen/vocabulary.json`](../protocol/screen/vocabulary.json).
- **A motion or an effect:** a function in `src/motions.js` or `src/effects.js`; both take the seconds since the expression started.
- **A scene:** a file in `src/scenes/`, registered in `src/scenes/index.js` (its header lists what a scene gives). Draw from the data the software sends, never from canned content, and cope with missing or malformed data. Keep clear of the face's corner (`CORNER` in `kit.js`), and inside a 180-unit radius so that it fits round screens. Draw what never changes through `cached()` in `kit.js`: the glow is the most expensive part of a frame, and the cache pays for it once. A scene the software relies on must also be listed, with its data, in the protocol's vocabulary, and the tests compare what the scene accepts with it.
- **A notice:** a file in `src/notices/`, registered in `src/notices/index.js`, which gives its tone, an example and its words from the data the software sends (`words(data, catalog)`), each in the catalogs; cope with missing or malformed data, and bound what another program wrote, as `clip()` does. Its look, shared by every notice, is `LOOK` in `src/notices/index.js`, and its fade is in `src/settings.js`. The software decides when it shows and for how long; a notice it relies on is listed, with its data, in the protocol's vocabulary first.
- **A panel:** the software describes it, so a new setting needs no change here. A new kind of item goes in the protocol's vocabulary first, then in `src/panel.js`.
- **How the face moves:** tune it in `src/settings.js`, never with numbers in the code. Shapes, motions and colours are content, in the files above. What the robot decides, such as when the battery is low, comes from the software.
- **A text:** a message in `locales/en.json`, by an ID in dotted lowercase, and its translation in each other catalog; the code names the ID (`catalog.text(id, values)`), never the text. Dates and times are `:date` and `:time` placeholders of a `Date` value, never formatted by hand, and no message sets `timeZone`: the catalog gives each instant the robot's zone. A text may be wider in another language: give it its room (`text()` and `digits()` in `src/text.js`). A new language is a file in `locales/`, imported in `src/catalog.js`; the tests check the two agree.
- **The protocol:** change [`protocol/screen/`](../protocol/screen/README.md) first, then `src/link.js` and the software, in the same pull request.
- Keep the animator deterministic: time is passed in, and randomness comes from its seeded generator, never from `Math.random`.

## Test

Open <http://localhost:8771/ui/tests/runtime.html> with the server above running, or run it headless:

```sh
google-chrome --headless=new --virtual-time-budget=20000 \
  --dump-dom http://localhost:8771/ui/tests/runtime.html > result.html
python3 ui/tests/result.py result.html
```

The tests check the expressions and scenes against the protocol's vocabulary, draw every expression and every scene (with good, missing and malformed data) on every screen profile, and check the animator: the same calls give the same frames, transitions never jump, scenes move the face smoothly, protocol messages land where they should. They work a panel as an owner would (every kind of item, questions, updates in place, a refused value going back, closing when left untouched), draw each notice with good, missing and malformed data, in each language, over a panel and never while the robot sleeps or the link is down, and check holds and the status row. They check the catalogs as [ai-platform's catalogs](https://github.com/trungnguyen278/ai-platform/blob/main/catalogs/README.md#checks-in-each-components-ci) asks (the schema, messages that parse, variables, no `timeZone`, the working group's tests, the examples' strings and `vectors/showing.json`), and what the clock and the status row write in a given language and zone (`tests/catalogs.js`). `data-status="pass"` means every check passed; otherwise the page lists each failure. The single-file tool has checks of its own: `python3 -m unittest discover -s ui/tools`. CI runs them all, with the previous library's smoke test, on every change under `ui/` or `protocol/screen/`, and to the pin of ai-platform ([workflow](../.github/workflows/ui.yml)).

CI runs them in one version of Chrome, so that a new Chrome never changes a result by itself:

- **The pin:** [`tests/package-lock.json`](tests/package-lock.json) pins [Puppeteer](https://pptr.dev/), and each of its releases names the [Chrome for Testing](https://github.com/GoogleChromeLabs/chrome-for-testing) that it goes with. On 2026-12-27: Puppeteer 26.3.0, so Chrome 160.0.8195.19.
- **Moving it:** [Dependabot](../.github/dependabot.yml) opens a pull request when Puppeteer has a new release, once a week at most, and CI runs the tests in that release's Chrome: a failure there comes with the new Chrome.
- **That Chrome on your machine,** with the Node.js that Puppeteer asks for (22.12 or later), to use in place of `google-chrome` above, with `--disable-field-trial-config --disable-component-update`: it then runs as a release of Chrome does, without the features that Chromium only tries out, and fetches no newer parts of itself. The last command prints where it is:

  ```sh
  cd ui/tests
  npm ci --ignore-scripts
  npx puppeteer browsers install chrome
  ```
