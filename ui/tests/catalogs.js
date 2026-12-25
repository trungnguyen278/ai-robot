// SPDX-License-Identifier: MIT
/* The renderer's catalogs and its catalog module (src/catalog.js, src/names.js), checked
   as ai-platform's catalogs/README.md asks of every component: each catalog against the
   catalogs' schema, every message parses, a translation uses only its English source's
   variables, no message sets `timeZone` or uses `:datetime`, an ID that English lacks is an error and one
   that a translation lacks a warning; the working group's tests, the example messages'
   strings and vectors/showing.json, all from the pinned ai-platform (../../platform);
   and what the screen writes with them: the clock and the status row, in the robot's
   languages and time zone, which link.js takes from the protocol's `state`, and every
   scene's words, translated, and kept on the screen however long a translation is.

   The folders are read from the listings of `python3 -m http.server`, which serves the
   tests (ui/README.md). */

import { Animator } from '../src/animator.js';
import {
  CATALOGS, Catalog, SOURCE, catalogFor, given, languageChain, languagesOf, messageFormat, zoneOf, zoned,
} from '../src/catalog.js';
import { drawFrame } from '../src/draw.js';
import { ROUND_DESIGN, fit } from '../src/layout.js';
import { apply } from '../src/link.js';
import { BLANK, BREAKS, REFUSED, holds, shown } from '../src/names.js';
import { FACE_H, FACE_W } from '../src/pose.js';
import { SCENES } from '../src/scenes/index.js';
import { minute } from '../src/scenes/kit.js';
import { text } from '../src/text.js';
import messageformat from '../third_party/messageformat/messageformat.js';

const { parseMessage, visit } = messageformat;

const PLATFORM = '../../platform';
const LOCALES = '../locales/';
const SCHEMA = `${PLATFORM}/catalogs/schema.json`;
const SUITE = `${PLATFORM}/catalogs/mf2-tests/tests/`;
const EXAMPLES = `${PLATFORM}/catalogs/example-tests.json`;
const SHOWING = `${PLATFORM}/vectors/showing.json`;
const APP_SCHEMA = `${PLATFORM}/protocols/app/schema.json`;
// Fewer cases than this means the pin of ai-platform lost part of the suite (the
// number that ai-app's runner counts, once the suite's own :test: functions are left out).
const SUITE_MIN = 434;
const LAST_CODE_POINT = 0x10ffff;
const SURROGATES = [0xd800, 0xdfff];

async function json(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  return response.json();
}

