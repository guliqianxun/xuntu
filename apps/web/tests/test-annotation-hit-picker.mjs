import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { annotationsAtPoint, annotationHitIdentity } from '../src/reader/annotation-hit-state.ts';
import { HIGHLIGHT_COLORS } from '../src/reader/highlight-editor-state.ts';
import * as positions from '../src/reader/pdf-positions.mjs';

const first = {
  id: 'first',
  type: 'highlight',
  text: 'Older <excerpt>',
  comment: 'First comment',
  color: '#ffd400',
  position: {
    pageIndex: 0,
    rects: [[10, 10, 30, 30]],
    additionalPages: [{ pageIndex: 1, rects: [[10, 50, 30, 70]] }],
  },
};
const second = {
  ...first,
  id: 'second',
  text: 'Other excerpt',
  comment: 'Second comment',
  color: '#2ea8e5',
};
const area = {
  ...first,
  id: 'area',
  type: 'image',
  color: '#123456',
  text: 'Not an image quote',
  position: { pageIndex: 0, rects: [[10, 10, 30, 30]], nextPageRects: [[10, 50, 30, 70]] },
};
const visible = [first, second, area];
const before = JSON.stringify(visible);
assert.deepEqual(
  annotationsAtPoint(visible, 1, 20, 20).map((item) => item.id),
  ['area', 'second', 'first'],
);
assert.deepEqual(
  annotationsAtPoint(visible, 2, 20, 60).map((item) => item.id),
  ['area', 'second', 'first'],
);
assert.equal(annotationsAtPoint(visible, 2, 20, 60)[2], first, 'Keep exact source records');
assert.deepEqual(annotationsAtPoint(visible, 3, 20, 60), []);
assert.deepEqual(annotationsAtPoint([first], 1, 31, 20), []);
assert.deepEqual(annotationsAtPoint([{ ...first, type: 'ink' }], 1, 20, 20), []);
assert.equal(JSON.stringify(visible), before, 'Drawing order and saved records remain unchanged');

const acknowledged = structuredClone(visible);
acknowledged[0].comment = 'Saved comment';
acknowledged[0].color = '#ff6666';
acknowledged[0].position = {
  additionalPages: acknowledged[0].position.additionalPages,
  rects: first.position.rects,
  pageIndex: 0,
};
assert.equal(
  annotationHitIdentity(visible),
  annotationHitIdentity(acknowledged),
  'Decoration saves and key-order changes do not expire hits',
);
assert.notEqual(
  annotationHitIdentity(visible),
  annotationHitIdentity(visible.slice(1)),
  'Removing or excluding a visible target expires hits',
);
assert.notEqual(
  annotationHitIdentity(visible),
  annotationHitIdentity([{ ...first, text: 'Changed excerpt' }, second, area]),
);

