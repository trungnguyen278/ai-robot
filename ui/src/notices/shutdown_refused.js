// SPDX-License-Identifier: MIT
/* A refused shutdown: the system did not shut the robot down when a press of its power
   button asked it to, or did not answer (docs/decisions/0034-the-words-of-a-refused-shutdown.md).
   The words are KDE Plasma's (plasma-workspace e7e23d44, formatShutdownInhibitors, read
   2026-12-24): that the robot cannot shut down; then, when one program blocks it, "who
   is currently blocking shutdown: why"; when several do, "The following applications
   are currently blocking shutdown:" and a "who: why" line for each, as Windows lists
   them too, then how many more; with none named, that something prevents it, as KDE
   says that an unknown application does.

   Data: `blockers` (optional), each another program's lock, with `who` and `why` as it
   gave them (either may be empty), or one of the robot's own, by its `reason`, whose
   words are the catalog's; `more` (optional), how many more block it, a whole number.
   A who or a why that shows nothing (names.js) is one not given. */

import { shown } from '../names.js';
import { clip } from '../text.js';

export const WHO_LENGTH = 64; // characters, as in the protocol's vocabulary
export const WHY_LENGTH = 160;
export const REASONS = Object.freeze(['power_key']); // the robot's own locks, as there

const ID = 'notice.shutdown_refused';

const isObject = (value) => value !== null && typeof value === 'object';

/** A string's text as the screen shows it, cut to `length`; null if there is none. */
const said = (value, length) => (typeof value === 'string' ? shown(clip(value, length)) : null);

/** Who blocks the shutdown and why, as the screen writes them (`why` null if there is
    none), or null for an item that is not a blocker. */
function blocking(blocker, catalog) {
  if (typeof blocker.reason === 'string') {
    const known = REASONS.includes(blocker.reason);
    return { who: catalog.text(`${ID}.robot`), why: known ? catalog.text(`${ID}.reason.${blocker.reason}`) : null };
  }
  if (typeof blocker.who !== 'string' && typeof blocker.why !== 'string') return null;
  return { who: said(blocker.who, WHO_LENGTH) ?? catalog.text(`${ID}.unnamed`), why: said(blocker.why, WHY_LENGTH) };
}

/** The line of one blocker in `form`, `one` or `item`, with its why or without. */
const line = (form, { who, why }, catalog) =>
  (why === null ? catalog.text(`${ID}.${form}_who`, { who }) : catalog.text(`${ID}.${form}`, { who, why }));

export default {
  tone: 'orange',
  example: {
    blockers: [{ who: 'Backup', why: 'Copying the photos to the server' }, { reason: 'power_key' }],
    more: 2,
  },

  words(data, catalog) {
    const items = Array.isArray(data.blockers) ? data.blockers.filter(isObject) : [];
    const blockers = items.map((blocker) => blocking(blocker, catalog)).filter((blocker) => blocker !== null);
    const more = Number.isInteger(data.more) && data.more > 0 ? data.more : 0;
    const title = catalog.text(`${ID}.title`);
    if (blockers.length === 0) return { title, lines: [catalog.text(`${ID}.unknown`)] };
    if (blockers.length === 1 && more === 0) return { title, lines: [line('one', blockers[0], catalog)] };
    const lines = [catalog.text(`${ID}.several`), ...blockers.map((blocker) => line('item', blocker, catalog))];
    if (more > 0) lines.push(catalog.text(`${ID}.more`, { count: more }));
    return { title, lines };
  },
};
