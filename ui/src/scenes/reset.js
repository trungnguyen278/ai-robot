// SPDX-License-Identifier: MIT
/* Reset: the robot's factory reset, from the moment its owner chose Erase in its
   settings until it starts again as a new robot (docs/decisions/0023-factory-reset.md),
   or the system's refusal, which changed nothing
   (docs/decisions/0028-a-second-reset-goes-on.md).

   Data: `state`, one of STATES:
   - `leaving`: the robot leaves its home, so that the app no longer lists it;
   - `not_left`: it could not, being offline, so the owner must remove it in the app;
     it erases itself anyway a few seconds later;
   - `erasing`: it erases what it keeps;
   - `refused`: the system cannot reset the robot now, and nothing was changed.
   An unknown state reads as `erasing`, which follows whatever came before. */

import { text } from '../text.js';
import { CORNER, spinner } from './kit.js';

export const STATES = Object.freeze(['leaving', 'not_left', 'erasing', 'refused']);

const WORDS = {
  leaving: 'Leaving your home',
  erasing: 'Erasing',
};
// Notes that stand out: what happened or what to do, then the lines under it.
const NOTES = {
  not_left: ['Remove me in the app', 'I could not leave your home'],
  refused: ['I cannot reset now', 'Nothing was changed', 'Try again later'],
};

const state = (data) => (STATES.includes(data.state) ? data.state : 'erasing');

export default {
  tone: (data) => (Object.hasOwn(NOTES, state(data)) ? 'orange' : 'cyan'),
  slot: CORNER,
  example: { state: 'not_left' },

  draw(ctx, t, { alpha, data }) {
    const now = state(data);
    if (Object.hasOwn(NOTES, now)) {
      const [act, ...lines] = NOTES[now];
      ctx.globalAlpha = alpha;
      text(ctx, act, -10, -8, 22, { weight: 600 });
      ctx.globalAlpha = alpha * 0.65;
      lines.forEach((line, i) => text(ctx, line, -10, 24 + 20 * i, 13, { weight: 500 }));
      return;
    }
    spinner(ctx, -10, -10, 34, t, alpha);
    ctx.globalAlpha = alpha * 0.75;
    text(ctx, WORDS[now], -10, 52, 18, { weight: 600 });
  },
};
