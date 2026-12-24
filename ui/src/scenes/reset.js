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
   An unknown state reads as `erasing`, which follows whatever came before. Its words are
   the catalogs' (catalog.js), each given its room. */

import { text } from '../text.js';
import { CORNER, spinner } from './kit.js';

export const STATES = Object.freeze(['leaving', 'not_left', 'erasing', 'refused']);

const ROOM = 280; // the width of the text under the face, centred on x = -10
// The catalogs' message of each state under a spinner.
const WORDS = {
  leaving: 'reset.leaving',
  erasing: 'reset.erasing',
};
// Notes that stand out: what happened or what to do, then the lines under it.
const NOTES = {
  not_left: ['reset.not_left.title', 'reset.not_left.why'],
  refused: ['reset.refused.title', 'reset.refused.unchanged', 'reset.refused.later'],
};

const state = (data) => (STATES.includes(data.state) ? data.state : 'erasing');

export default {
  tone: (data) => (Object.hasOwn(NOTES, state(data)) ? 'orange' : 'cyan'),
  slot: CORNER,
  example: { state: 'not_left' },

  draw(ctx, t, { alpha, data, catalog }) {
    const now = state(data);
    if (Object.hasOwn(NOTES, now)) {
      const [act, ...lines] = NOTES[now];
      ctx.globalAlpha = alpha;
      text(ctx, catalog.text(act), -10, -8, 22, { weight: 600, room: ROOM });
      ctx.globalAlpha = alpha * 0.65;
      lines.forEach((line, i) => text(ctx, catalog.text(line), -10, 24 + 20 * i, 13, { weight: 500, room: ROOM }));
      return;
    }
    spinner(ctx, -10, -10, 34, t, alpha);
    ctx.globalAlpha = alpha * 0.75;
    text(ctx, catalog.text(WORDS[now]), -10, 52, 18, { weight: 600, room: ROOM });
  },
};
