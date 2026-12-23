// SPDX-License-Identifier: MIT
/* Values that people write, from outside the catalogs, such as a place's name: what the
   screen shows of one (ai-platform's ADR-0021, and its vectors/showing.json, which
   ui/tests/catalogs.js runs). The app API's schema writes these characters as the
   patterns of `$defs/name` (platform/protocols/app/schema.json); they are written here
   once more, as code points, and the tests hold them to those patterns at every code
   point. */

// The characters that no name holds, by $defs/name's first pattern: the control
// characters; the line and paragraph separators; and those that set the direction of
// text: the marks U+061C, U+200E and U+200F, the embeddings and overrides, the isolates.
// Each range is its first and last code point.
export const REFUSED = Object.freeze([
  [0x0000, 0x001f],
  [0x007f, 0x009f],
  [0x061c, 0x061c],
  [0x200e, 0x200f],
  [0x2028, 0x202e],
  [0x2066, 0x2069],
]);

// Those of them that break or separate text, each shown as one space (the app API's
// Names): the bidi classes B and S of UAX #9, the form feed and the line separator.
export const BREAKS = Object.freeze([
  [0x0009, 0x000d],
  [0x001c, 0x001f],
  [0x0085, 0x0085],
  [0x2028, 0x2029],
]);

// The characters that show nothing, by $defs/name's second pattern: Unicode 18.0's
// White_Space and Default_Ignorable_Code_Point, and U+2800, the blank Braille pattern.
export const BLANK = Object.freeze([
  [0x0009, 0x000d],
  [0x0020, 0x0020],
  [0x0085, 0x0085],
  [0x00a0, 0x00a0],
  [0x00ad, 0x00ad],
  [0x034f, 0x034f],
  [0x061c, 0x061c],
  [0x115f, 0x1160],
  [0x1680, 0x1680],
  [0x17b4, 0x17b5],
  [0x180b, 0x180f],
  [0x2000, 0x200f],
  [0x2028, 0x202f],
  [0x205f, 0x206f],
  [0x2800, 0x2800],
  [0x3000, 0x3000],
  [0x3164, 0x3164],
  [0xfe00, 0xfe0f],
  [0xfeff, 0xfeff],
  [0xffa0, 0xffa0],
  [0xfff0, 0xfff8],
  [0x1bca0, 0x1bca3],
  [0x1d173, 0x1d17a],
  [0xe0000, 0xe0fff],
]);

// A carriage return then a line feed: one line break, one newline function (the Unicode
// Standard, section 5.8.1, Table 5-2), which shows as one space.
const CR_LF = '\r\n';
const LF = '\n';

/** Whether `ranges` hold the code point `code`. */
export const holds = (ranges, code) => ranges.some(([first, last]) => code >= first && code <= last);

/** `value` as every side shows a string from outside its catalogs, isolated or not, and
    alone: each line break and separator as one space, a carriage return then a line feed
    as one, and without the other characters that no name holds, so that it cannot end
    the isolate around it or turn the text around it. `null` when what is left shows
    nothing, of spaces or characters that show nothing: the screen then shows what it
    shows for a missing value. The rest stays as written (ADR-0021, decision 3). */
export function shown(value) {
  let shows = '';
  let visible = false;
  for (const character of value.split(CR_LF).join(LF)) {
    const code = character.codePointAt(0);
    if (holds(REFUSED, code)) {
      if (holds(BREAKS, code)) shows += ' ';
    } else {
      shows += character;
      visible ||= !holds(BLANK, code);
    }
  }
  return visible ? shows : null;
}