/** The .json files under the folder `url`, from its server's listings, folders included. */
async function listed(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  const links = [...(await response.text()).matchAll(/href="([^"?#]+)"/g)].map((m) => decodeURIComponent(m[1]));
  const files = [];
  for (const link of links) {
    if (link.startsWith('/') || link.startsWith('.') || link.includes(':')) continue;
    if (link.endsWith('/')) files.push(...(await listed(url + link)));
    else if (link.endsWith('.json')) files.push(url + link);
  }
  return files.sort();
}

// The keywords of the catalogs' schema that this check knows: any other fails it, so that
// a new rule of the schema is never passed over (ai-app checks with Ajv; the page has
// none).
const ANNOTATIONS = ['$schema', 'title', 'description'];
const isObject = (value) => typeof value === 'object' && value !== null && !Array.isArray(value);
const TYPES = { object: isObject, string: (value) => typeof value === 'string' };

/** What in `value`, at `at`, `schema` refuses. */
function refused(schema, value, at) {
  const found = [];
  for (const [keyword, rule] of Object.entries(schema)) {
    if (ANNOTATIONS.includes(keyword)) continue;
    switch (keyword) {
      case 'type':
        if (!TYPES[rule]) found.push(`the check does not know the type ${rule}`);
        else if (!TYPES[rule](value)) found.push(`${at} is not of type ${rule}`);
        break;
      case 'minLength':
        if (typeof value === 'string' && [...value].length < rule) found.push(`${at} is shorter than ${rule}`);
        break;
      case 'pattern':
        if (typeof value === 'string' && !new RegExp(rule, 'u').test(value)) found.push(`${at} does not match ${rule}`);
        break;
      case 'propertyNames':
        if (isObject(value)) for (const key of Object.keys(value)) found.push(...refused(rule, key, `the ID ${key}`));
        break;
      case 'additionalProperties': // the schema has no `properties`: every property is one
        if (isObject(value)) for (const [key, item] of Object.entries(value)) found.push(...refused(rule, item, key));
        break;
      default:
        found.push(`the check does not know the schema's keyword ${keyword}`);
    }
  }
  return found;
}

/** The variables a message is given: those it uses or declares, but not its own locals. */
function variables(message) {
  const used = new Set();
  const locals = new Set();
  visit(parseMessage(message), {
    declaration: (declaration) => {
      if (declaration.type === 'local') locals.add(declaration.name);
    },
    value: (value) => {
      if (value.type === 'variable') used.add(value.name);
    },
  });
  return new Set([...used].filter((name) => !locals.has(name)));
}

/** Whether a message sets the `timeZone` option, which only the code gives (the README). */
function setsTimeZone(message) {
  let sets = false;
  visit(parseMessage(message), {
    options: (options) => {
      sets ||= Object.hasOwn(options, 'timeZone');
    },
  });
  return sets;
}

/** Whether a message uses `:datetime`, which the sides' libraries join by two different
    patterns of CLDR's: a date with a time is `:date` and `:time` (the README, check 2). */
function usesDatetime(message) {
  let uses = false;
  visit(parseMessage(message), {
    functionRef: (ref) => {
      uses ||= ref.name === 'datetime';
    },
  });
  return uses;
}

async function checkFiles(check, fail) {
  const files = (await listed(LOCALES)).map((url) => url.slice(LOCALES.length, -'.json'.length));
  check(files.length > 0, 'catalogs', `no catalog listed in ${LOCALES}: serve the repository with python3 -m http.server`);
  check(JSON.stringify(files) === JSON.stringify(Object.keys(CATALOGS).sort()), 'catalogs',
    `locales/ has ${files.join(', ')}, and catalog.js imports ${Object.keys(CATALOGS).join(', ')}`);
  check(Object.hasOwn(CATALOGS, SOURCE), 'catalogs', `${SOURCE}.json, the source, is missing`);
  const schema = await json(SCHEMA);
  for (const tag of files) {
    const read = await json(`${LOCALES}${tag}.json`);
    check(JSON.stringify(read) === JSON.stringify(CATALOGS[tag]), tag, 'the page has another copy of the file');
    for (const problem of refused(schema, read, tag)) fail(`${tag}.json`, problem);
  }
  const source = CATALOGS[SOURCE] ?? {};
  for (const [tag, messages] of Object.entries(CATALOGS)) {
    for (const [id, message] of Object.entries(messages)) {
      try {
        parseMessage(message);
      } catch (error) {
        fail(`${tag}.json`, `${id} does not parse: ${error.message}`);
        continue;
      }
      if (setsTimeZone(message)) fail(`${tag}.json`, `${id} sets timeZone, which only the code gives`);
      if (usesDatetime(message)) fail(`${tag}.json`, `${id} uses :datetime, where a date and a time are :date and :time`);
      if (tag === SOURCE) continue;
      if (!Object.hasOwn(source, id)) {
        fail(`${tag}.json`, `${id} is not in ${SOURCE}.json`);
        continue;
      }
      const allowed = variables(source[id]);
      for (const name of variables(message)) {
        check(allowed.has(name), `${tag}.json`, `${id}: $${name} is not in ${SOURCE}.json`);
      }
    }
    // A message missing from a translation is a warning, not an error (ADR-0002): it falls back.
    const missing = Object.keys(source).filter((id) => !Object.hasOwn(messages, id));
    if (missing.length) console.warn(`${tag}.json lacks ${missing.join(', ')}: they show in English`);
  }
  check(variables('.local $n = {$count :number}\n{{{$n} and {$name}}}').size === 2
    && setsTimeZone('{$t :time timeZone=|UTC|}') && !setsTimeZone('{$t :time}')
    && usesDatetime('{$t :datetime}') && usesDatetime('{{At {$t :datetime dateStyle=long}}}')
    && !usesDatetime('{$t :date} {$t :time}') && !usesDatetime('{$t :x:datetime}')
    && !usesDatetime('{|datetime|}'), 'catalogs',
  'the checks of variables, of timeZone and of :datetime find nothing');
}

// The working group's tests (the catalogs' README, "The working group's tests"), as
// ai-app's runner gives them to the library, here with the catalog module's functions.
async function checkSuite(fail) {
  const cases = [];
  for (const url of await listed(SUITE)) {
    const data = await json(url);
    for (const test of data.tests) {
      const merged = { ...data.defaultTestProperties, ...test };
      if (!merged.src.includes(':test:')) cases.push([`${url.slice(SUITE.length)}: ${merged.src}`, merged]);
    }
  }
  if (cases.length < SUITE_MIN) fail('mf2 suite', `${cases.length} cases, fewer than ${SUITE_MIN}`);
  for (const [where, test] of cases) {
    const errors = [];
    let text;
    try {
      const format = messageFormat(test.locale ?? 'en-US', test.src, test.bidiIsolation ?? 'none');
      const values = Object.fromEntries((test.params ?? []).map((p) => [p.name, p.value]));
      text = format.format(values, (error) => errors.push(error));
    } catch (error) {
      errors.push(error);
    }
    if ((errors.length > 0) !== ((test.expErrors?.length ?? 0) > 0)) {
      fail('mf2 suite', `${where}: ${errors.length ? 'errors' : 'no error'}, where the suite expects otherwise`);
    }
    if (test.exp !== undefined && text !== test.exp) fail('mf2 suite', `${where}: ${JSON.stringify(text)}`);
  }
  return cases.length;
}

/** An RFC 9557 `datetime` parameter as the catalog module gives it: an instant in the
    zone in its brackets (the README, "The examples' expected strings"). */
function datetime(value) {
  const match = /^([^[]+(?:Z|[+-]\d{2}:\d{2}))\[!?([^\]]+)\]$/.exec(value);
  if (!match) throw new Error(`${value}: a date this runner does not give`);
  return zoned(new Date(match[1]), match[2]);
}

async function checkExamples(fail) {
  const { tests } = await json(EXAMPLES);
  if (!tests.length) fail('examples', 'no example strings');
  for (const test of tests) {
    const where = `${test.description} (${test.locale}, isolation ${test.bidiIsolation})`;
    try {
      const values = Object.fromEntries(
        (test.params ?? []).map((p) => [p.name, p.type === 'datetime' ? datetime(p.value) : p.value]),
      );
      const errors = [];
      const text = messageFormat([test.locale], test.src, test.bidiIsolation)
        .format(given(values, null), (error) => errors.push(error));
      if (errors.length || text !== test.exp) fail('examples', `${where}: ${JSON.stringify(text)}`);
    } catch (error) {
      fail('examples', `${where}: ${error.message}`);
    }
  }
}

async function checkShowing(fail) {
  const { seconds, vectors } = await json(SHOWING);
  if (!vectors.length) fail('showing', 'no vector');
  for (const { id, text, shows } of vectors) {
    const start = performance.now();
    const alone = shown(text);
    const inMessage = given({ value: text }, null).value ?? null;
    if (performance.now() - start > seconds * 1000) fail('showing', `${id}: slower than ${seconds} s`);
    if (alone !== shows) fail('showing', `${id}: ${JSON.stringify(alone)}`);
    if (inMessage !== shows) fail('showing', `${id}: the catalog module gives ${JSON.stringify(inMessage)}`);
  }
}

// names.js writes the app API's $defs/name once more, as code points: held to the pinned
// schema's patterns at every code point, as ai-app's tests hold its own.
async function checkNames(check, fail) {
  const { allOf } = (await json(APP_SCHEMA)).$defs.name;
  const [noControl, showsSomething] = allOf.map((rule) => new RegExp(rule.pattern, 'u'));
  const wrong = { refused: [], blank: [] };
  for (let code = 0; code <= LAST_CODE_POINT; code += 1) {
    if (code >= SURROGATES[0] && code <= SURROGATES[1]) continue;
    const character = String.fromCodePoint(code);
    if (holds(REFUSED, code) === noControl.test(character)) wrong.refused.push(code);
    if (holds(BLANK, code) === showsSomething.test(character)) wrong.blank.push(code);
  }
  for (const [set, codes] of Object.entries(wrong)) {
    if (codes.length) fail('names', `${set} differs from $defs/name at U+${codes[0].toString(16).toUpperCase()} and ${codes.length - 1} more`);
  }
  check(BREAKS.every(([first, last]) => holds(REFUSED, first) && holds(REFUSED, last)), 'names',
    'every line break is a character that no name holds');
}

/** What `name`'s scene writes with `catalog`, piece by piece, with each piece's font. */
function writtenWith(name, catalog, now) {
  const ctx = new OffscreenCanvas(320, 240).getContext('2d');
  const texts = [];
  const fillText = ctx.fillText.bind(ctx);
  ctx.fillText = (value, x, y) => {
    texts.push({ value, font: ctx.font });
    fillText(value, x, y);
  };
  SCENES[name].draw(ctx, 1, { alpha: 1, data: {}, now, status: {}, pixels: 1, catalog });
  return texts;
}

function checkScreen(check) {
  const failures = [];
  const told = (id, language) => failures.push([id, language]);
  // An instant whose date in Ho Chi Minh City is a day after its date in UTC.
  const now = new Date(Date.UTC(2026, 11, 17, 20, 35, 10));
  const english = new Catalog(CATALOGS, ['en'], 'Asia/Ho_Chi_Minh', told);
  const vietnamese = new Catalog(CATALOGS, ['vi'], 'Asia/Ho_Chi_Minh', told);
  const angeles = new Catalog(CATALOGS, ['en'], 'America/Los_Angeles', told);
  const at = (catalog) => ({ time: catalog.text('clock.time', { now }), date: catalog.text('clock.date', { now }) });
  const en = at(english);
  const vi = at(vietnamese);
  const la = at(angeles);
  check(en.time.includes('3:35') && /AM/.test(en.time) && /Fri/.test(en.date) && /18/.test(en.date), 'clock',
    `in English, in the robot's zone, it shows ${en.time} ${en.date}`);
  check(vi.time.includes('3:35') && !/AM/.test(vi.time) && /18/.test(vi.date) && /12/.test(vi.date), 'clock',
    `in Vietnamese it shows ${vi.time} ${vi.date}`);
  check(la.time.includes('12:35') && /PM/.test(la.time) && /Thu/.test(la.date) && /17/.test(la.date), 'clock',
    `in Los Angeles it shows ${la.time} ${la.date}`);
  const british = new Catalog(CATALOGS, ['en-GB'], 'Asia/Ho_Chi_Minh', told);
  check(/18 Dec/.test(british.text('clock.date', { now })), 'catalog', 'a British robot\'s dates must be British');
  check(failures.length === 0, 'catalog', `messages failed: ${JSON.stringify(failures)}`);

  // The hands, in the zone: across a change of offset within one catalog, and in a zone
  // whose offset is not whole hours.
  const wall = (catalog, ms) => JSON.stringify(catalog.wall(new Date(ms)));
  const york = new Catalog(CATALOGS, ['en'], 'America/New_York', told);
  check(wall(york, Date.UTC(2026, 2, 8, 6, 59, 59)) === JSON.stringify({ hours: 1, minutes: 59, seconds: 59 })
    && wall(york, Date.UTC(2026, 2, 8, 7, 0, 30, 500)) === JSON.stringify({ hours: 3, minutes: 0, seconds: 30.5 }),
  'clock', 'the hands must follow the zone into summer time');
  const kathmandu = new Catalog(CATALOGS, ['en'], 'Asia/Kathmandu', told);
  check(wall(kathmandu, now.getTime()) === JSON.stringify({ hours: 2, minutes: 20, seconds: 10 }), 'clock',
    'the hands must keep a zone\'s quarter hours');

  // The scene: the hands' zone, the texts of its catalog, and the time shrunk to its room.
  const scene = (catalog) => writtenWith('clock', catalog, now);
  const shownTime = (texts) => texts.slice(0, -1).map((t) => t.value).join('');
  const noon = new Date(Date.UTC(2026, 11, 18, 5, 35)); // 12:35 in the robot's zone
  const wide = writtenWith('clock', english, noon);
  const narrow = writtenWith('clock', vietnamese, noon);
  check(shownTime(scene(english)) === english.text('clock.time', { now: minute(now) })
    && scene(english).at(-1).value === english.text('clock.date', { now: minute(now) }), 'clock',
  'the scene must write its catalog\'s time and date');
  const size = (font) => Number(/([\d.]+)px/.exec(font)?.[1]);
  check(size(wide[0].font) < 34 && size(narrow[0].font) === 34, 'clock',
    `a time too wide for its room must shrink, and only then: ${wide[0].font}, ${narrow[0].font}`);
  const wordy = new Catalog({
    en: { ...CATALOGS.en, 'clock.date': 'Friday, the eighteenth of December, two thousand and twenty-six' },
  }, ['en'], 'Asia/Ho_Chi_Minh', told);
  const long = writtenWith('clock', wordy, now).at(-1);
  check(size(long.font) < 14 && size(scene(english).at(-1).font) === 14, 'clock',
    `a date too wide for its room must shrink, and only then: ${long.font}`);

  // text() in a room: drawn and measured no wider than it, and at its size when it fits.
  const room = new OffscreenCanvas(320, 240).getContext('2d');
  const words = 'A text wider than its room';
  const natural = text(room, words, 0, 0, 20);
  const within = text(room, words, 0, 0, 20, { room: natural / 2 });
  check(within === natural / 2 && room.measureText(words).width <= (natural / 2) * 1.02
    && text(room, words, 0, 0, 20, { room: natural * 2 }) === natural && size(room.font) === 20, 'text',
  `a text must shrink to its room, and only then: ${natural}, ${within}, ${room.font}`);

  // The status row's time.
  const ctx = new OffscreenCanvas(320, 240).getContext('2d');
  const texts = [];
  const fillText = ctx.fillText.bind(ctx);
  ctx.fillText = (value, x, y) => {
    texts.push(value);
    fillText(value, x, y);
  };
  drawFrame(ctx, fit(320, 240, 'rect'), new Animator().frame(1), { status: {}, now, catalog: vietnamese });
  check(texts.includes(vietnamese.text('status.time', { now: minute(now) })), 'status',
    `the status row writes ${JSON.stringify(texts)}`);
}

// What a scene writes, in face units: each text's words, and the ends of its line as
// drawn, at the size it was drawn.
function drawnWith(name, catalog, now, data = {}, status = {}) {
  const ctx = new OffscreenCanvas(320, 240).getContext('2d');
  const texts = [];
  const fillText = ctx.fillText.bind(ctx);
  ctx.fillText = (value, x, y) => {
    const width = ctx.measureText(value).width;
    const start = { center: x - width / 2, right: x - width, end: x - width }[ctx.textAlign] ?? x;
    const transform = ctx.getTransform();
    const ends = [start, start + width].map((at) => transform.transformPoint(new DOMPoint(at, y)));
    texts.push({ value, ends });
    fillText(value, x, y);
  };
  SCENES[name].draw(ctx, 1, { alpha: 1, data, now, status, pixels: 1, catalog });
  return texts;
}

// The scenes' words, each in a state that writes it, in the order written.
const sceneWords = (at) => [
  ['setup', { state: 'code', code: '12345678', link: 'setup:2:3F7A:12345678' }, ['setup.code']],
  ['setup', { state: 'connecting' }, ['setup.connecting']],
  ['setup', { state: 'connected' }, ['setup.connected']],
  ['setup', { state: 'closed' }, ['setup.closed']],
  ['setup', { state: 'unavailable' },
    ['setup.unavailable.title', 'setup.unavailable.why', 'setup.unavailable.act', 'setup.unavailable.service']],
  ['setup', { state: 'held' }, ['setup.held.title', 'setup.held.home', 'setup.held.reset', 'setup.held.act']],
  ['reset', { state: 'leaving' }, ['reset.leaving']],
  ['reset', { state: 'erasing' }, ['reset.erasing']],
  ['reset', { state: 'not_left' }, ['reset.not_left.title', 'reset.not_left.why']],
  ['reset', { state: 'refused' }, ['reset.refused.title', 'reset.refused.unchanged', 'reset.refused.later']],
  ['timer', { duration: 60 }, ['timer.label']],
  ['timer', { ends_at: at - 1, duration: 60 }, ['timer.done']],
  ['weather', { condition: 'clear' }, ['weather.clear']],
  ['weather', { condition: 'partly-cloudy' }, ['weather.partly_cloudy']],
  ['weather', { condition: 'cloudy' }, ['weather.cloudy']],
  ['weather', { condition: 'rain' }, ['weather.rain']],
  ['weather', { condition: 'storm' }, ['weather.storm']],
  ['weather', { condition: 'snow' }, ['weather.snow']],
  ['weather', { condition: 'fog' }, ['weather.fog']],
  ['charging', {}, ['charging.title']],
];

function checkSceneWords(check) {
  const failures = [];
  const told = (id, language) => failures.push([id, language]);
  const now = new Date(Date.UTC(2026, 11, 17, 20, 35, 10));
  const cases = sceneWords(now.getTime() / 1000);
  const english = new Catalog(CATALOGS, ['en'], 'UTC', told);
  const vietnamese = new Catalog(CATALOGS, ['vi'], 'UTC', told);
  const inOrder = (said, words) => words.length === said.reduce((i, value) => i + (value === words[i]), 0);

  // In Vietnamese, every word is the catalog's, and translated.
  for (const [name, data, ids] of cases) {
    const said = drawnWith(name, vietnamese, now, data).map((t) => t.value);
    const words = ids.map((id) => vietnamese.text(id));
    check(inOrder(said, words) && ids.every((id) => vietnamese.text(id) !== english.text(id)), name,
      `in Vietnamese, ${JSON.stringify(data)} must write ${JSON.stringify(words)}, not ${JSON.stringify(said)}`);
  }

  // Words far longer than their room still keep to the face area of every screen: a
  // rectangle's, and a round screen's disc.
  const wordy = Object.fromEntries(cases.flatMap(([, , ids]) => ids)
    .map((id) => [id, `The words of ${id}, written out at far greater length than they are`]));
  const long = new Catalog({ en: { ...CATALOGS.en, ...wordy } }, ['en'], 'UTC', told);
  const inside = ({ x, y }) => Math.abs(x) <= FACE_W / 2 + 0.5 && Math.abs(y) <= FACE_H / 2
    && Math.hypot(x, y) <= ROUND_DESIGN / 2 + 0.5;
  for (const [name, data, ids] of cases) {
    const texts = drawnWith(name, long, now, data).filter((t) => Object.values(wordy).includes(t.value));
    const out = texts.filter((t) => !t.ends.every(inside)).map((t) => t.value);
    check(texts.length === ids.length && out.length === 0, name,
      `long words, ${JSON.stringify(data)}, must keep to the screen: ${texts.length} of ${ids.length} written, out ${JSON.stringify(out)}`);
  }

  // The battery's level is the catalog's, wherever it is written.
  const battery = new Catalog({ en: { ...CATALOGS.en, 'battery.level': 'Battery {$level :percent}' } }, ['en'],
    'UTC', told);
  const level = battery.text('battery.level', { level: 0.42 });
  check(level.startsWith('Battery') && level.includes('42%') && english.text('battery.level', { level: 0.42 }).includes('42%')
    && vietnamese.text('battery.level', { level: 0.42 }).includes('42%'), 'battery', `a level reads ${level}`);
  const charging = drawnWith('charging', battery, now, {}, { battery: 42 }).map((t) => t.value);
  check(charging.includes(level), 'charging', `the level must be the catalog's: ${JSON.stringify(charging)}`);
  for (const shape of ['rect', 'round']) {
    const ctx = new OffscreenCanvas(360, 360).getContext('2d');
    const texts = [];
    const fillText = ctx.fillText.bind(ctx);
    ctx.fillText = (value, x, y) => {
      texts.push(value);
      fillText(value, x, y);
    };
    drawFrame(ctx, fit(360, 360, shape), new Animator().frame(1), { status: { battery: 42 }, now, catalog: battery });
    check(texts.includes(level), 'status', `${shape}, the level must be the catalog's: ${JSON.stringify(texts)}`);
  }
  check(failures.length === 0, 'catalog', `messages failed: ${JSON.stringify(failures)}`);
}

function checkModule(check) {
  check(JSON.stringify(languageChain(['pt-BR', 'VI'], ['en', 'vi', 'pt'])) === JSON.stringify(['pt', 'vi', 'en']),
    'catalog', 'the language chain must look up by RFC 4647, then end in English');
  const told = [];
  const catalog = new Catalog(
    { en: { a: 'A {$x}' }, vi: { a: '{$x :no-such-function}' } }, ['vi'], 'UTC', (id, language) => told.push(`${id} ${language}`),
  );
  check(catalog.text('a', { x: 'b' }) === 'A \u2068b\u2069', 'catalog', 'a failed message must fall back, isolated');
  catalog.text('a', { x: 'c' });
  check(JSON.stringify(told) === JSON.stringify(['a vi']), 'catalog', `failures told: ${JSON.stringify(told)}`);
  check(catalog.text('a', { x: ' \u200b' }) === 'a' && told.includes('a en'), 'catalog',
    'a value that shows nothing must fail the message, as a missing one does');
  check(catalog.text('no.such.message') === 'no.such.message', 'catalog', 'a missing message must show its ID');
  check(catalogFor({ languages: ['vi'], zone: 'UTC' }) === catalogFor({ languages: ['vi'], zone: 'UTC' })
    && catalogFor({ languages: ['vi'], zone: 'UTC' }) !== catalogFor({ languages: ['en'], zone: 'UTC' }), 'catalog',
  'a catalog must be kept while the languages and zone stay, and only then');
  check(catalogFor().zone === new Intl.DateTimeFormat().resolvedOptions().timeZone, 'catalog',
    'without the robot\'s zone, the page\'s own');
  check(JSON.stringify(languagesOf(['x y', 'vi', 3])) === JSON.stringify(['vi']) && languagesOf('vi') === null
    && languagesOf([]) === null && zoneOf('Mars/Olympus') === null && zoneOf('Asia/Tokyo') === 'Asia/Tokyo'
    && zoneOf(7) === null, 'catalog', 'malformed languages or zones must read as the page\'s own');

  // The protocol's state carries them; missing or malformed, the page's own.
  const player = { animator: { set() {}, setScene() {} }, status: {}, offset: 0, now: () => 0 };
  apply({ type: 'state', face: {}, languages: ['en', 'vi'], time_zone: 'Asia/Tokyo' }, player);
  check(JSON.stringify(player.locale) === JSON.stringify({ languages: ['en', 'vi'], zone: 'Asia/Tokyo' }), 'state',
    'the robot\'s languages and zone not applied');
  apply({ type: 'state', face: {}, languages: 'vi', time_zone: 'Nowhere/Else' }, player);
  check(JSON.stringify(player.locale) === JSON.stringify({ languages: null, zone: null }), 'state',
    'malformed languages and zone must read as the page\'s own');
  apply({ type: 'state', face: {} }, player);
  check(JSON.stringify(player.locale) === JSON.stringify({ languages: null, zone: null }), 'state',
    'missing languages and zone must read as the page\'s own');

  // The software's clock: a time no Date holds would stop the clock's drawing, every frame.
  apply({ type: 'hello', time: 1e300 }, player);
  apply({ type: 'hello', time: 8.64e12 + 1 }, player); // a second past the last instant
  apply({ type: 'hello', time: '60' }, player);
  check(player.offset === 0, 'link',
    `a time that is no number, or that no Date holds, must leave the clock as it was: ${player.offset}`);
  apply({ type: 'hello', time: Date.now() / 1000 + 60 }, player);
  check(Math.abs(player.offset - 60) < 1, 'link', `a valid time must set the clock: ${player.offset}`);
}

/** Every check of this file; returns the number of the working group's cases run. */
export async function checkCatalogs(check, fail) {
  await checkFiles(check, fail);
  const cases = await checkSuite(fail);
  await checkExamples(fail);
  await checkShowing(fail);
  await checkNames(check, fail);
  checkModule(check);
  checkScreen(check);
  checkSceneWords(check);
  return cases;
}
