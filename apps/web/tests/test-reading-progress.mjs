import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as progress from '../src/reader/reading-progress.ts';
import * as geometry from '../src/reader/continuous-pdf-state.ts';

const identity = { paperId: 'paper-A', sourceSha256: 'a'.repeat(64), pageCount: 6 };
const saved = {
  schema: 'xuntu-reading-progress@1',
  paper_id: identity.paperId,
  source_sha256: identity.sourceSha256,
  page_count: 6,
  page_index: 3,
  fraction: 0.42,
  zoom: 1.25,
};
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
let failures = 0;
const blockedWriter = progress.createProgressWriter(identity, () => failures++, denied);
blockedWriter.record(saved);
blockedWriter.flush();
assert.equal(failures, 1);
const writer = progress.createProgressWriter(
  identity,
  () => assert.fail(),
  () => storage,
);
writer.record(saved);
writer.flush();
writer.record(saved);
writer.flush();
assert.equal(writes.length, 1, 'deduplicate the same position');
writer.record({ ...saved, page_index: 4 });
writer.record({ ...saved, page_index: 5 });
writer.flush();
assert.equal(JSON.parse(writes.at(-1)[1]).page_index, 5, 'flush the latest accepted sample');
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
function mountReader(readerIdentity = identity, storageProvider = () => storage) {
  const slots = [],
    listeners = new Map();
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
            createProgressWriter: (id, fail) =>
              progress.createProgressWriter(id, fail, storageProvider),
          },
    window: {
      addEventListener: (event, fn) => listeners.set(event, fn),
      removeEventListener: (event) => listeners.delete(event),
    },
  });
  return {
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
sample(state, 4);
reader.flush();
assert.equal(JSON.parse(values.get(key)).page_index, 4);
state.setZoom(1.5);
state = reader.render();
sample(state, 4);
reader.flush();
assert.equal(JSON.parse(values.get(key)).zoom, 1.5);
reader.unmount();

const oldReader = mountReader();
state = oldReader.render();
sample(state, 2, 0.2);
const newReader = mountReader(otherIdentity);
const newState = newReader.render();
sample(newState, 5, 0.3);
oldReader.unmount();
newReader.unmount();
assert.equal(JSON.parse(values.get(key)).page_index, 2);
assert.equal(JSON.parse(values.get(progress.readingProgressKey(otherIdentity))).page_index, 5);
const deniedReader = mountReader(identity, denied);
state = deniedReader.render();
assert.match(state.progressNotice, /无法保存/);
sample(state, 2);
deniedReader.flush();
deniedReader.unmount();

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
  'Reading progress: strict storage, actual hook lifecycle, PDF geometry readiness and resize/clamp passed',
);
