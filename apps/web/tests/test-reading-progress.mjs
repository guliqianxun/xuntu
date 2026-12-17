import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as progress from '../src/reader/reading-progress.ts';
import * as geometry from '../src/reader/continuous-pdf-state.ts';

const identity = { paperId: 'paper-A', sourceSha256: 'a'.repeat(64), pageCount: 6 };
const saved = {
  schema: 'xuntu-reading-progress@2',
  paper_id: identity.paperId,
  source_sha256: identity.sourceSha256,
  page_count: 6,
  page_index: 3,
  fraction: 0.42,
  zoom: 1.25,
  updated_at: 1000,
};
// As browsers kept it before places had a time.
const legacy = { ...saved, schema: 'xuntu-reading-progress@1' };
delete legacy.updated_at;
const values = new Map();
const writes = [];
const storage = {
  getItem: (key) => values.get(key) ?? null,
  setItem: (key, value) => {
    values.set(key, value);
    writes.push([key, value]);
  },
};
const key = progress.readingProgressKey(identity);
values.set(key, JSON.stringify(saved));
assert.deepEqual(progress.readReadingProgress(identity, () => storage).progress, saved);
values.set(key, JSON.stringify(legacy));
assert.deepEqual(
  progress.readReadingProgress(identity, () => storage).progress,
  { ...saved, updated_at: 0 },
  'a place without a time is read, as one of unknown age',
);
values.set(key, JSON.stringify({ ...saved, updated_at: Date.now() / 1000 + 3600 }));
assert.equal(
  progress.readReadingProgress(identity, () => storage).progress.updated_at,
  0,
  'a time still to come is not trusted',
);
for (const patch of [
  { extra: 1 },
  { page_index: -1 },
  { page_index: 6 },
  { page_index: true },
  { fraction: NaN },
  { fraction: Infinity },
  { fraction: -0.1 },
  { fraction: 1.1 },
  { zoom: 9 },
  { zoom: 0.2 },
  { zoom: true },
  { updated_at: -1 },
  { updated_at: NaN },
  { updated_at: undefined },
  { page_count: 7 },
  { paper_id: 'other' },
  { source_sha256: 'b'.repeat(64) },
])
  assert.equal(progress.validReadingProgress({ ...saved, ...patch }, identity), false);
for (const raw of [
  '{',
  'null',
  '[]',
  'x'.repeat(1025),
  JSON.stringify({ ...saved, zoom: undefined }),
]) {
  values.set(key, raw);
  assert.equal(progress.readReadingProgress(identity, () => storage).progress, null);
}
const denied = () => {
  throw new Error('storage denied');
};
assert.equal(progress.readReadingProgress(identity, denied).unavailable, true);
assert.equal(progress.readReadingProgress(identity, () => ({ getItem: denied })).unavailable, true);
const accepted = [];
const writer = progress.createProgressWriter(identity, (value) => accepted.push(value), 60_000);
writer.record({ ...saved, page_index: 4 });
writer.record({ ...saved, page_index: 5 });
writer.record({ ...saved, page_index: 9 });
assert.equal(accepted.length, 0, 'writes are throttled');
writer.flush();
writer.flush();
assert.deepEqual(
  accepted.map((value) => value.page_index),
  [5],
  'flush the latest accepted sample, once',
);
const otherIdentity = { ...identity, sourceSha256: 'b'.repeat(64) };
assert.notEqual(progress.readingProgressKey(otherIdentity), key);
assert.equal(progress.readReadingProgress(otherIdentity, () => storage).progress, null);

