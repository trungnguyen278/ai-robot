// SPDX-License-Identifier: MIT
/* Player: plays an animator (animator.js) on a canvas. It sizes the canvas to its box
   and to the screen's pixel density, and draws a frame on every display refresh while it
   runs (sleep.js stops it while the screen is dark). Its clock, in seconds, is the
   animator's time: it advances by at most a tenth of a second a frame, so that a slow
   frame never makes the face jump, and `speed` slows it down to study a transition. Real
   time (`real()`) is kept apart, for the protocol's rules about what the software sends,
   such as a voice level's half second. The time it shows is the software's (`offset`,
   set by link.js), in the robot's languages and time zone (`locale`, set by link.js too). */

import { catalogFor } from './catalog.js';
import { drawFrame } from './draw.js';
import { fit } from './layout.js';

// The browser's display refreshes, and its clock of them, in milliseconds.
const DISPLAY = {
  request: (run) => requestAnimationFrame(run),
  cancel: (id) => cancelAnimationFrame(id),
  now: () => performance.now(),
};

export class Player {
  /** `frames` asks for the next display refresh (`request`, `cancel`) and tells the
      time (`now`), in milliseconds, as the browser's do. */
  constructor(canvas, animator, { shape = 'rect', status = true, frames = DISPLAY } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d', { alpha: false });
    this.animator = animator;
    this.frames = frames;
    this.shape = shape;
    this.showStatus = status;
    this.status = { battery: null, charging: null };
    this.speed = 1;
    this.offset = 0; // seconds the software's clock is ahead of this page's
    this.locale = { languages: null, zone: null }; // the robot's; null: the page's own
    this.fps = 0;
    this.clock = 0;
    this.last = null;
    this.running = false;
    this.request = null; // the display refresh asked for, while running
    this.tick = this.tick.bind(this);
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(canvas);
    this.resize();
  }

  /** The animator's present time, in seconds. */
  now() {
    return this.clock;
  }

  /** Real time, in seconds, by which the voice's levels are timed. */
  real() {
    return this.frames.now() / 1000;
  }

  /** The time of day, on the software's clock. */
  wallClock() {
    return new Date(Date.now() + this.offset * 1000);
  }

  resize() {
    const width = Math.max(1, this.canvas.clientWidth);
    const height = Math.max(1, this.canvas.clientHeight);
    this.dpr = window.devicePixelRatio || 1;
    this.layout = fit(width, height, this.shape);
    this.canvas.width = Math.round(width * this.dpr);
    this.canvas.height = Math.round(height * this.dpr);
    if (!this.running) this.draw();
  }

  setShape(shape) {
    this.shape = shape;
    this.resize();
  }

  draw() {
    const frame = this.animator.frame(this.clock, this.real());
    drawFrame(this.ctx, this.layout, frame, {
      status: this.status,
      statusRow: this.showStatus,
      dpr: this.dpr,
      now: this.wallClock(),
      catalog: catalogFor(this.locale),
    });
    return frame;
  }

  /** Draw a frame on every display refresh, from where the face is. */
  start() {
    if (this.running) return;
    this.running = true;
    this.last = null;
    this.request = this.frames.request(this.tick);
  }

  /** Draw no more frames. The refresh asked for goes too: a start soon after would
      otherwise leave two of them asking, each for the next, and every frame drawn twice. */
  stop() {
    this.running = false;
    if (this.request !== null) this.frames.cancel(this.request);
    this.request = null;
  }

  tick(ms) {
    if (!this.running) return;
    if (this.last !== null) {
      const dt = Math.min(0.1, (ms - this.last) / 1000);
      this.clock += dt * this.speed;
      if (dt > 0) this.fps = this.fps ? 0.95 * this.fps + 0.05 / dt : 1 / dt;
    }
    this.last = ms;
    this.draw();
    this.request = this.frames.request(this.tick);
  }
}
