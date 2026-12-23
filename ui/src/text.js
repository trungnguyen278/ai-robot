// SPDX-License-Identifier: MIT
/* Text on the canvas: one font for the whole screen, digits that keep their place,
   text that shrinks to the room it has, and cutting text to a length. */

export function font(size, weight = 700) {
  return `${weight} ${size}px system-ui, -apple-system, "Segoe UI", sans-serif`;
}

/** Draw `value` at x, y and return its width: at `size`, or smaller if it would be wider
    than `room`, as a text in another language may be. */
export function text(ctx, value, x, y, size, { weight = 700, align = 'center', room = Infinity } = {}) {
  ctx.font = font(size, weight);
  const width = ctx.measureText(value).width;
  if (width > room) ctx.font = font((size * room) / width, weight);
  ctx.textAlign = align;
  ctx.textBaseline = 'middle';
  ctx.fillText(value, x, y);
  return Math.min(width, room);
}

/** Draw `value` centred on x, y with every digit, of any script, in a cell of the same
    width, so that a changing digit never shifts the others (canvas text has no tabular
    figures); at `size`, or smaller if it would be wider than `room`. */
export function digits(ctx, value, x, y, size, room = Infinity) {
  const chars = [...value];
  const cells = (at) => {
    ctx.font = font(at);
    return chars.map((c) => (/\p{Nd}/u.test(c) ? 0.62 * at : ctx.measureText(c).width + 0.06 * at));
  };
  const sum = (widths) => widths.reduce((total, w) => total + w, 0);
  let widths = cells(size);
  if (sum(widths) > room) widths = cells((size * room) / sum(widths));
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  let left = x - sum(widths) / 2;
  chars.forEach((c, i) => {
    ctx.fillText(c, left + widths[i] / 2, y);
    left += widths[i];
  });
}

/** At most `length` characters of `value`: characters, not UTF-16 units, so that
    an emoji is never cut in half. */
export const clip = (value, length) => [...value].slice(0, length).join('');
