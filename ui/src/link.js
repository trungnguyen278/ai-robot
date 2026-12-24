// SPDX-License-Identifier: MIT
/* The renderer's side of the screen protocol (protocol/screen/README.md): it receives
   what to show from the robot software over a WebSocket, and reports the screen, its
   taps and holds, a touch that lit the dark screen, and what the owner does on a
   panel. When the connection drops, the face keeps playing the last state, any panel
   and notice go, and the link reconnects; when the software serves a new revision of these
   files, the page reloads itself to run it. */

import { catalogFor, languagesOf, zoneOf } from './catalog.js';
import { EXPRESSIONS } from './expressions.js';
import { NOTICES } from './notices/index.js';
import { SCENES } from './scenes/index.js';
import { SETTINGS } from './settings.js';
import { ASLEEP } from './sleep.js';

export const PROTOCOL = 1;
// Seconds between two attempts to reconnect, at most: the protocol's "growing delays up
// to 5 s" (protocol/screen/README.md, Connection).
export const RETRY_MOST = 5;
// The key that lights a dark screen, as a KeyboardEvent's code (UI Events KeyboardEvent
// code Values, "WakeUp"): Linux's KEY_WAKEUP, which Chromium maps to it
// (ui/events/keycodes/dom/dom_code_data.inc). The robot's wake helper presses it when a
// touch lands on the dark screen, a touch Mir does not pass on (ADR-0021).
export const WAKE_KEY = 'WakeUp';

/** Whether `time`, in Unix seconds, is an instant a Date holds: past ±8.64e15 ms,
    ECMA-262's TimeClip makes it an Invalid Date, on which Intl throws, every frame. */
const instant = (time) => typeof time === 'number' && !Number.isNaN(new Date(time * 1000).getTime());

/** Apply one message from the software to `player` (player.js) and, if there are
    ones, `panel` (panel.js), `sleep` (sleep.js) and `notice` (notice.js). Returns
    whether the message was understood; unknown types and fields are ignored, as the
    protocol requires. */
export function apply(message, player, panel = null, sleep = null, notice = null) {
  const animator = player.animator;
  // The software's clock, so that the times it sends (a timer's end) read right.
  if (instant(message?.time)) player.offset = message.time - Date.now() / 1000;
  switch (message?.type) {
    case 'hello':
      return true;
    case 'state': {
      const face = message.face ?? {};
      const status = message.status ?? {};
      const scene = message.scene ?? null;
      const expression = typeof face.expression === 'string' ? face.expression : '';
      // Asleep, the face is sleep's, and no scene, panel or notice shows.
      const asleep = message.asleep === true;
      if (sleep ? !sleep.follow(asleep) : !asleep) {
        animator.set(expression, typeof face.tone === 'string' ? face.tone : null, player.now());
      } else if (!sleep) {
        animator.set(ASLEEP, null, player.now());
      }
      const data = scene && typeof scene.data === 'object' && scene.data !== null ? scene.data : {};
      const name = !asleep && scene && typeof scene.name === 'string' ? scene.name : null;
      animator.setScene(name, data, player.now());
      player.status = {
        battery: Number.isFinite(status.battery) ? status.battery : null,
        charging: typeof status.charging === 'boolean' ? status.charging : null,
        low: typeof status.low === 'boolean' ? status.low : null,
        muted: typeof status.muted === 'boolean' ? status.muted : null,
      };
      // The robot's languages and time zone; missing or malformed, the page's own.
      player.locale = { languages: languagesOf(message.languages), zone: zoneOf(message.time_zone) };
      const catalog = catalogFor(player.locale);
      panel?.show(asleep ? null : message.panel ?? null, catalog);
      notice?.show(asleep ? null : message.notice ?? null, catalog);
      return true;
    }
    case 'look': {
      const target = message.target;
      animator.look(target && Number.isFinite(target.x) && Number.isFinite(target.y) ? target : null);
      return true;
    }
    case 'voice':
      // Timed in real time, as the protocol's half second of silence is.
      animator.voice(Number.isFinite(message.level) ? message.level : 0, player.real());
      return true;
    default:
      return false;
  }
}

