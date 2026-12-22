---
name: review
description: Review a pull request or the current branch of this repository before handing it over, with a checklist built from the bugs this project has had; run it inline, without subagents, to keep the cost low. Use before telling the user a pull request is ready, and when asked to review a PR, a branch or a diff here.
---

# Reviewing a change

Goal: find the bugs before the user does, at a reasonable cost. Work in the main conversation: no subagents, no fan-out. Read the diff once, run the checks, walk the areas the diff touches, and confirm each suspicion by running code before reporting it.

## 1. Scope it

```sh
git fetch -q origin
git diff --stat origin/main...HEAD     # which areas, how big
git diff origin/main...HEAD            # read it once, in full
```

Read whole files only where a hunk cannot be judged alone (an enclosing function, a caller). Note which areas below the diff touches; skip the others.

## 2. Run the checks

- Python (`software/`): `ruff check . && ruff format --check . && pytest -q`.
- Shell scripts (`tools/`): `shellcheck` on each, and a run on the Pi, as an ordinary user, of what the change touches.
- Renderer (`ui/`), with the repository root served (`python3 -m http.server 8771` from the root):
  - the tests: `google-chrome --headless=new --virtual-time-budget=30000 --dump-dom http://127.0.0.1:8771/ui/tests/runtime.html > result.html`, then `python3 ui/tests/result.py result.html`;
  - the same tests on a one-file build: `python3 ui/tools/single_file.py --page tests/runtime.html --out ui/tests/runtime-single.html`, then the same two steps on `/ui/tests/runtime-single.html` (git ignores the build);
  - if `ui/legacy/` changed: `/ui/legacy/tests/smoke.html`.
- End to end, if the screen or its protocol changed: `ai-robot --profile desktop --duration 8` and load `http://127.0.0.1:8770/` in headless Chrome; the log must show `screen page ready`. Headless Chrome runs few animation frames, so judge motion from the tests, not from screenshots.

A failing check is a finding; fix it before reading further.

## 3. Walk the areas the diff touches

### Data crossing a boundary (`protocol/`, `adapters/`, `ui/src/link.js`)

- `protocol/` changed first, then both sides, with `vocabulary.json` and the tests that compare against it.
- Data is plain JSON: finite numbers only (JSON has no NaN), string keys, no dates or other objects. It is checked where it is made (`ports.screen.scene_data`, `core/checks.py`), not when it is sent; a bad value must fail at the publisher, never stop the robot from inside another module.
- What does a page get on its first connection, before any state, and after a reconnect? Old pages and unknown fields are handled.
- Schemas are checked through `core/data.py`'s `Schema`, never a bare validator: Python's `$` also matches before a last newline, which JSON Schema's, ECMA-262's, does not, and jsonschema's messages quote the value. A problem is logged and sent, so it names where and the rule broken, never the value, which may be a password or a token.
- JSON from another side is read with `core/data.py`'s `read_json`, never a bare `json.loads`, which takes NaN, a lone surrogate, a U+0000 and any nesting that its stack allows (ai-platform's ADR-0014). Text the robot sends holds no U+0000 either: a network name with a NUL byte goes as `ssid_hex`.
  - A file at a path the robot reads is another side too: anything may be there. `json.loads` raises `RecursionError` on deep nesting, which no `except ValueError` catches, and the robot then stops at its start.
- A check made after parsing misses what the parser dropped: `json` keeps only the last value of a repeated name, so a U+0000 in the first passed unseen. `read_json` refuses repeated names (ADR-0014, decision 4). What the robot sends goes through `write_json`, so that the other side can read it.
- A JSON value from another side may be a list or an object: `value in a_frozenset` then raises `TypeError`. Check that it is a string first.
- Work on another side's text must take time in proportion to its length:
  - A regular expression that needs a closing delimiter is tried again from each escape before it. The string pattern in `read_json` once needed 2 h for 1 MiB, so its closing quote is optional.
  - jsonschema's `uniqueItems` compares each item with every other. `Schema` checks it only within the array's `maxItems` and `items`, and every such array in the protocols has both.
  - A check that collects every error before it picks one builds an error for each item of a 1 MiB array: jsonschema's `best_match` over `iter_errors` took 4 s for 75,000. `Schema.problem` takes the first error, as Ajv does by default and `is_valid` does.
  - Time a test at the protocol's largest message, 1 MiB.
  - A bug class met in reading or validating gets a vector in ai-platform's `vectors/`, in the pull request that finds it, so that every side runs it (`tests/test_vectors.py` here).
