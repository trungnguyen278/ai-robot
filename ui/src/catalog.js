// SPDX-License-Identifier: MIT
/* Every text the screen writes, from Unicode MessageFormat 2 messages in locales/, looked
   up along the robot's languages, then English (ai-platform's catalogs/README.md, its
   ADR-0002 and ADR-0007, where the robot's renderer is a component of its own). Dates
   and times come from CLDR, through Intl, never by hand, and an instant shows in the
   robot's time zone, which the software sends with its languages
   (protocol/screen/README.md, `state`); without them, the page's own. */

import messageformat from '../third_party/messageformat/messageformat.js';
import en from '../locales/en.json' with { type: 'json' };
import vi from '../locales/vi.json' with { type: 'json' };
import { shown } from './names.js';

const { DraftFunctions, MessageFormat } = messageformat;

/** The source language: it has every message, and every look-up ends with it (ADR-0002). */
export const SOURCE = 'en';
/** Each language's messages, by BCP 47 tag. */
export const CATALOGS = Object.freeze({ en, vi });

/** A minute, in milliseconds. */
export const MINUTE_MS = 60 * 1000;

/** A message ready to format in `locales`, with the functions that dates need: LDML
    48.2's :date, :time and :datetime, which `messageformat` has only in its
    `DraftFunctions` (the catalogs' README). `isolation` is MF2's bidiIsolation:
    'default' for text a person reads, 'none' for text that becomes data. */
export function messageFormat(locales, source, isolation) {
  return new MessageFormat(locales, source, { bidiIsolation: isolation, functions: DraftFunctions });
}

/** Tags by their lower case, since BCP 47 tags match whatever their case. */
const byCase = (tags) => new Map(tags.map((tag) => [tag.toLowerCase(), tag]));

/** The tag of `tags` that RFC 4647's lookup finds for `wanted`: `pt-BR`, else `pt`. */
function lookUp(wanted, tags) {
  const subtags = wanted.toLowerCase().split('-');
  for (let count = subtags.length; count > 0; count--) {
    const match = tags.get(subtags.slice(0, count).join('-'));
    if (match !== undefined) return match;
  }
  return undefined;
}

/** Whether `tag` is a BCP 47 tag that Intl takes. */
function wellFormed(tag) {
  try {
    return typeof tag === 'string' && Intl.getCanonicalLocales(tag).length === 1;
  } catch {
    return false;
  }
}

/** The languages to look messages up in: each of `preferred` that `available` has, in
    order, matched by RFC 4647's lookup (`pt-BR`, then `pt`), and the source last. */
export function languageChain(preferred, available) {
  const tags = byCase(available);
  const chain = [];
  for (const wanted of [...preferred, SOURCE]) {
    const match = lookUp(wanted, tags);
    if (match !== undefined && !chain.includes(match)) chain.push(match);
  }
  return chain;
}

/** The protocol's `languages`: its well-formed tags, in order, or null for the page's own. */
export function languagesOf(value) {
  const tags = Array.isArray(value) ? value.filter(wellFormed) : [];
  return tags.length ? tags : null;
}

/** The protocol's `time_zone`, if Intl knows it, or null for the page's own. */
export function zoneOf(value) {
  if (typeof value !== 'string' || !value) return null;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: value });
    return value;
  } catch {
    return null;
  }
}

/** `date` as MF2 takes an instant in `zone`: its `valueOf()` is the instant, and its
    `options.timeZone` the zone, which :date and :time take as an override option of
    the operand (the catalogs' README; LDML 49, Date and Time Override Options). */
export const zoned = (date, zone) => ({ valueOf: () => date.getTime(), options: { timeZone: zone } });

/** `values` as a message is given them: each `Date` an instant in `zone`, and each string
    as every side shows one (names.js): one that shows nothing is left out, as a missing
    value is, and the message fails. */
export function given(values, zone) {
  const shows = {};
  for (const [key, value] of Object.entries(values)) {
    const kept = value instanceof Date ? zoned(value, zone) : typeof value === 'string' ? shown(value) : value;
    if (kept !== null) shows[key] = kept;
  }
  return shows;
}