const require = createRequire(import.meta.url);
const { renderToStaticMarkup } = require('react-dom/server');
const code = ts.transpileModule(
  readFileSync(new URL('../src/reader/AnnotationHitPicker.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
function events() {
  const listeners = new Map();
  return {
    addEventListener: (name, fn) => {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
    },
    removeEventListener: (name, fn) => listeners.get(name)?.delete(fn),
    emit: (name, event) => listeners.get(name)?.forEach((fn) => fn(event)),
  };
}
class FakeNode {
  constructor(inside = false) {
    this.inside = inside;
  }
}
function harness() {
  const slots = [],
    pending = [],
    win = events(),
    doc = events(),
    scroll = events();
  let cursor = 0,
    selection = null,
    focused = 0;
  const pane = { current: { ...scroll, contains: (node) => node?.inside } };
  const root = {
    getBoundingClientRect: () => ({ width: 340, height: 230 }),
    querySelector: () => ({ focus: () => focused++ }),
    contains: (node) => node?.inside,
  };
  const exports = {};
  runInNewContext(code, {
    exports,
    Node: FakeNode,
    window: { ...win, innerWidth: 390, innerHeight: 844, getSelection: () => selection },
    document: doc,
    require: (name) =>
      name.endsWith('.css')
        ? {}
        : name.includes('pdf-positions')
          ? positions
          : name === './highlight-editor-state'
            ? { HIGHLIGHT_COLORS }
            : name === 'react'
              ? {
                  useState(initial) {
                    const index = cursor++;
                    if (!(index in slots)) slots[index] = initial;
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
                  useCallback(callback, dependencies) {
                    const index = cursor++,
                      old = slots[index];
                    if (old && dependencies.every((value, i) => value === old.dependencies[i]))
                      return old.callback;
                    slots[index] = { callback, dependencies };
                    return callback;
                  },
                  useEffect: effect,
                  useLayoutEffect: effect,
                }
              : require(name),
  });
  function effect(callback, dependencies) {
    const index = cursor++,
      previous = slots[index];
    if (previous && dependencies.every((value, i) => value === previous.dependencies[i])) return;
    pending.push(() => {
      previous?.cleanup?.();
      slots[index] = { dependencies, cleanup: callback() };
    });
  }
  return {
    pane,
    win,
    doc,
    scroll,
    select: (value) => {
      selection = value;
    },
    renderHook(key = 'page-one', active = true) {
      cursor = 0;
      return exports.useAnnotationHitPicker(key, active, pane);
    },
    renderPicker(props) {
      cursor = 0;
      const tree = exports.AnnotationHitPicker(props);
      tree.props.ref.current = root;
      return tree;
    },
    focused: () => focused,
    flush: () => pending.splice(0).forEach((run) => run()),
    unmount: () => slots.forEach((slot) => slot?.cleanup?.()),
  };
}
const menu = { annotations: visible, page: 2, point: { x: 382, y: 830 } };
let host = harness();
let picker = host.renderHook();
host.flush();
picker.show(menu);
picker = host.renderHook();
assert.equal(picker.menu.page, 2);
let selected = null;
const old = picker;
picker.dismiss();
old.choose('first', (id) => {
  selected = id;
});
assert.equal(selected, null, 'A retained callback cannot choose after dismissal');
picker = host.renderHook();
picker.show(menu);
picker = host.renderHook();
const oldContext = picker;
assert.equal(
  host.renderHook('page-two').menu,
  null,
  'Page changes hide stale content before effects',
);
oldContext.choose('first', (id) => {
  selected = id;
});
assert.equal(selected, null, 'An old page callback cannot select');
host.flush();
picker = host.renderHook('page-two');
picker.show(menu);
picker = host.renderHook('page-two');
assert.equal(host.renderHook('page-two', false).menu, null);
picker.choose('first', (id) => {
  selected = id;
});
assert.equal(selected, null, 'Hidden reader rejects a retained hit callback');
host.flush();

// The production hook remains open when a pending blur-save acknowledges unchanged
// excerpt geometry; a separate real PaperReader-handler test covers its shared PUT.
host = harness();
const key = annotationHitIdentity(visible);
picker = host.renderHook(key);
host.flush();
picker.show(menu);
host.renderHook(key);
picker = host.renderHook(annotationHitIdentity(acknowledged));
host.flush();
assert.ok(picker.menu, 'Successful ordinary save must not require a second original click');
picker.choose('first', (id) => {
  selected = id;
});
assert.equal(selected, 'first');
assert.equal(host.renderHook(key).menu, null);
for (const event of ['scroll', 'resize', 'selectionchange']) {
  picker = host.renderHook(key);
  picker.show(menu);
  host.renderHook(key);
  if (event === 'scroll') host.scroll.emit(event);
  if (event === 'resize') host.win.emit(event);
  if (event === 'selectionchange') {
    host.select({ isCollapsed: false, anchorNode: new FakeNode(true) });
    host.doc.emit(event);
  }
  assert.equal(host.renderHook(key).menu, null, `${event} closes transient hits`);
}
picker = host.renderHook(key);
picker.show(menu);
const firstMenu = host.renderHook(key);
firstMenu.show({ ...menu, annotations: [second, area] });
picker = host.renderHook(key);
selected = null;
firstMenu.choose('first', (id) => {
  selected = id;
});
assert.equal(selected, null, 'A new overlap click invalidates the earlier menu token');
picker.choose('not-listed', (id) => {
  selected = id;
});
assert.equal(selected, null);
host.unmount();
picker.choose('second', (id) => {
  selected = id;
});
assert.equal(selected, null, 'Unmounting a PDF invalidates retained picker callbacks');

function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
host = harness();
let dismissed = 0,
  clicks = [];
const props = {
  menu,
  selectedId: 'first',
  disabled: false,
  onDismiss: () => dismissed++,
  onSelect: (id) => clicks.push(id),
};
host.renderPicker(props);
host.flush();
let tree = host.renderPicker(props);
assert.deepEqual(
  { ...tree.props.style },
  { left: 42, top: 606 },
  'Measured narrow-window placement stays inside viewport',
);
assert.equal(host.focused(), 1);
const markup = renderToStaticMarkup(tree);
for (const value of [
  '此处有 3 条标注',
  '第 2 页',
  'Older &lt;excerpt&gt;',
  'First comment',
  'Other excerpt',
  'Second comment',
  '黄色',
  '蓝色',
  '自定义颜色',
  '原文区域 · 无文字摘录',
])
  assert.ok(markup.includes(value), value);
assert.ok(!markup.includes('Not an image quote'));
const choices = elements(tree).filter((node) => node.props?.['data-hit-choice']);
assert.equal(choices.length, 3);
let keptFocus = false;
choices[1].props.onPointerDown({
  button: 0,
  preventDefault: () => {
    keptFocus = true;
  },
});
assert.equal(keptFocus, true);
assert.deepEqual(clicks, []);
choices[1].props.onClick();
assert.deepEqual(clicks, ['second']);
tree.props.onKeyDown({ key: 'Escape', preventDefault() {}, stopPropagation() {} });
assert.equal(dismissed, 1);
host.doc.emit('pointerdown', { target: new FakeNode(true) });
assert.equal(dismissed, 1);
host.doc.emit('pointerdown', { target: new FakeNode() });
assert.equal(dismissed, 2);
tree = host.renderPicker({ ...props, disabled: true });
assert.ok(
  elements(tree)
    .filter((node) => node.props?.['data-hit-choice'])
    .every((node) => node.props.disabled),
);
host.unmount();
console.log(
  'Annotation overlap: all visible hits, immutable/multipage identity, current-menu tokens, save acknowledgements, dismissal and accessible narrow-window choices passed',
);