// Execute the actual hook with isolated React state slots/effect lifetimes and real storage helpers.
const hookSource = ts.transpileModule(
  readFileSync(new URL('../src/reader/useReadingProgress.ts', import.meta.url), 'utf8'),
  {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  },
).outputText;
/** The library, answering when told to. */
function createLibrary() {
  const library = { saved: [], asked: 0 };
  library.answer = new Promise((resolve, reject) => {
    library.say = async (value) => {
      if (value instanceof Error) reject(value);
      else resolve(value);
      await settle();
    };
  });
  return library;
}
const settle = () => new Promise((resolve) => setImmediate(resolve));
class Element {
  constructor(inPages) {
    this.inPages = inPages;
  }
  closest(selector) {
    return selector === '.paper-reader-canvas' ? this : null;
  }
  querySelector(selector) {
    return this.inPages && selector === '.continuous-pdf-pages' ? {} : null;
  }
}
function mountReader(
  readerIdentity = identity,
  storageProvider = () => storage,
  library = createLibrary(),
) {
  const slots = [],
    listeners = new Map();
  const timers = [];
  let cursor = 0,
    effects = [];
  const sameDeps = (a, b) =>
    a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]));
  const react = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [
        slots[index],
        (value) => {
          slots[index] = typeof value === 'function' ? value(slots[index]) : value;
        },
      ];
    },
    useRef(initial) {
      const index = cursor++;
      return (slots[index] ??= { current: initial });
    },
    useCallback(fn, deps) {
      const index = cursor++;
      if (!sameDeps(slots[index]?.deps, deps)) slots[index] = { fn, deps };
      return slots[index].fn;
    },
    useEffect(fn, deps) {
      const index = cursor++;
      if (!sameDeps(slots[index]?.deps, deps))
        effects.push(() => {
          slots[index]?.cleanup?.();
          slots[index] = { deps, cleanup: fn() };
        });
    },
  };
  const exports = {};
  runInNewContext(hookSource, {
    exports,
    require: (name) =>
      name === 'react'
        ? react
        : {
            ...progress,
            readReadingProgress: (id) => progress.readReadingProgress(id, storageProvider),
            saveBrowserProgress: (id, value) =>
              progress.saveBrowserProgress(id, value, storageProvider),
            loadLibraryProgress: () => {
              library.asked += 1;
              return library.answer;
            },
            saveLibraryProgress: (_id, value) => void library.saved.push(value),
          },
    Element,
    setTimeout: (fn) => timers.push(fn),
    clearTimeout: (id) => delete timers[id - 1],
    window: {
      addEventListener: (event, fn) => listeners.set(event, fn),
      removeEventListener: (event) => listeners.delete(event),
    },
  });
  return {
    library,
    touch: (inPages = true) => listeners.get('wheel')({ target: new Element(inPages) }),
    runTimers: () => timers.splice(0).forEach((fn) => fn?.()),
    render(active = true) {
      cursor = 0;
      effects = [];
      const result = exports.useReadingProgress(readerIdentity, active);
      effects.forEach((fn) => fn());
      return result;
    },
    flush() {
      listeners.get('pagehide')?.();
    },
    unmount() {
      slots.forEach((slot) => slot?.cleanup?.());
    },
  };
}
const sample = (reader, index, fraction = 0.5, request = reader.navigation.request) =>
  reader.onReadingPosition({ anchor: { index, fraction }, navigationRequest: request });
values.set(key, JSON.stringify(saved));
writes.length = 0;
const reader = mountReader();
let state = reader.render();
assert.equal(state.zoom, 1.25);
assert.equal(state.navigation.page, 4);
assert.equal(state.navigation.fraction, 0.42);
state = reader.render(false);
sample(state, 0);
reader.flush();
assert.equal(writes.length, 0);
state = reader.render();
sample(state, 3, 0.42);
sample(state, 3, 0.421);
reader.flush();
assert.equal(writes.length, 0, 'coming to rest on the saved place is not reading it again');
sample(state, 4);
reader.flush();
assert.equal(JSON.parse(values.get(key)).page_index, 4);
assert.ok(JSON.parse(values.get(key)).updated_at > 1000);
assert.deepEqual(
  reader.library.saved.map((value) => value.page_index),
  [4],
  'a closing page hands its last place to the library too',
);
writes.length = 0;
sample(state, 4, 0.501);
reader.flush();
assert.equal(writes.length, 0, 'laying the same place out again does not make it newer');
state.setZoom(1.5);
state = reader.render();
sample(state, 4);
reader.flush();
assert.equal(JSON.parse(values.get(key)).zoom, 1.5);
reader.unmount();