- Numbers from another side:
  - An integer past a double's range is refused as a float is. `int()` refuses more than 4,300 digits (`sys.int_info`), and a reader in JavaScript takes the integer as an infinity.
  - A `Retry-After` is digits only (RFC 9110, §10.2.3). `int()` also takes `-5`, `1_000` and other scripts' digits, and a date can overflow `datetime`.
- Size limits, at their exact value:
  - aiohttp 3.14.5 refuses a message of `max_msg_size` bytes and more, so the limit is set one past the protocol's.
  - A limit is tested as each peer may send: whole, and in fragments, which a library counts in its own way. websockets 17.3 refused some messages of exactly 1 MiB in fragments under compression (ai-cloud's dev log, 2026-11-21).
  - A body read from another side is bounded before it is read, the token endpoint's answer included.
- A request whose body or headers hold a credential follows no redirect (`allow_redirects=False`): aiohttp 3.14.5 drops `Authorization` on a redirect to another origin, but sends the body again on a `307` or `308`, an ID token or a registration with it.
- A command of several requests checks what a later one sends before the first that changes anything: `ai-robot provision` checked the robot's name only at the relay, after a challenge and a saved binding.
- A check that refuses a simulated part asks the port what the part does (`Identity.lasting`, `Cloud.reaches_server`), never the adapter's name, which another adapter, or a renamed one, escapes.
- A close that ends the session ends it whichever side closes. In the cloud link, 1002, 1007, 1008 and 1009 end it, as a `bye` `invalid_message` would: the robot's own close comes from aiohttp as an `ERROR` message, the cloud's as a `CLOSE` message whose data is its code. A rule written for one is checked for the other, and tested from both sides, the cloud's close and aiohttp's own: the robot resumed its session after the cloud's 1007 and 1008 until it spoke 3.5.
- A resume repeats the terms that opened the session, not those of now: the robot's resuming `hello` built its `conversations` and `media` from what it offered at the time, which `offer` changes at run time, until it spoke 3.7. A close that hands the session to another connection, the cloud link's 4000, is no loss: resuming after it would take the session back, and the two copies would take it from each other in turn.
- What the cloud holds after a resume is the `hello`, then each message sent again, in that order: a change made while the connection was lost goes in the resuming `hello`, and an older message sent after it undoes it. Compare what the robot is now with what the cloud holds after both, not with the `hello`, as the robot did until it spoke 3.8. A field that a version added goes in a message only in a session of that version or later.
- What the other side's `hello` gives the robot to apply is applied before the robot sends anything else on that session, a resumed one included: the cloud link's `choices` (3.12) come back before the messages sent again, and a report of what was taken back follows them, without `reply_to`, changed or not. A test sends each message a robot may have queued at that moment (an event, a message numbered offline) and checks the order the cloud receives.
- A list taken before an `await` is stale after it: `_greet` took the messages to send again, then waited for the take-back, and what the session numbered meanwhile (an answer, a tool's result) was kept but never written, so the next message skipped a number and the cloud had to end the session (SES-6). Build such a list after the last `await`, and check again what can fail with it (a resume that the wait outlasted). A test numbers a message during each wait in the hello exchange.
- A connection given up waits for nothing on it. aiohttp 3.14.5's `close()` waits for its own Close to drain, then `ws_close` for the peer's, which a connection that carries nothing never sends: bound it with `asyncio.timeout` (`Connection.give_up`), as its documentation says to. Test it against a peer that reads nothing (`CloudSide.stall`), since a fake that answers every Close hides the wait; until 3.10, a `reconnect` held the robot for `connect_timeout`.
- What a side does while it knows its link is down: a message numbered then is sent again after the next `hello`, which already says the state that the message would change. The robot's `conversation.end` of a conversation ended offline came after a `hello` that named none; 3.10 sends none then, and a `no_answer` to a late `conversation.start` in its place. Check each message a side sends between a loss and its next `hello`, and the window between its `hello` and the cloud's.
- A version crosses a boundary in SemVer 2.0.0 and is ordered by its precedence (`core/versions.py`), never as text or as a Python version: Python's package metadata spells a pre-release `0.8.0rc1`, which SemVer cannot read, and text puts `rc.10` before `rc.2`.
- A bound of the link (a version's 64 characters) is enforced where the value enters the robot, in the port's types, so that what breaks it is refused and logged there: dropped where the message is made, it vanishes in silence, and the app sees no update, no progress and no failure. A value the robot itself sends, such as its `software`, is checked against the schema in a test, not at start, where it would stop the robot.
- The robot's own version is `"(not installed)"` when it runs from source, which SemVer cannot read: what keeps or compares it takes that case (the update record keeps no version then, and sees no fallback), or the robot does not start from source. A test patches `software_version` to it.
- A new adapter that imports a library installed only where it runs goes in `tests/test_registry.py`'s `EXTRAS`, and in the README's line for that library; without it the registry's tests fail on any machine without the library, as the `timedated` clock's did on Windows.
- What the robot tells the cloud is true of the robot that runs: a profile for real hardware that runs a simulated adapter whose state reaches the cloud (the `sim` updater's `stable` and automatic updates) tells it what is not so. Leave out what the spec makes optional, as the `pi` profile leaves out `updates` (`modules.disabled`).
- An answer and the change that it makes reach the link on one topic, in order (`UpdatesChanged` carries the update, its answers and its refusals): on two topics, the change can reach the link first, and the answer's `device.changed` then carries nothing new.
- A field that a version added is compared as the session sends it: a 3.8 session that compared `update` with its 3.9 fields saw a change that it never sent, and would send again at each change.
- Tasks kept under a key that the peer chose (a tool call's `id`) are kept apart from those of another request: an update request's task, kept among the calls, could replace a call's of the same key, and the call would never be answered.
- Text from another side reaches a log only once a schema has passed it, or quoted with `%r`: a line break in it would start a forged log line. What the robot remembers per kind or per sender (`MAX_WARNED`) is bounded.
- An error replies to the message it answers whenever that message's `seq` can be read, in a handshake too; only an unreadable message's error has no `reply_to`.
- To whom a message goes: a link that serves several peers sends each answer to its own peer only. A characteristic's `Value` reaches every subscriber; check what the transport does, not only what the port says.
- A WebSocket that drives the robot checks `Origin` against `Host`, as Tornado's `check_origin` does: a page of any site can open one to a local address (RFC 6455, 4.1). A client with no `Origin` is no browser.
- That check alone lets DNS rebinding through: the attacker's name, pointed at the robot's address, is in both headers. A server the robot runs answers, on every route, only to the host names it knows (an IP address, `localhost`, its own `.local` name, a listed one), as Vite's `server.allowedHosts` does. A test sends a foreign `Host` to the page, a file and the WebSocket.
- Every check of a request reads the same host. aiohttp's `request.host` reads it as RFC 9112 says (3.2.2): from the target when the target is a whole URL, else from `Host`; a check that reads the `Host` header while another reads `request.host` disagrees with it on such a request. A test sends one, with the target and `Host` naming different hosts.
- A page that drives the robot by touch must not be framed by another site, which would lay it under a decoy (clickjacking): every response of its server says `Content-Security-Policy: frame-ancestors 'none'` and `X-Frame-Options: DENY`, from the response hook, so that a 403 and a file carry them too.
- A network's name is bytes, and may hold a NUL byte, which no D-Bus string can (dbus-fast raises `InvalidMessageError`) and no text the robot sends may hold. Show it with `ports.network.shown_name`, and send it as bytes or `ssid_hex`.
- What a receiver holds is bounded by what was announced, before it appends: count bytes, not fragments, and let an empty fragment cost nothing. Fragments also fit the longest attribute value, 512 bytes, at any MTU.
- An address that a redirect gives expires: a GitHub release asset answers with a signed link of about an hour, and RAUC's streaming kept it for every later request (ADR-0029). A download asks the original address again at each attempt, and resumes with `If-Match` and the strong tag that began the file, never `If-Range`, which GitHub ignored.

### Python modules (`software/src/ai_robot/`)

- Nothing blocks the event loop: file or network I/O goes through `asyncio.to_thread` or an async library.
- An exception from a task in a `TaskGroup` stops the robot: trace every input that can raise there.
- A task outside a `TaskGroup` is started with `core/tasks.py`'s `start_task`, never a bare `asyncio.create_task`, unless the same function awaits it: asyncio reports a failure only once nothing refers to the task, so one that its owner keeps ends unseen. A loop that must run for as long as the robot does has a `try` around its whole turn, the wait between two turns included: the cloud link's loop computed its wait outside, and ended without a log line (2026-12-22).
- A task that something depends on ends that thing when it fails, and when it ends cancelled with no one having stopped it, and the wait between two attempts is cut short by what hurries them: a cloud session whose handling failed was once resumed at each connection, deaf to the cloud, and the wait after an unexpected error held a leave back for up to `reconnect_max` (the review of #76 to #78); a stray `CancelledError` then still looked like a close (the review of #80 to #83).
- A number that grows with a count, such as a backoff's `first * 2**failures`, is bounded in the exponent, not only in the result: at 1,024 doublings `min(longest, ...)` raised `OverflowError`, and a robot 8.5 hours without its cloud never connected again. A test counts past what a float holds.
- A part that does not open stops the robot only if its module cannot run without it. A module that can names the port in `optional`, asks `opened`, and asks the part nothing on any other path: a robot whose TPM did not answer once stopped at each start, each start counting towards ADR-0025's escalation (ADR-0026, decision 7).
- A part that a module can run without is tried again, with a bounded backoff, and what depended on it catches up once it opens: follow each place that reads `opened` only at its start (`PortOpened`). A TPM slow at one boot once left the robot without its cloud until a restart (the review of #75).
- A call to another program has a time limit of its own, in the configuration with its source, and what follows it is an answer the caller already handles: a service that accepts the connection and never replies is not a connection refused (systemd's Varlink call, the review of #75).
- What the screen promises is true in each state it shows it: the reset's confirm promised a set-up that a robot without its identity could not open, and "Set up with the app" closed the panel with nothing (the review of #75).
- A refusal that changes nothing is answered on the screen, never by stopping the robot: ask before anything changes, as the reset's `check()` does, and raise only past what cannot be undone. A second reset in the boot that finished a first one once stopped the robot (ADR-0028).
- `None` means unknown, not `False`; events fire on a change of the last known value (an edge), not on every report that says so.
- Each concern lives with its owner (power with `system`, what is shown with `screen`); a module does not grow change detectors for another module's data.
- Messages are frozen dataclasses; mutable fields are deep, read-only copies; checks use `core/checks.py`.
- Hardware values come from the configuration, with no defaults in code.
- Every hold ends: whatever keeps the robot awake, or a resource held, has an end that comes on its own (an expiry, a time in the data, a grace period), or one that a test shows is always sent. A timer shown without `seconds` once kept the robot awake for good, past its `ends_at`.
- What a protocol file says applies on every path that shows it: a module's request and the cloud's alike. The vocabulary's flags were read on the cloud's path only.
- A gate that a message closes is read from the queue too. Modules start in order, then run, so a message published in a later module's `start()` waits unread when the first `run()` acts: check `flag or subscription.pending`. A reset cut short, said at start, would otherwise let set-up open first (ADR-0023).
- A module that waits for another's answer on the bus names it in `needs`, or bounds the wait: a configuration may leave the other out, and the robot then waits for ever.
- Awaiting tasks it cancelled, a task gathers them with `return_exceptions=True`. Suppressing `CancelledError` around the wait also swallows the task's own cancellation, and it runs on after being stopped.
- A wait with a deadline is `async with asyncio.timeout(...)`, never `asyncio.wait_for`: on Python 3.11, `wait_for` returns what it waited for when that comes as its task is cancelled ([python/cpython#86296](https://github.com/python/cpython/issues/86296)), and the screen module then never stopped. Ruff bans it (`TID251`); tests use `waiting.within`.
- A file descriptor has one owner, and every path closes it. One passed over D-Bus is closed once the message has gone: dbus-fast keeps no copy, and only a bus made with `negotiate_unix_fd=True` passes it at all. A socket the event loop reads or writes (`add_reader`, `sock_sendall`) is non-blocking, which asyncio's debug mode checks. A test counts the open descriptors (`/proc/self/fd`).
- A file whose being there acts (a record, a flag) acts only on its own content, read strictly; anything else at its path is logged by the path and does nothing. A test writes junk, an empty file and a folder there. Each field is checked for its type before its value: a list where a version belongs reached `len` and a regular expression, and its `TypeError` stopped the robot from starting.
- A check added to a function that returns early is reached on each path that needs it: `_settle` returned at once when the record kept no install, so a fallback checked after that return was never seen by a robot that kept none, which is the common case. A test covers each path: here, a fallback with no install kept. `_keep` returned once it had nothing to save, so the let-go of a download that no install wants, added after that return, never ran when only the channel's offer changed (the cloud link 3.13).
- A count of periods, as "tried again at the next check", starts at the period that the robot is in: the update checks counted from 0, so the first check, at start, tried again at once a failure found at start, and a write that itself brings the robot down would have restarted it without end. A test fails an install at start and sees it tried again only in the next period.
- A record that another release reads too (the update record, read again after a fallback) is read tolerantly: the fields that every release writes are required, one that it does not know is skipped, and one that a later release added takes its default when it is missing (ADR-0025 decision 5). A reader that refuses unknown fields makes the release before refuse what the newer one wrote, and start from nothing. A test writes a record with a field that no release knows, and one without the newest field.
- A write that must outlast a power cut syncs the file, then its folder and each folder it made, after the rename (fsync(2)): `json_file.write` does. `os.replace` alone may leave the old entry on the disk.
- State is written only through `json_file.write`, or into SQLite in WAL mode with `synchronous=FULL` (ADR-0025), never in place: an `open` in a write mode, `write_text`, `write_bytes` or `touch` on the robot's state is a finding, and `tests/test_json_file.py` fails on one in the package: also an `os.open` whose flags are not only names of reading, `shutil`'s copies, `tempfile`'s files, and the compressed files' opens. The `file` identity's key was created with `O_EXCL` and written in place, so a cut could leave it empty, and every start then failed (2026-12-14).
- A check of the source resolves each name through the module's imports, and looks at each reference to a function, not only at its calls: `asyncio.to_thread(path.write_text, text)` writes too (2026-12-22). Know what it cannot see: `tests/test_json_file.py` counts as a write what it cannot prove a read, but only of the openers that its lists name, such as `open` and `os.open`. A method `open` counts only with its mode written out, since other objects open too, and a writer that its lists do not name passes: `os.replace`, `sqlite3.connect`, `wave.open`, a `tarfile`'s `extractall`. Add one to the lists with the first module that uses it. Its first form matched spellings: `os.open` with a write flag written out, so it missed the flags in a variable, by keyword or imported bare, and `import os as _os`; and it took the literal of `Image.open("face.png")` for a mode (2026-12-15). An opener need not read by default, nor call its mode `mode`: `shelve.open` and `dbm.dumb.open` create their file unless their `flag` is `"r"`, and `TarFile` in `TarFile.open` is only what `open` is read from, no reference of its own (2026-12-22). A sample plants each form.
- A file that nothing may replace, a key, is made with `json_file.create`, which links its new file into place: `os.link` refuses a file that is there, as `O_EXCL` does, where `os.replace` would overwrite it.
- A test of a write cuts the power at each of its steps (`tests/power_cut.py`) and reads what the path holds at that moment: the old file whole, or none if there was none. A test that only checks the file after a clean write passes on a write in place.
- Nothing kept replays an action: kept settings are values, and an action comes only from a press (`SettingPressed`). A test keeps an action's name in the settings file.
- A list of paths that the robot erases is checked, when the robot starts, against what the robot owns: `~`, `/`, or a folder named as the robot's that holds the home folder, are refused.
- What a module shows exists before it first publishes: the updates module showed its status in `start()` before adding the setting that holds it (`KeyError`).
- A list that several configuration files build (`modules.disabled`, `core/config.py`'s `JOINED`) is joined, with an empty string to reset it, as Cargo, systemd and git do; any other list a later file replaces whole. A list that a later file must be able to extend goes in `JOINED`, with a test.
- Every way a session ends is logged, the peer that leaves among them. A set-up session that the Pi's Bluetooth ended, switched off, ended without a line.

### Renderer (`ui/src/`)

- Deterministic: the animator takes time as an argument and uses its seeded generator; no `Math.random` or `Date` there.
- Nothing jumps: blends use normalised weights, and anything that comes back while it fades out resumes from where it is. A test that steps frames at 1/120 s checks it.
- Every drawing path copes with missing or malformed data (the tests' `NONSENSE`), and keeps inside the 180-unit disc and clear of the face's `CORNER`.
- Text is measured with the font it is drawn with (`text.js`) and cut by characters (`clip`), not by UTF-16 units.
- Numbers and dates take their form from the ICU of the Chromium in the robot's image, which CI's headless Chrome does not share. A change to how the renderer formats them, its first catalog module included, and an image that changes Chromium, are checked on the Pi, in that Chromium (ai-platform's `catalogs/README.md` at `d1c0ee8`, check 5).
- The glow is costly: static shapes go through `cached()` (`scenes/kit.js`); look for blurred shapes redrawn every frame.
- Modules keep to the import and export forms `ui/tools/single_file.py` lists.
- A test page that reports no result failed to load: a syntax error, such as a `const` declared twice in one scope, stops the module before any check. `node --check` a copy of each changed file, named `.mjs`.
- What the page holds for the robot (a wake lock, a panel) goes when its link does, at once or after a grace period: a page that lost its link kept the screen lit for good.

### System services and the Pi's set-up (`adapters/`, `tools/pi/`)

- A change that relies on how a system service behaves (BlueZ, NetworkManager) is checked against the version Ubuntu 26.04 ships, with Ubuntu's patches, not against upstream's newest. It runs on the Pi with as many clients as the feature serves: the fakes model the documented behaviour, not a version's bugs. Two apps at once found that BlueZ 5.85 closed one app's channel when the other left (ADR-0020).
- A systemd unit or target is read as it is installed on the robot's Pi (`systemctl cat`, `systemctl show -p Wants,Requires`), with its conditions: upstream's page says what it means, not what Ubuntu's units do. Ubuntu's `factory-reset.target` restarts a Pi, which has no EFI, without asking for a reset, and its job is still `done`.
- A D-Bus signal counts only when its sender is the service's current unique name (`Owner.sent`, `adapters/dbus.py`): a match rule's `sender` filters broadcasts only, and the system bus lets any connection send a signal to the robot alone. The owner is followed through `NameOwnerChanged`, so the robot recovers when the service restarts instead of being restarted with it.
- An object path is one instance's: a service that starts again may number its objects anew, as NetworkManager does. A path goes only to the unique name it came from (`owner_of`, `adapters/dbus.py`), never to the well-known name, which reaches whoever owns it when the call arrives: a profile's path read from one NetworkManager deleted another network's profile in the next (the fake, 2026-11-21).
- A loop that reads items one by one after their list passes over only the failure that says an item is gone (`gone`, `adapters/dbus.py`), or another the service documents as harmless, and raises on any other: a part of the list is never taken for all of it. Passing over every `ConnectionError` let a NetworkManager that left just after `ListConnections` make the factory reset forget no network, and complete. A service may also fail each call as it stops while it keeps its name, as NetworkManager does ("NetworkManager is exiting"), so a check of the owner afterwards does not tell.
- What the robot asked of a service holds when the call that asks fails: the intent changes before the call, so a service that comes back gets what was asked (`BluezSetupLink.stop`). An error may say the work is done: BlueZ's `AlreadyExists` answers a registration it holds already.
- A resource that is off is not gone: a Bluetooth controller switched off keeps its managers, but refuses a new advertisement (Linux's `add_ext_adv_params`). The robot follows the state (`Powered`) and acts again once it changes, as nothing retries a refusal: set-up stayed unreachable once the controller was back on (the Pi, 2026-11-21).
- Nothing on the image makes a boot wait for a person (ADR-0025): every mount but the root and the data partition is `nofail`, emergency and rescue end in a reboot, and nothing waits forever (`rd.timeout=0`, `panic=0`, a job with no deadline). The development Pi stopped at systemd's emergency prompt after a power cut, for a cause not known yet (2026-12-14).
- A recovery step depends on nothing that it recovers from: the boot count's step runs first in the initrd, before the root or the data partition is mounted, or a slot that will not mount reboots into itself for ever (ADR-0025). An exit status that is a bit mask, as e2fsck's, is tested bit by bit, never with `>=` (review of #68, 2026-12-15).
- Every retry has a bound, and a failure past it is recorded. A retry that only a person or a power cut ends, such as an update's trial whose kernel hangs before the watchdog runs, loops at every power cycle (ADR-0025, review of #68, round 2).
- Set-up scripts in `tools/pi/` ask for no root: they print the root commands, which the README lists too.
- A web API that needs the compositor fails silently where the compositor does not offer the protocol. Chromium granted a Screen Wake Lock while Frame offered no `zwp_idle_inhibit_manager_v1`, and the screen turned off anyway (ADR-0021). Check on the Pi that the compositor lists the global, and that the effect happens.
- A group is a privilege. `uinput` creates input devices and `input` writes events into existing ones (`evdev_write`), so either lets a user type into the kiosk's Chromium, which runs as root. A service gets only the groups it needs (`SupplementaryGroups=`), and `systemd-analyze security` scores its unit.
- What root runs comes from a copy that only root may change, never from the robot's tree, which the robot's user can edit.
- A compositor may drop input from a screen that is off. Mir 2.26 passes on no touch from a dark screen, so a touch never woke it (ADR-0021). A wake path is tested on the Pi with the screen dark, for each kind of input it claims.
- A snap's daemon restarts only on failure (`Restart=on-failure`). One that exits with status 0, as Chromium does when Frame goes away, stays down unless a drop-in says otherwise.
- A unit tied to another follows every way the other one goes: a restart, a stop, and a stop then a start, which is how snapd refreshes a snap. `PartOf=` passes stops and restarts but never a start, and systemd does not restart a unit that a job stopped (`Restart=`), so the other unit must want it (`Wants=`, in a drop-in on its unit).
- Leaving a group (`gpasswd --delete`) reaches no process already running: a login reads its groups once (initgroups(3)), and its processes, the user's systemd manager among them, keep them until they end. A set-up that removes a group says to end the user's sessions, and its check reads `/proc/*/status`.
- A design that needs a part in its power-on state at each boot names what resets the part. A restart of the Pi resets its processor, and not by itself a chip on the header: a TPM's platform hierarchy, once turned off, may still be off in the next boot (ADR-0026).
- A time that the robot keeps across restarts is recorded and compared only on a synchronized clock, `NTPSynchronized` of `org.freedesktop.timedate1`, which chrony sets through the kernel's maximum error: a Pi 5 without an RTC battery boots behind, and a start judged then shortens a bound, or ends it at once. That a bound ended stays recorded, so that a clock that goes back never revives it (ADR-0029).
- A system daemon's work goes on when only the robot's service restarts: at start, a record of work that began is read against the daemon's own state, as RAUC's `Operation`, then the slot's `status`, before it is taken for a power cut (ADR-0029).

### Tests

- Each behaviour change has a test that would fail on the old code; check it is not vacuous (an exact float compare that never matches, a loop that never runs).
- A test that a broad `except` catches what a narrow one would not raises an error outside the narrow one: `TimeoutError`, `ConnectionError` and `PermissionError` are `OSError`s (PEP 3151).
- No fixed sleeps to wait for readiness: wait for the condition, with a timeout.
- A test of what follows a step waits until the step is complete, as `link.connection is not None` after the cloud's `hello`: an action sent at once may land within the step, on another path, and the test passes for the wrong reason. An end sent right after the cloud's `hello` was held for the exchange, and hid a robot that stayed down after a resume.
- A test that reads more than 100 messages of a kind from the bus subscribes with a `maxsize` that holds them: a subscription keeps the newest 100 and drops the oldest, and the update example's changes then began midway.
- A test publishes to a module once it has subscribed, inside its run: a message published before is lost, and the test passes or fails by timing.
- A test that a delay did not end early allows a wide margin, half the delay: on Windows a 0.108 s wait measured 0.093 s. It counts from the moment the delay starts, not from before what starts it: a sleep test that took its time before `start()` failed on a slow runner.
- A test of a deadline awaits what the deadline ends with `within(...)`, bounded past the deadline and well under the test's `TIMEOUT`: awaited bare, a lost deadline hangs the run until the job's `timeout-minutes` (no pytest timeout is set) and a longer one passes (`test_a_phone_that_does_not_confirm_is_dropped`, until 2026-12-05).
- A test double that stands for a peer the network no longer reaches holds what already reached its library, not only what is still on the socket: aiohttp 3.14.5 resumes a paused reading once a frame it holds is taken, and answers a held Close by itself. `CloudSide.stall` pauses the transport and takes nothing more; its test sends two frames in one write (`tests/test_fake_cloud.py`).
- A rule that only a race reaches (a read that a channel move overtakes, a state that changes while the robot reads, an updater that tells how a write ended only after the start's read) has a test that holds the race open: an adapter whose answer waits for the test to let it go. A state that a late answer sets chooses again from what was read before it: a cut sent the install back to `waiting` with no release, since the start's read had chosen none for an install under way (the review of #85).
- A race within a few turns of the event loop, such as a cancellation that meets what a task waited for, has a test that cancels after each number of turns in a range (`asyncio.sleep(0)` in a loop): the turn that meets it moves with the code.

### Duplication

- Before a new helper, search for one: `core/checks.py`, `ui/src/math.js`, `ui/src/text.js`, `ui/src/scenes/kit.js`, `ui/src/scenes/index.js`.

### Repository rules (CONTRIBUTING.md, AGENTS.md)

- English everywhere; SPDX header on new source files; no personal or machine-specific values; the product name only in `software/config/base.toml`.
- Each workflow job sets `timeout-minutes`, a wide margin over its slowest recent passing job (`gh api repos/<owner>/<repo>/actions/runs/<id>/jobs`), with a comment that says how it was chosen: without one, a hung test runs for GitHub's default of 6 hours. A change that makes a job slower measures it again.
- Docs travel with the change: component READMEs, `protocol/`, ADRs (`Proposed` unless explicitly agreed), the dev log.
- An accepted ADR's text is never rewritten (the `adr` checklist, step 6): a change to it is a new ADR that supersedes or amends it, with `Supersedes:` or `Amends:`, and the old one's `Superseded by` or `Amended by:`; or a dated `Revised:` note that says what changes, the text staying as it was. Its row in `docs/decisions/README.md` names each. A pull request that edits an accepted ADR's body in place, writes a new decision into it, writes a change other than a supersession into its Status line, or names an amendment in one ADR only (across repositories, the other side takes a pull request there), has missed it. The ADRs here took these forms on 2026-12-15.
- `<type>(<scope>): <summary>`, one commit per pull request, `<type>/<short-description>` branch.

## 4. Confirm, then fix

For each suspicion, write the smallest script that shows it: `python -c` against the package, or a scratch page or script in the session's scratchpad. Drop whatever does not reproduce. A search that finds nothing proves nothing until it has found a sample planted for it: a regular expression in a shell command can lose a backslash on the way. Fix what does in the pull request's single commit (`git commit --amend`, `git push --force-with-lease`), adding a test for it.

## 5. Report

When handing the change over, say in the conversation what the review found and how each item was fixed, or why it was left, and what was not checked (for example, nothing runs on a Raspberry Pi yet). Keep it out of the commit message and the pull request description, which stay short (CONTRIBUTING.md).
