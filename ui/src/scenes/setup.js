// SPDX-License-Identifier: MIT
/* Set-up: the code the owner scans or types into the app, to set the robot up over
   Bluetooth LE (platform/protocols/setup/README.md), then how set-up is going.

   Data: `state`, one of STATES:
   - `code`: the code, as a QR code and in digits, with the discriminator that tells
     robots apart. `code` is 8 digits, `discriminator` 4 hexadecimal digits, and `link`
     what the QR code holds;
   - `connected`: an app is setting the robot up;
   - `connecting`: set-up is done, and the robot waits for its server to accept it;
   - `closed`: the robot is not set up, and a tap opens set-up;
   - `unavailable`: the robot cannot be set up, since a part inside it is not
     responding (docs/decisions/0026-a-reset-clears-the-tpm.md, decision 7). It stays on
     a robot that is not set up, out of service until that part responds, and shows for a
     few seconds on one that is, when its owner asks for set-up;
   - `held`: the robot's home holds it, as after a set-up by someone outside that home:
     it belongs to a home, a person there confirms or removes it in their app, a factory
     reset makes it a new robot, and a tap opens set-up (docs/decisions/0037-held-for-its-home.md).
   An unknown state reads as `closed`; a code or a link that is not one shows dashes
   or an empty frame. The QR code is drawn dark on light, without glow, so that
   cameras read it. Its words are the catalogs' (catalog.js), each given its room. */

import qrcodegen from '../../third_party/qrcodegen/qrcodegen.js';
import { TAU } from '../math.js';
import { SETTINGS } from '../settings.js';
import { BACKGROUND, rgba } from '../tones.js';
import { clip, digits, text } from '../text.js';
import { CORNER, cached, spinner } from './kit.js';

export const STATES = Object.freeze(['code', 'connected', 'connecting', 'closed', 'unavailable', 'held']);
export const CODE_LENGTH = 8; // digits, as in the protocol's vocabulary
export const DISCRIMINATOR_LENGTH = 4;
export const LINK_LENGTH = 256; // characters, as in the protocol's vocabulary

const CARD = { x: -72, y: 12, side: 136, r: 10 }; // the QR code's light square
const QUIET = 4; // modules of light margin around a QR code (ISO/IEC 18004)
const COLUMN = 80; // the x of the text beside the QR code
const COLUMN_ROOM = 152; // its width: from the QR code's edge to the screen's
const ROOM = 280; // the width of the text under the face, centred on x = -10

const codes = new Map(); // link -> its QR code (null if it cannot be one), most recent last

/** The QR code of `link`, encoded once. */
function qrCode(link) {
  if (codes.has(link)) return codes.get(link);
  let code = null;
  try {
    code = qrcodegen.QrCode.encodeText(link, qrcodegen.QrCode.Ecc.MEDIUM);
  } catch {
    code = null; // too long to be a QR code
  }
  codes.set(link, code);
  if (codes.size > SETTINGS.cache.codes) codes.delete(codes.keys().next().value);
  return code;
}

function drawCard(ctx, link, pixels) {
  const { x, y, side, r } = CARD;
  const box = { x: x - side / 2, y: y - side / 2, w: side, h: side };
  ctx.save();
  ctx.shadowBlur = 0; // a glow would blur the modules
  const code = typeof link === 'string' && link && link.length <= LINK_LENGTH ? qrCode(link) : null;
  cached(ctx, `setup-qr|${code ? link : ''}`, box, pixels, (c) => {
    c.beginPath();
    c.roundRect(box.x, box.y, box.w, box.h, r);
    if (!code) {
      c.lineWidth = 3;
      c.stroke();
      return;
    }
    c.fill();
    const module = side / (code.size + 2 * QUIET);
    c.fillStyle = rgba(BACKGROUND);
    c.beginPath(); // one path, so that touching modules leave no seam
    for (let row = 0; row < code.size; row += 1) {
      for (let col = 0; col < code.size; col += 1) {
        if (code.getModule(col, row)) {
          c.rect(box.x + (QUIET + col) * module, box.y + (QUIET + row) * module, module, module);
        }
      }
    }
    c.fill();
  });
  ctx.restore();
}

function drawCode(ctx, data, alpha, pixels, catalog) {
  ctx.globalAlpha = alpha;
  drawCard(ctx, data.link, pixels);
  const code = typeof data.code === 'string' && /^[0-9]{8}$/.test(data.code) ? data.code : '-'.repeat(CODE_LENGTH);
  const half = CODE_LENGTH / 2;
  ctx.globalAlpha = alpha * 0.65;
  text(ctx, catalog.text('setup.code'), COLUMN, -16, 12, { weight: 500, room: COLUMN_ROOM });
  ctx.globalAlpha = alpha;
  digits(ctx, code.slice(0, half), COLUMN, 20, 32);
  digits(ctx, code.slice(half), COLUMN, 56, 32);
  if (typeof data.discriminator === 'string' && data.discriminator) {
    ctx.globalAlpha = alpha * 0.5;
    text(ctx, clip(data.discriminator, DISCRIMINATOR_LENGTH), COLUMN, 88, 12, { weight: 500 });
  }
}

// The catalogs' message of each state under a spinner.
const WORDS = {
  connected: 'setup.connected',
  connecting: 'setup.connecting',
};
// Notes, a title then its lines: what, why, then what to do.
const NOTES = {
  unavailable: [
    'setup.unavailable.title',
    'setup.unavailable.why',
    'setup.unavailable.act',
    'setup.unavailable.service',
  ],
  held: ['setup.held.title', 'setup.held.home', 'setup.held.reset', 'setup.held.act'],
};

const state = (data) => (STATES.includes(data.state) ? data.state : 'closed');

export default {
  // A fault stands out; a hold is no fault of the robot's.
  tone: (data) => (state(data) === 'unavailable' ? 'orange' : 'cyan'),
  slot: CORNER,
  example: { state: 'code', code: '12345678', discriminator: '3F7A', link: 'setup:2:3F7A:12345678' },

  draw(ctx, t, { alpha, data, pixels, catalog }) {
    const now = state(data);
    if (now === 'code') {
      drawCode(ctx, data, alpha, pixels, catalog);
      return;
    }
    if (NOTES[now]) {
      const [title, ...lines] = NOTES[now];
      ctx.globalAlpha = alpha;
      text(ctx, catalog.text(title), -10, -28, 22, { weight: 600, room: ROOM });
      ctx.globalAlpha = alpha * 0.65;
      lines.forEach((line, i) => text(ctx, catalog.text(line), -10, 4 + 20 * i, 13, { weight: 500, room: ROOM }));
      return;
    }
    if (now === 'closed') {
      ctx.globalAlpha = alpha * (0.75 + 0.25 * Math.cos(TAU * t * 0.4)); // a slow breath
      text(ctx, catalog.text('setup.closed'), -10, 0, 22, { weight: 600, room: ROOM });
      return;
    }
    spinner(ctx, -10, -10, 34, t, alpha);
    ctx.globalAlpha = alpha * 0.75;
    text(ctx, catalog.text(WORDS[now]), -10, 52, 18, { weight: 600, room: ROOM });
  },
};