/** Where the page was loaded from, with the protocol's path. */
export function defaultUrl() {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}/ws`;
}

export class Link {
  /** `panel` draws the panels (panel.js) and `notice` the notices (notice.js), if this
      page shows them; `sleep` (sleep.js) keeps the screen on while the robot is awake,
      if this page is its screen. It waits `retry` seconds to reconnect, then `backoff`
      times longer each time, up to RETRY_MOST (settings.js); `timers` sets the waits. */
  constructor(player, {
    url = defaultUrl(), panel = null, notice = null, sleep = null, onChange = () => {},
    reload = () => location.reload(), retry = SETTINGS.link.retry, backoff = SETTINGS.link.backoff,
    timers = { set: (run, ms) => setTimeout(run, ms) },
  } = {}) {
    this.player = player;
    this.panel = panel;
    this.notice = notice;
    this.sleep = sleep;
    this.url = url;
    this.onChange = onChange;
    this.reload = reload;
    this.retry = retry;
    this.backoff = backoff;
    this.timers = timers;
    this.revision = null; // of the renderer's files, as the software served them
    this.connected = false;
    this.delay = retry; // seconds before the next attempt to reconnect
    this.socket = null;
  }

  connect() {
    const socket = new WebSocket(this.url);
    this.socket = socket;
    socket.onopen = () => {
      this.delay = this.retry;
      this.connected = true;
      this.onChange(true);
      this.sleep?.connected(true);
      const { width, height, shape } = this.player.layout;
      this.send({
        type: 'ready',
        protocol: PROTOCOL,
        width: Math.round(width),
        height: Math.round(height),
        shape,
        expressions: Object.keys(EXPRESSIONS),
        scenes: Object.keys(SCENES),
        notices: Object.keys(NOTICES),
      });
    };
    socket.onmessage = (event) => this.receive(event.data);
    socket.onclose = () => {
      // Nothing done on a panel would reach the robot: it goes, and the state sent on
      // reconnection brings it back if it is still open.
      this.panel?.hide();
      // Nor could the robot take a notice away: it goes too, and comes back likewise.
      this.notice?.hide();
      // The screen stays on a while, as the robot may be back soon; then it may turn off.
      this.sleep?.connected(false);
      if (this.connected) this.onChange(false);
      this.connected = false;
      this.timers.set(() => this.connect(), this.delay * 1000);
      this.delay = Math.min(this.delay * this.backoff, RETRY_MOST);
    };
    socket.onerror = () => socket.close();
  }

  /** Take one message from the software, as text; one that is not JSON is ignored. */
  receive(text) {
    let message;
    try {
      message = JSON.parse(text);
    } catch {
      return;
    }
    if (message?.type === 'hello') this.hello(message);
    apply(message, this.player, this.panel, this.sleep, this.notice);
  }

  /** Check the software's greeting: its protocol, and the revision of the files it
      serves. A new revision means this page is out of date: it reloads. */
  hello(message) {
    if (message.protocol !== PROTOCOL) {
      console.warn(`screen protocol ${message.protocol} from the software; this page speaks ${PROTOCOL}`);
    }
    if (typeof message.revision !== 'string' || !message.revision) return;
    if (this.revision && message.revision !== this.revision) this.reload();
    this.revision = message.revision;
  }

  send(message) {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }

  /** Report a tap at `x`, `y`: fractions of the screen's width and height. */
  touch(x, y) {
    this.send({ type: 'touch', x, y });
  }

  /** Report a key pressed on the page, by its `code`: the wake key, while the robot
      sleeps, means that a touch lit the dark screen, and wakes it as a tap would. Awake,
      the robot lit the screen itself. */
  key(code) {
    if (code === WAKE_KEY && this.sleep?.asleep) this.send({ type: 'wake' });
  }

  /** Report a press held still at `x`, `y`, as for `touch`. */
  hold(x, y) {
    this.send({ type: 'hold', x, y });
  }

  /** Report what the owner did to `item` of `panel`: `value` as the item takes it,
      or none (`undefined`) for a button. */
  action(panel, item, value) {
    this.send({ type: 'action', panel, item, value });
  }

  /** Report that the owner closed `panel`, or left it untouched. */
  close(panel) {
    this.send({ type: 'close', panel });
  }
}
