// SPDX-License-Identifier: MIT
/* Notices: short messages over the face, such as why the robot cannot shut down, which
   the software shows for a time (protocol/screen/README.md, Notices). notice.js shows
   them; these are their words and their look.

   Each notice gives:
   - `tone`: its colour (tones.js);
   - `example`: sample data, for the studio and the tests;
   - `words(data, catalog)`: its title and its lines, `{ title, lines }`, written from
     the software's `data` with `catalog` (catalog.js: the texts in the robot's
     languages). Data it cannot read is left out, as a scene leaves it.

   The names and data the software relies on are listed in
   protocol/screen/vocabulary.json. */

import shutdown_refused from './shutdown_refused.js';

export const NOTICES = { shutdown_refused };

// The look every notice shares, in CSS pixels at the screen's own size: a card at the
// top of the screen, where GNOME shows its notifications (help.gnome.org,
// shell-notifications, read 2026-12-24), below the status row of a rectangular screen,
// that grows in as GNOME's banner does: from nine tenths of its size, fading in
// (gnome-shell js/ui/messageTray.js at 119761e, read 2026-12-24).
export const LOOK = Object.freeze({
  top: 8, // below the status row, or the top of a round screen's square
  side: 16, // kept clear on each side of a narrow screen
  width: 640, // the card's widest
  padding: Object.freeze({ y: 14, x: 22 }),
  radius: 16,
  border: 0.45, // the opacity of its edge, in its tone
  background: 0.94, // its opacity, over the face
  title: Object.freeze({ size: 22, weight: 700 }),
  line: Object.freeze({ size: 18, weight: 500, opacity: 0.85, gap: 4 }),
  from: 0.9, // its size as it starts to grow in
});