const oldReader = mountReader();
state = oldReader.render();
sample(state, 4);
sample(state, 2, 0.2);
const newReader = mountReader(otherIdentity);
const newState = newReader.render();
sample(newState, 0, 0);
sample(newState, 5, 0.3);
oldReader.unmount();
newReader.unmount();
assert.equal(JSON.parse(values.get(key)).page_index, 2);
assert.equal(JSON.parse(values.get(progress.readingProgressKey(otherIdentity))).page_index, 5);
const deniedReader = mountReader(identity, denied);
state = deniedReader.render();
assert.match(state.progressNotice, /无法保存/);
await deniedReader.library.say({ ...saved, page_index: 1 });
state = deniedReader.render();
assert.equal(state.navigation.page, 2, 'the library works without browser storage');
sample(state, 1, 0.42);
sample(state, 2);
deniedReader.flush();
assert.equal(deniedReader.library.saved.at(-1).page_index, 2);
deniedReader.unmount();

/** Opens the document with this in the browser, and returns the reader before the library answers. */
function open(local) {
  values.clear();
  if (local) values.set(key, JSON.stringify(local));
  const opened = mountReader();
  opened.state = opened.render();
  return opened;
}
const local = () => JSON.parse(values.get(key));

// A browser with nothing of its own: wait for the library instead of showing page 1 first.
let opened = open(null);
assert.equal(opened.state.placed, false);
await opened.library.say(saved);
state = opened.render();
assert.deepEqual(
  [state.placed, state.page, state.navigation.page, state.navigation.fraction, state.zoom],
  [true, 4, 4, 0.42, 1.25],
);
assert.deepEqual(local(), saved, 'kept here for the next time, with its own time');
sample(state, 3, 0.4199);
opened.flush();
assert.equal(opened.library.saved.length, 0, 'what came from the library is not sent back as new');
opened.unmount();

// Nothing anywhere, a library that fails, and one that is slow: page 1, without a word.
for (const reply of [null, new Error('offline'), undefined]) {
  opened = open(null);
  if (reply === undefined) opened.runTimers();
  else await opened.library.say(reply);
  state = opened.render();
  assert.deepEqual([state.placed, state.page, state.progressNotice], [true, 1, '']);
  opened.unmount();
}

// A place kept here shows at once. The library's replaces it only when it is the later one.
for (const [here, stored, page, sent] of [
  [saved, { ...saved, page_index: 5, updated_at: 2000 }, 6, []],
  [saved, { ...saved, page_index: 5, updated_at: 500 }, 4, [1000]],
  [saved, null, 4, [1000]],
  // From before places had a time: handed over, but never against what the library has.
  [legacy, null, 4, [0]],
  [legacy, { ...saved, page_index: 5, updated_at: 1 }, 6, []],
  [legacy, { ...saved, page_index: 5, updated_at: 0 }, 6, []],
]) {
  opened = open(here);
  assert.deepEqual([opened.state.placed, opened.state.page], [true, 4]);
  await opened.library.say(stored);
  state = opened.render();
  assert.equal(state.navigation.page, page);
  assert.deepEqual(
    opened.library.saved.map((value) => value.updated_at),
    sent,
  );
  assert.equal(local().page_index, page - 1);
  opened.unmount();
}
opened = open(legacy);
await opened.library.say(new Error('offline'));
opened.unmount();
assert.deepEqual(local(), legacy, 'kept for the next try when the library cannot be reached');

