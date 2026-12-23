// SPDX-License-Identifier: MIT
/* Drop In: someone of the home listens and talks through the robot, from the app,
   without the robot being asked (the cloud link's Drop In; ai-platform ADR-0027). The
   sign stays on screen for as long as the Drop In lasts, so that everyone near the robot
   knows its microphone is open to a person: a green ring sending out waves, as a call's
   light does, the person's name, and how to end it (a touch). The software shows it
   before the microphone opens and takes it away when the Drop In ends
   (docs/decisions/0031-drop-in-chime-and-sign.md).

   Data: `name` (optional), the person's name as the cloud gives it. A name that shows
   nothing (names.js) reads as someone of the home. */

import { TAU } from '../math.js';
import { shown } from '../names.js';
import { clip, text } from '../text.js';
import { CORNER, cached } from './kit.js';

export const NAME_LENGTH = 100; // characters, as in the protocol's vocabulary
export const NAME_SHOWN = 24; // characters of the name on screen; text() shrinks it to ROOM

const RING = { x: 0, y: -30, r: 34, width: 6 };
const WAVE = { period: 1.8, reach: 26, from: 0.55 }; // seconds, face units, opacity
const MIC = { w: 14, h: 24, stand: 13, stem: 6, width: 3.5 };
const ROOM = 240;

export default {
  tone: 'green',
  slot: CORNER,
  example: { name: 'Linh' },

  draw(ctx, t, { alpha, data, pixels, catalog }) {
    const { x, y, r, width } = RING;
    const name = typeof data.name === 'string' ? shown(data.name) : null;

    ctx.save();
    ctx.translate(x, y + 10 * (1 - alpha));
    ctx.globalAlpha = alpha;
    cached(ctx, 'drop-in-ring', { x: -r - width, y: -r - width, w: 2 * (r + width), h: 2 * (r + width) }, pixels, (c) => {
      c.lineWidth = width;
      c.beginPath();
      c.arc(0, 0, r, 0, TAU);
      c.stroke();
      // A microphone: its head, its stand and its stem.
      c.lineWidth = MIC.width;
      c.lineCap = 'round';
      c.beginPath();
      c.roundRect(-MIC.w / 2, -MIC.h / 2 - 4, MIC.w, MIC.h, MIC.w / 2);
      c.stroke();
      c.beginPath();
      c.arc(0, 0, MIC.stand, 0.15 * Math.PI, 0.85 * Math.PI);
      c.moveTo(0, MIC.stand);
      c.lineTo(0, MIC.stand + MIC.stem);
      c.stroke();
    });
    // The wave leaves the ring and fades as it grows, once a period.
    const share = (t / WAVE.period) % 1;
    ctx.globalAlpha = alpha * WAVE.from * (1 - share);
    ctx.lineWidth = width * (1 - share / 2);
    ctx.beginPath();
    ctx.arc(0, 0, r + share * WAVE.reach, 0, TAU);
    ctx.stroke();
    ctx.restore();

    ctx.globalAlpha = alpha;
    text(ctx, catalog.text('drop_in.title'), 0, 30, 22, { room: ROOM });
    const from = name === null ? catalog.text('drop_in.someone') : catalog.text('drop_in.from', { name: clip(name, NAME_SHOWN) });
    text(ctx, from, 0, 54, 15, { weight: 500, room: ROOM });
    ctx.globalAlpha = alpha * 0.65;
    text(ctx, catalog.text('drop_in.hang_up'), 0, 76, 12, { weight: 500, room: ROOM });
  },
};
