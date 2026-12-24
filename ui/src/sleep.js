// SPDX-License-Identifier: MIT
/* The robot's sleep, on the page (docs/decisions/0021-sleep-and-wake.md). The software
   decides when the robot sleeps, and says so in the state (`asleep`).

   - Awake, the page holds a Screen Wake Lock, the web's way to keep the screen on, and
     asks for it again whenever the page shows again.
   - Asleep, the face grows sleepy, then closes its eyes, and then the page lets the
     lock go: the kiosk turns the screen off a while later (tools/pi/kiosk/).
   - Woken, the face is the software's again, and the lock is held again. A dark screen
     is lit by the software, or by the touch that woke it.
   - Without its link to the robot for a while, the page lets the lock go too, and the
     screen turns off as if the robot slept; a touch still lights it. The robot, back
     and awake, says so, and the page holds the lock again.
   - A screen let go is dark once the kiosk's idle time has passed without a touch or a
     key, and the page then draws no frames: Chromium does not learn that the screen is
     off, and goes on drawing (ADR-0021). Whatever lights the dark screen reaches the page
     as a key, the robot's wake key, and the page draws again. On a screen that no kiosk
     turns off, such as a developer's, the face then stands still until touched. */

export const SLEEPY = 'sleepy'; // the face as the robot falls asleep
export const ASLEEP = 'asleep'; // its face once its eyes have closed

export class Sleep {
  /** `player` shows the face (player.js). `drowsy` and `release` are the seconds of a
      sleepy face before the eyes close, and of closed eyes before the lock goes;
      `grace`, of a link down before the lock goes; `dark`, after the lock goes or the
      last touch or key since, before the screen is dark (settings.js). `wakeLock` is the
      browser's (navigator.wakeLock), or null where it has none; `page` is the document,
      whose visibility the lock follows, and whose touches and keys light the screen;
      `timers` sets and clears timeouts. */
  constructor(player, {
    drowsy,
    release,
    grace,
    dark,
    wakeLock = globalThis.navigator?.wakeLock ?? null,
    page = globalThis.document ?? null,
    timers = { set: (run, ms) => setTimeout(run, ms), clear: (id) => clearTimeout(id) },
  }) {
    this.player = player;
    this.drowsy = drowsy;
    this.release = release;
    this.grace = grace;
    this.dark = dark;
    this.wakeLock = wakeLock;
    this.page = page;
    this.timers = timers;
    this.asleep = false;
    this.lock = null; // the lock held, if any
    this.asking = false; // a request for one is under way
    this.pending = []; // the timers of falling asleep
    this.linked = false; // linked to the robot, or not for less than `grace`
    this.dropping = null; // the timer of a link down, until the link opens
    this.loose = false; // the screen let go: the kiosk may turn it off
    this.darkening = null; // the timer of a screen let go, until it is dark
    page?.addEventListener('visibilitychange', () => this.hold());
    for (const type of ['pointerdown', 'keydown']) {
      page?.addEventListener(type, () => this.touched(), { capture: true, passive: true });
    }
  }

  /** Follow the software's state: `asleep` as it says. Returns whether the face is
      sleep's, rather than the software's. */
  follow(asleep) {
    if (asleep && !this.asleep) this.fallAsleep();
    else if (!asleep && this.asleep) this.wake();
    else if (!asleep) this.hold();
    return this.asleep;
  }

  fallAsleep() {
    this.asleep = true;
    this.show(SLEEPY);
    this.later(this.drowsy, () => this.show(ASLEEP));
    this.later(this.drowsy + this.release, () => this.letGo());
  }

  wake() {
    this.asleep = false;
    for (const id of this.pending) this.timers.clear(id);
    this.pending = [];
    this.hold();
  }

  show(expression) {
    this.player.animator.set(expression, null, this.player.now());
  }

  later(seconds, run) {
    this.pending.push(this.timers.set(run, seconds * 1000));
  }

  /** Follow the link to the robot: `up` when it opens, else when it closes. Down for
      `grace`, the lock goes; up again, the robot's next state holds it if it is awake. */
  connected(up) {
    if (up) {
      this.timers.clear(this.dropping); // with none, or one run, it does nothing
      this.dropping = null;
      this.linked = true;
    } else if (this.dropping === null) {
      this.dropping = this.timers.set(() => {
        this.linked = false;
        this.letGo();
      }, this.grace * 1000);
    }
  }

  /** Hold the lock while awake, linked and shown; the browser refuses it to a hidden
      page, and lets it go when the page hides. The screen is the robot's again: the
      face is drawn. */
  hold() {
    if (this.asleep || !this.linked) return;
    this.loose = false;
    this.timers.clear(this.darkening); // with none, or one run, it does nothing
    this.darkening = null;
    this.player.start();
    if (this.lock || this.asking || !this.wakeLock) return;
    if (this.page && this.page.visibilityState !== 'visible') return;
    this.asking = true;
    this.wakeLock.request('screen').then((lock) => {
      this.asking = false;
      if (this.asleep || !this.linked) {
        lock.release(); // it fell asleep, or lost its link, meanwhile
        return;
      }
      this.lock = lock;
      lock.addEventListener('release', () => {
        this.lock = null;
        // Let go by the browser, it is asked for again: at once if the page shows, or
        // once it shows again. Let go here, the robot sleeps or is gone, and hold() asks
        // nothing.
        this.hold();
      });
    }, () => {
      this.asking = false; // refused: hidden, or not allowed; asked again when shown
    });
  }

  letGo() {
    this.lock?.release(); // its release event forgets it
    this.loose = true;
    this.darken();
  }

  /** A touch or a key on the page: on a screen let go, it lights the screen if it was
      dark, and keeps it on for the kiosk's idle time again, as it does the kiosk. */
  touched() {
    if (!this.loose) return;
    this.player.start();
    this.darken();
  }

  /** Stop drawing once the screen let go is dark: `dark` seconds from now. */
  darken() {
    this.timers.clear(this.darkening);
    this.darkening = this.timers.set(() => {
      this.darkening = null;
      this.player.stop();
    }, this.dark * 1000);
  }
}
