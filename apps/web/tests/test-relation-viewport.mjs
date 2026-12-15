import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as geometry from '../src/guide/relation-viewport.ts';

// A pointer's graph coordinate should stay fixed through zoom, including a centred small stage.
for (const oldZoom of [0.4, 1, 1.5]) {
  const before = geometry.graphPointAt(oldZoom, 1000, 400, 250 * oldZoom, 200 * oldZoom, 180, 120);
  const afterScroll = geometry.graphScrollAt(before, 2, 1000, 1200, 400, 300, 180, 120);
  const after = geometry.graphPointAt(2, 1000, 400, afterScroll.left, afterScroll.top, 180, 120);
  assert(Math.abs(before.x - after.x) < 0.0001);
  assert(Math.abs(before.y - after.y) < 0.0001);
}
const centred = geometry.graphPointAt(0.25, 1000, 600, 0, 0, 300, 150);
assert.equal(centred.x, 500);
assert.deepEqual(geometry.graphScrollAt(centred, 1, 1000, 1200, 600, 400, 300, 150), {
  left: 200,
  top: 450,
});
assert.equal(geometry.clampGraphZoom(99), 3);
assert.equal(geometry.clampGraphZoom(0.01), 0.15);

// Execute the real hook to check passive wheel handling, mode changes and observer cleanup.
const source = ts.transpileModule(
  readFileSync(new URL('../src/guide/useRelationViewport.ts', import.meta.url), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText;
const slots = [],
  observers = [];
let cursor = 0,
  effects = [],
  dirty = true,
  expanded = false,
  width = 1000,
  height = 1200,
  view;
const same = (a, b) => a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]));
const react = {
  useState(initial) {
    const i = cursor++;
    if (!(i in slots)) slots[i] = initial;
    return [
      slots[i],
      (value) => {
        if (!Object.is(slots[i], value)) {
          slots[i] = value;
          dirty = true;
        }
      },
    ];
  },
  useRef(initial) {
    return (slots[cursor++] ??= { current: initial });
  },
  useLayoutEffect(fn, deps) {
    const i = cursor++;
    if (!same(slots[i]?.deps, deps))
      effects.push(() => {
        slots[i]?.cleanup?.();
        slots[i] = { deps, cleanup: fn() };
      });
  },
};
const exports = {};
runInNewContext(source, {
  exports,
  require: (name) => (name === 'react' ? react : geometry),
  ResizeObserver: class {
    constructor(fn) {
      this.fn = fn;
      observers.push(this);
    }
    observe() {
      this.active = true;
    }
    disconnect() {
      this.active = false;
    }
  },
});
function render() {
  dirty = true;
  let count = 0;
  while (dirty) {
    assert(count++ < 20, 'Hook must settle');
    dirty = false;
    cursor = 0;
    effects = [];
    view = exports.useRelationViewport(width, height, expanded, { x: 500, y: 550 });
    for (const effect of effects) effect();
  }
  return view;
}
const handlers = new Map();
const element = {
  clientWidth: 500,
  clientHeight: 400,
  scrollLeft: 0,
  scrollTop: 0,
  scrollTo({ left, top }) {
    this.scrollLeft = left;
    this.scrollTop = top;
  },
  getBoundingClientRect: () => ({ left: 10, top: 20 }),
  addEventListener(name, fn, options) {
    assert.equal(options.passive, false);
    handlers.set(name, fn);
  },
  removeEventListener(name, fn) {
    if (handlers.get(name) === fn) handlers.delete(name);
  },
};
render().setElement(element);
render();
assert(view.autoFit);
assert(Math.abs(view.zoom - 380 / 1200) < 0.0001);
element.clientHeight = 500;
observers.find((o) => o.active).fn();
render();
assert.equal(view.zoom, 0.4, 'Fitted view follows reader pane resizing');
view.changeZoom(1);
render();
assert.equal(view.autoFit, false);
let prevented = 0;
const wheel = {
  ctrlKey: false,
  metaKey: false,
  deltaY: -120,
  deltaMode: 0,
  clientX: 260,
  clientY: 220,
  preventDefault() {
    prevented++;
  },
};
handlers.get('wheel')(wheel);
render();
assert.equal(prevented, 0, 'Ordinary wheel scroll remains native');
assert.equal(view.zoom, 1);
const oldPoint = geometry.graphPointAt(
  view.zoom,
  width,
  element.clientWidth,
  element.scrollLeft,
  element.scrollTop,
  250,
  200,
);
handlers.get('wheel')({ ...wheel, ctrlKey: true });
render();
assert.equal(prevented, 1);
assert(view.zoom > 1);
const newPoint = geometry.graphPointAt(
  view.zoom,
  width,
  element.clientWidth,
  element.scrollLeft,
  element.scrollTop,
  250,
  200,
);
assert(Math.abs(oldPoint.x - newPoint.x) < 0.0001);
assert(Math.abs(oldPoint.y - newPoint.y) < 0.0001);
const manualZoom = view.zoom;
element.clientHeight = 420;
observers.find((o) => o.active).fn();
render();
assert.equal(view.zoom, manualZoom, 'Resizing does not discard manual zoom');
expanded = true;
render();
assert.equal(view.zoom, 1, 'Large editor opens at a readable 100%');
assert.equal(element.scrollLeft, 250);
assert.equal(element.scrollTop, 340);
element.clientWidth = 0;
expanded = false;
render();
assert(view.autoFit, 'Collapsing into a hidden tab must still restore fit mode');
element.clientWidth = 500;
observers.find((o) => o.active).fn();
render();
width = 1500;
render();
assert.equal(view.zoom, 480 / 1500, 'Fit uses new graph bounds');
view.setElement(null);
render();
assert.equal(handlers.size, 0);
assert(!observers.some((o) => o.active));
console.log(
  'Graph viewport: anchored zoom, native scrolling, fit/manual modes, resizing, expansion and listener cleanup passed.',
);