export class Catalog {
  /** `catalogs` for a robot whose languages are `preferred` (BCP 47 tags, the owner's
      order) and whose time zone is `zone` (an IANA name). `onFailure(id, language)` is
      told once of each message that does not format in a language: never its values,
      which may be personal. */
  constructor(catalogs, preferred, zone, onFailure) {
    this.catalogs = catalogs;
    this.zone = zone;
    this.onFailure = onFailure;
    this.languages = languageChain(preferred, Object.keys(catalogs));
    // The locales each language formats in: the robot's own tags that chose it, then the
    // language itself, so that an `en` message has a British robot's dates (`en-GB`).
    const tags = byCase(Object.keys(catalogs));
    this.locales = new Map(this.languages.map((language) => [
      language,
      [...new Set([...preferred.filter((tag) => lookUp(tag, tags) === language), language])],
    ]));
    this.formats = new Map();
    this.failed = new Set();
    this.last = new Map(); // id -> the values and text it gave last, since a frame asks again
    this.wallMinute = NaN; // the minute whose offset `wallOffset` holds
    this.wallOffset = 0;
    this.wallParts = new Intl.DateTimeFormat('en-US', {
      timeZone: zone, hourCycle: 'h23',
      year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric',
    });
  }

  /** Message `id` with `values`, in the first of the languages that formats it without
      error, or the ID if none does. Each value is isolated, as on every screen, so that
      one written right to left cannot reorder the text around it. */
  text(id, values = {}) {
    const key = JSON.stringify(values);
    const last = this.last.get(id);
    if (last?.key === key) return last.text;
    const text = this.formatted(id, values);
    this.last.set(id, { key, text });
    return text;
  }

  formatted(id, values) {
    const shows = given(values, this.zone);
    for (const language of this.languages) {
      const source = this.catalogs[language]?.[id];
      if (source === undefined) continue;
      let failed = false;
      try {
        const text = this.format(language, source).format(shows, () => {
          failed = true;
        });
        if (!failed) return text;
      } catch {
        // A message that does not parse fails as one that does not format.
      }
      const where = `${language}\n${id}`;
      if (!this.failed.has(where)) {
        this.failed.add(where);
        this.onFailure(id, language);
      }
    }
    return id; // English lacks it too, which the catalogs' checks refuse
  }

  format(language, source) {
    const key = `${language}\n${source}`;
    let format = this.formats.get(key);
    if (format === undefined) {
      format = messageFormat(this.locales.get(language), source, 'default');
      this.formats.set(key, format);
    }
    return format;
  }

  /** The time of day that `date` is in the robot's zone, for a clock's hands: hours from
      0 to 23, minutes, and seconds with their fraction. */
  wall(date) {
    const ms = date.getTime();
    const minute = Math.floor(ms / MINUTE_MS);
    if (minute !== this.wallMinute) {
      // A zone's offset changes only on a minute, so one look-up serves the whole minute.
      const start = minute * MINUTE_MS;
      const parts = Object.fromEntries(this.wallParts.formatToParts(start).map((p) => [p.type, Number(p.value)]));
      const local = new Date(0);
      local.setUTCFullYear(parts.year, parts.month - 1, parts.day);
      local.setUTCHours(parts.hour, parts.minute, parts.second, 0);
      this.wallOffset = local.getTime() - start;
      this.wallMinute = minute;
    }
    const local = new Date(ms + this.wallOffset);
    return {
      hours: local.getUTCHours(),
      minutes: local.getUTCMinutes(),
      seconds: local.getUTCSeconds() + local.getUTCMilliseconds() / 1000,
    };
  }
}

const warn = (id, language) => console.warn(`catalog: message ${id} did not format in ${language}`);
let cached = { key: null, catalog: null };
// The browser's time zone, read once a page: resolving it builds a formatter, too costly
// for every frame. The page uses it only until the robot's zone comes, and in the studio.
let pageZone = null;

/** The catalog for `languages` and `zone` (null for the page's own: its browser's
    languages and time zone), kept while they stay the same. */
export function catalogFor({ languages = null, zone = null } = {}) {
  const preferred = languages ?? languagesOf([...(navigator.languages ?? [])]) ?? [];
  const where = zone ?? (pageZone ??= new Intl.DateTimeFormat().resolvedOptions().timeZone);
  const key = JSON.stringify([preferred, where]);
  if (cached.key !== key) cached = { key, catalog: new Catalog(CATALOGS, preferred, where, warn) };
  return cached.catalog;
}