// An answer that comes once reading has begun leaves the page alone.
const late = { ...saved, page_index: 0, updated_at: Date.now() / 1000 };
for (const begin of [
  (it) => it.touch(),
  (it) => {
    sample(it.state, 3, 0.42);
    sample(it.state, 3, 0.6);
  },
  (it) => it.state.navigate(4),
  (it) => it.state.setZoom(1.5),
]) {
  opened = open(saved);
  begin(opened);
  opened.render();
  await opened.library.say(late);
  assert.equal(opened.render().navigation.page, 4);
  opened.unmount();
}
opened = open(saved);
opened.touch(false);
await opened.library.say(late);
assert.equal(opened.render().navigation.page, 1, 'nothing was on screen to read yet');
opened.unmount();

// Closed before the answer: no change to what is kept here.
opened = open(saved);
opened.unmount();
await opened.library.say(late);
assert.deepEqual(local(), saved);

// What goes over the wire, and that a failed save stays quiet.
const requests = [];
globalThis.fetch = async (url, options) => {
  requests.push([url, options]);
  if (options.method === 'PUT') throw new TypeError('Failed to fetch');
  const { source_sha256, page_index, fraction, zoom, updated_at } = saved;
  return Response.json({ source_sha256, page_index, fraction, zoom, updated_at });
};
assert.deepEqual(await progress.loadLibraryProgress(identity), saved);
progress.saveLibraryProgress(identity, saved);
await settle();
assert.equal(
  requests[0][0],
  `/api/papers/paper-A/reading-position?source_sha256=${identity.sourceSha256}`,
);
assert.equal(requests[1][1].keepalive, true, 'the last save outlives the page');
assert.deepEqual(Object.keys(JSON.parse(requests[1][1].body)), [
  'source_sha256',
  'page_index',
  'fraction',
  'zoom',
  'updated_at',
]);

// Run the production ContinuousPdfPages measurement/layout callbacks, including browser clamping.
const component = ts.createSourceFile(
  'ContinuousPdfPages.tsx',
  readFileSync(new URL('../src/reader/ContinuousPdfPages.tsx', import.meta.url), 'utf8'),
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let measure, layout;
function visit(node) {
  if (ts.isVariableDeclaration(node) && node.name.getText(component) === 'measureVisible')
    measure = node.initializer.arguments[0];
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(component) === 'useLayoutEffect' &&
    node.arguments[0]?.getText(component).includes('lastNavigation.current !==')
  )
    layout = node.arguments[0];
  ts.forEachChild(node, visit);
}
visit(component);
assert.ok(measure && layout);
let offset = 0,
  maxOffset = Infinity;
