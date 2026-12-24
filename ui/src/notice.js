// SPDX-License-Identifier: MIT
/* The notice over the face (protocol/screen/README.md, Notices): a short message, such
   as why the robot cannot shut down. The software names the notice and gives its data,
   and takes it away after its time; this writes its words in the robot's languages
   (notices/) and shows them at the top of the screen, over the face, a scene and a
   panel. It takes no touch: a tap lands on what lies under it.

   In HTML rather than on the canvas, as panels are, for what the browser brings: text
   that wraps, in any script, and reading aloud. */

import { ROUND_INSET, STATUS_SHARE } from './layout.js';
import { LOOK, NOTICES } from './notices/index.js';
import { SETTINGS } from './settings.js';
import { font } from './text.js';
import { BACKGROUND, TONES, rgba } from './tones.js';

const INK = TONES.white.rgb;
const STYLE = 'notice-style'; // the id of the style sheet, added once to a page

function styleSheet() {
  const fade = `${SETTINGS.notice.fade}s`;
  const { padding, title, line } = LOOK;
  return `
.notice { position: fixed; left: 0; right: 0; top: calc(${(STATUS_SHARE * 100).toFixed(3)}% + ${LOOK.top}px);
  z-index: 11; display: flex; justify-content: center; padding: 0 ${LOOK.side}px; pointer-events: none;
  user-select: none; -webkit-user-select: none; visibility: hidden; opacity: 0; transform: scale(${LOOK.from});
  transform-origin: 50% 0; transition: opacity ${fade} ease-out, transform ${fade} ease-out, visibility 0s ${fade}; }
.notice.round { top: ${(ROUND_INSET * 100).toFixed(2)}vmin; padding: 0 ${(ROUND_INSET * 100).toFixed(2)}vmin; }
.notice.shown { visibility: visible; opacity: 1; transform: none; transition-delay: 0s; }
.notice .card { box-sizing: border-box; width: 100%; max-width: ${LOOK.width}px; padding: ${padding.y}px ${padding.x}px;
  border-radius: ${LOOK.radius}px; border: 1px solid rgb(var(--tone) / ${LOOK.border});
  background: ${rgba(BACKGROUND, LOOK.background)}; color: ${rgba(INK, 1)}; overflow-wrap: anywhere; }
.notice .title { margin: 0; font: ${font(title.size, title.weight)}; line-height: 1.3; color: rgb(var(--tone)); }
.notice .line { margin: ${line.gap}px 0 0; font: ${font(line.size, line.weight)}; line-height: 1.35;
  color: ${rgba(INK, line.opacity)}; }
`;
}

const isObject = (value) => value !== null && typeof value === 'object';

export class NoticeView {
  /** Shows notices in `root`, at the top of the screen. `shape` is the screen's, `rect`
      or `round`. */
  constructor(root, { shape = 'rect' } = {}) {
    this.root = root;
    this.document = root.ownerDocument;
    this.words = null; // on screen: the title and lines, as JSON
    if (!this.document.getElementById(STYLE)) {
      const sheet = this.document.createElement('style');
      sheet.id = STYLE;
      sheet.textContent = styleSheet();
      this.document.head.append(sheet);
    }
    root.classList.add('notice');
    root.setAttribute('role', 'alert'); // read aloud as it comes, and as it changes
    this.card = this.document.createElement('div');
    this.card.className = 'card';
    root.replaceChildren(this.card);
    this.setShape(shape);
  }

  setShape(shape) {
    this.root.classList.toggle('round', shape === 'round');
  }

  /** Show `notice`, `{ name, data }` as the software sent it, in the words of
      `catalog` (catalog.js); `null`, or a notice this renderer does not know, shows
      none. The same words again change nothing, so that they are not read again. */
  show(notice, catalog) {
    const name = isObject(notice) && typeof notice.name === 'string' ? notice.name : null;
    const spec = name !== null && Object.hasOwn(NOTICES, name) ? NOTICES[name] : null;
    if (spec === null) {
      this.hide();
      return;
    }
    const { title, lines } = spec.words(isObject(notice.data) ? notice.data : {}, catalog);
    const words = JSON.stringify([spec.tone, title, lines]);
    if (words !== this.words) {
      this.words = words;
      const tone = (TONES[spec.tone] ?? TONES.white).rgb;
      this.root.style.setProperty('--tone', tone.join(' '));
      const heading = this.document.createElement('p');
      heading.className = 'title';
      heading.textContent = title;
      const shown = lines.map((text) => {
        const paragraph = this.document.createElement('p');
        paragraph.className = 'line';
        paragraph.textContent = text;
        return paragraph;
      });
      this.card.replaceChildren(heading, ...shown);
    }
    this.root.classList.add('shown');
  }

  /** Take the notice away: when the software does, and when the link to it drops,
      since it could then no longer take it away. */
  hide() {
    this.words = null;
    this.root.classList.remove('shown');
  }

  /** Whether a notice shows. */
  get shown() {
    return this.root.classList.contains('shown');
  }
}