const scroll = {
  clientHeight: 600,
  get scrollTop() {
    return offset;
  },
  set scrollTop(value) {
    offset = Math.min(maxOffset, value);
  },
};
const observations = [];
const estimated = geometry.layoutPdfPages(Array(6).fill(Math.SQRT2), 600);
const context = {
  ...geometry,
  active: true,
  width: 600,
  metadataReady: false,
  metadataSettled: false,
  pages: estimated,
  navigation: { page: 4, fraction: 0.42, request: 0 },
  lastNavigation: { current: -1 },
  pendingNavigation: { current: false },
  wasActive: { current: false },
  layoutSettled: { current: false },
  layoutFrame: { current: null },
  measureRegisteredPage: { current: null },
  readingAnchor: { current: { index: 0, fraction: 0 } },
  previousLayout: { current: estimated },
  scrollElement: { current: scroll },
  contentTop: () => 0,
  selectionPages: { current: new Map() },
  positionCallback: { current: (value) => observations.push(value) },
  gesture: { current: null },
  retain() {},
  setRange() {},
  pageCallback: { current() {} },
};
const compile = (node) =>
  ts.transpileModule('(' + node.getText(component) + ')', {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
const frames = new Map();
let frameId = 0;
context.requestAnimationFrame = (fn) => {
  frames.set(++frameId, fn);
  return frameId;
};
context.cancelAnimationFrame = (id) => frames.delete(id);
const nextFrame = () => {
  const current = [...frames.values()];
  frames.clear();
  current.forEach((fn) => fn());
};
context.measureVisible = runInNewContext(compile(measure), context);
context.measureRegisteredPage.current = context.measureVisible;
const applyLayout = runInNewContext(compile(layout), context);
applyLayout();
nextFrame();
assert.equal(observations.length, 0);
assert.equal(context.readingAnchor.current.index, 3);
context.pages = geometry.layoutPdfPages([1.5, 1.2, 1.83, 1.33, 1.58, 1.67], 600);
context.metadataReady = true;
context.metadataSettled = true;
context.measureVisible();
assert.equal(observations.length, 0, 'wait for the new layout to be applied');
applyLayout();
nextFrame();
assert.equal(observations.length, 0, 'wait for a real registered PDF viewport');
context.selectionPages.current.set(4, { viewport: { width: 600 } });
context.measureVisible();
assert.equal(observations.at(-1).anchor.index, 3);
assert.ok(Math.abs(observations.at(-1).anchor.fraction - 0.42) < 1e-10);
context.width = 900;
context.pages = geometry.layoutPdfPages([1.5, 1.2, 1.83, 1.33, 1.58, 1.67], 900);
offset = 0;
context.measureVisible();
applyLayout();
nextFrame();
assert.equal(context.readingAnchor.current.index, 3);
context.selectionPages.current.set(4, { viewport: { width: 900 } });
context.measureVisible();
assert.ok(Math.abs(observations.at(-1).anchor.fraction - 0.42) < 1e-10);
context.navigation = { page: 6, fraction: 0.99, request: 1 };
maxOffset = context.pages.at(-1).bottom - scroll.clientHeight;
context.selectionPages.current.set(6, { viewport: { width: 900 } });
applyLayout();
nextFrame();
assert.equal(context.pendingNavigation.current, false);
assert.equal(offset, maxOffset);
assert.ok(observations.at(-1).anchor.fraction < 0.99);
const count = observations.length;
context.active = false;
offset = 0;
context.measureVisible();
assert.equal(observations.length, count);

// Hiding a scroll container can reset its DOM offset. Reopening must first restore
// the logical anchor, even if children register their viewports before the parent layout effect.
context.active = false;
applyLayout();
context.active = true;
context.measureVisible();
assert.equal(
  observations.length,
  count,
  'do not sample the reset scroll position before reactivation layout',
);
// Before the parent's reading-focus layout effect runs, the pane expands to the whole
// document; the browser cannot scroll it. No measurement may consume this transient zero.
const reachableMaximum = maxOffset;
scroll.clientHeight = context.pages.at(-1).bottom;
maxOffset = 0;
applyLayout();
context.measureVisible();
assert.equal(offset, 0);
assert.equal(observations.length, count);
assert.equal(context.readingAnchor.current.index, 5);
// The parent constrains the height during the same commit; the scheduled frame restores it.
scroll.clientHeight = 600;
maxOffset = reachableMaximum;
nextFrame();
assert.equal(offset, maxOffset);
assert.equal(observations.at(-1).anchor.index, 5);

// A single metadata read failure must not turn restoration into a permanent scroll lock.
context.metadataReady = false;
context.metadataSettled = true;
context.navigation = { page: 2, fraction: 0.2, request: 2 };
context.selectionPages.current.set(2, { viewport: { width: 900 } });
const beforeFailure = observations.length;
applyLayout();
nextFrame();
assert.equal(context.pendingNavigation.current, false);
const afterRestore = offset;
offset += 250;
context.measureVisible();
assert.equal(offset, afterRestore + 250, 'failed metadata leaves normal user scrolling free');
assert.equal(
  observations.length,
  beforeFailure,
  'incomplete page dimensions must not overwrite saved progress',
);

console.log(
  'Reading progress: strict storage, library sync, actual hook lifecycle, PDF geometry readiness and resize/clamp passed',
);
