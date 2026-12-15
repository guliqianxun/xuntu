import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pdfReaderSource } from './pdf-reader-source.mjs';
import { runInNewContext } from 'node:vm';
import { createRequire } from 'node:module';
import ts from 'typescript';
import { annotationListItems } from '../src/reader/annotation-list-state.ts';
import { annotationsAtPoint } from '../src/reader/annotation-hit-state.ts';
import * as positions from '../src/reader/pdf-positions.mjs';
import { sameDocument } from '../src/reader/paper-reader-state.ts';
const require = createRequire(import.meta.url);

const mark = (id, pageIndex, rects, changes = {}) => ({
  id,
  type: 'highlight',
  text: `Excerpt ${id}`,
  comment: '',
  color: '#ffd400',
  position: { pageIndex, rects },
  sortIndex: '00000|2026-10-01|created-first',
  ...changes,
});
const upper = mark('upper', 0, [[80, 600, 180, 620]], { comment: 'Check the CONTROL group 🔬' });
const lower = mark('lower', 0, [[20, 100, 200, 120]], {
  text: '低处的中文摘录',
  comment: '同页较低位置',
});
const later = mark('later', 3, [[10, 800, 100, 820]], {
  comment: '跨页批注',
  position: {
    pageIndex: 3,
    rects: [[10, 800, 100, 820]],
    additionalPages: [{ pageIndex: 4, rects: [[10, 800, 100, 820]] }],
  },
});
const visible = [later, lower, upper];
const original = JSON.stringify(visible);
function freeze(value) {
  if (value && typeof value === 'object') {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}
freeze(visible);
const ids = (items) => items.map((item) => item.id);
assert.deepEqual(ids(annotationListItems(visible)), ['upper', 'lower', 'later']);
assert.equal(
  annotationListItems(visible)[0],
  upper,
  'return original records so provenance and selection identity remain intact',
);
assert.equal(
  JSON.stringify(visible),
  original,
  'never sort or normalize persistent annotations in place',
);
assert.deepEqual(ids(annotationListItems(visible, '  cOnTrOl  ')), ['upper']);
assert.deepEqual(ids(annotationListItems(visible, '🔬')), ['upper']);
assert.deepEqual(ids(annotationListItems(visible, '中文')), ['lower']);
assert.deepEqual(ids(annotationListItems(visible, '跨页')), ['later']);
assert.deepEqual(ids(annotationListItems(visible, 'missing')), []);
assert.deepEqual(ids(annotationListItems(visible, ' ')), ['upper', 'lower', 'later']);
assert.deepEqual(
  annotationListItems(visible, 'excluded-secret'),
  [],
  'the supplied visible boundary cannot be expanded by search',
);
const area = mark('area', 1, [[1, 10, 20, 30]], {
  type: 'image',
  text: undefined,
  comment: 'diagram explanation',
});
const unsupported = mark('ink', 0, [[1, 1, 2, 2]], { type: 'ink', text: 'diagram' });
assert.deepEqual(ids(annotationListItems([unsupported, area], 'diagram')), ['area']);
assert.deepEqual(
  annotationListItems([{ ...area, text: 'not shown in image card' }], 'not shown'),
  [],
  'do not search image text that the card does not display',
);
const sameTopLeft = mark('left', 0, [[10, 600, 20, 620]]);
const multiline = mark('multi', 0, [
  [1, 100, 20, 120],
  [1, 700, 40, 720],
]);
assert.deepEqual(ids(annotationListItems([upper, sameTopLeft, multiline])), [
  'multi',
  'left',
  'upper',
]);
const tieA = mark('a', 0, [[1, 1, 2, 2]]),
  tieZ = mark('z', 0, [[1, 1, 2, 2]]);
assert.deepEqual(ids(annotationListItems([tieZ, tieA])), ['a', 'z']);
assert.deepEqual(ids(annotationListItems([tieA, tieZ])), ['a', 'z']);
const noGeometry = mark('unknown', 0, []);
assert.deepEqual(ids(annotationListItems([noGeometry, later, upper])), [
  'upper',
  'unknown',
  'later',
]);
const legacy = mark('legacy', 2, [[1, 2, 3, 4]], {
  position: { pageIndex: 2, rects: [[1, 2, 3, 4]], nextPageRects: [[1, 2, 3, 4]] },
});
assert.deepEqual(ids(annotationListItems([later, legacy])), ['legacy', 'later']);
assert.ok(
  Object.hasOwn(legacy.position, 'nextPageRects'),
  'legacy position is read without migration',
);

// Render the actual component using React elements and controlled hook slots. Searching
// may update local query state, but selection callbacks and the parent-owned editor stay separate.
const code = ts.transpileModule(
  readFileSync(new URL('../src/reader/AnnotationSidebarList.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
let query = '',
  scrollCount = 0;
const hooks = {
  useState: () => [
    query,
    (value) => {
      query = value;
    },
  ],
  useMemo: (fn) => fn(),
  useRef: () => ({
    current: {
      querySelectorAll: () => [
        { dataset: { highlightId: 'upper' }, scrollIntoView: () => scrollCount++ },
      ],
    },
  }),
  useLayoutEffect: (fn) => fn(),
};
const exports = {};
runInNewContext(code, {
  exports,
  require: (name) => {
    if (name === 'react') return hooks;
    if (name === './annotation-list-state') return { annotationListItems };
    if (name.includes('pdf-positions')) return positions;
    if (name.endsWith('.css')) return {};
    return require(name);
  },
});
let selections = 0,
  cleared = 0,
  picked = null;
const props = {
  annotations: visible,
  selectedId: 'upper',
  active: true,
  busy: false,
  onSelect: (item) => {
    selections++;
    picked = item;
  },
  onClearSelection: () => cleared++,
};
function elements(tree) {
  if (!tree || typeof tree !== 'object') return [];
  const children = Array.isArray(tree.props?.children)
    ? tree.props.children.flat(Infinity)
    : [tree.props?.children];
  return [tree, ...children.flatMap(elements)];
}
function text(tree) {
  if (tree == null || typeof tree === 'boolean') return '';
  if (typeof tree !== 'object') return String(tree);
  const children = Array.isArray(tree.props?.children)
    ? tree.props.children.flat(Infinity)
    : [tree.props?.children];
  return children.map(text).join('');
}
const render = (changes = {}) => exports.AnnotationSidebarList({ ...props, ...changes });
const button = (tree, label) =>
  elements(tree).find((item) => item.type === 'button' && text(item) === label);
let tree = render();
assert.deepEqual(
  elements(tree)
    .filter((item) => item.type === 'article')
    .map((item) => item.props['data-highlight-id']),
  ['upper', 'lower', 'later'],
);
assert.match(text(tree), /批注：Check the CONTROL group 🔬/);
assert.match(text(tree), /p\.4–5/);
assert.equal(scrollCount, 1);
elements(tree)
  .find((item) => item.type === 'input')
  .props.onChange({ target: { value: '中文' } });
tree = render();
assert.equal(selections, 0);
assert.equal(cleared, 0);
assert.match(text(tree), /当前关联的标注不在搜索结果中/);
assert.match(text(tree), /1 \/ 3 条标注/);
assert.equal(props.selectedId, 'upper', 'search does not change the note association');
button(tree, '显示选中标注').props.onClick();
tree = render();
assert.equal(query, '');
assert.equal(cleared, 0);
assert.equal(selections, 0);
const lowerCard = elements(tree).find(
  (item) => item.type === 'article' && item.props['data-highlight-id'] === 'lower',
);
const lowerButton = elements(lowerCard).find((item) => item.type === 'button');
let prevented = 0;
lowerButton.props.onPointerDown({ button: 0, preventDefault: () => prevented++ });
assert.equal(prevented, 1, 'do not blur/save before this click can be delivered');
assert.equal(selections, 0, 'pointer-down alone, including a cancelled drag, does not select');
lowerButton.props.onPointerDown({ button: 2, preventDefault: () => prevented++ });
assert.equal(prevented, 1);
// A keyboard-generated click has no pointer-down and must use the same selection path.
lowerButton.props.onClick();
assert.equal(picked, lower);
assert.equal(selections, 1);
query = 'no result';
tree = render();
assert.match(text(tree), /没有匹配的标注/);
assert.doesNotMatch(text(tree), /尚无标注/);
assert.equal(button(tree, '取消关联选中').props.disabled, false);
button(tree, '取消关联选中').props.onClick();
assert.equal(cleared, 1);
tree = render({ busy: true });
assert.equal(button(tree, '取消关联选中').props.disabled, true);
assert.equal(
  elements(tree).find((item) => item.type === 'input').props.disabled,
  undefined,
  'search is a read-only operation, including during saves',
);
button(tree, '清空搜索').props.onClick();
tree = render({ annotations: [] });
assert.match(text(tree), /尚无标注/);
assert.doesNotMatch(text(tree), /当前关联的标注/);
const scrollBeforeHidden = scrollCount;
render({ active: false });
assert.equal(scrollCount, scrollBeforeHidden);

// Execute the production save/selection functions with delayed API responses. No timer
// shortcut is used: the selection must await the very same pending CAS save promise.
const readerSource = ts.createSourceFile(
  'PaperReader.tsx',
  pdfReaderSource,
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
const functions = new Map();
let cleanupEffect;
let listBusyExpression;
let pickerSelection;
function findReader(node) {
  if (
    ts.isFunctionDeclaration(node) &&
    ['saveAnnotations', 'selectAnnotation', 'captureSelection', 'annotationRects'].includes(
      node.name?.text,
    )
  )
    functions.set(node.name.text, node);
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(readerSource) === 'useEffect' &&
    node.arguments[0]?.getText(readerSource).includes('selectionRequest.current++')
  )
    cleanupEffect = node.arguments[0];
  if (
    ts.isJsxSelfClosingElement(node) &&
    node.tagName.getText(readerSource) === 'AnnotationSidebarList'
  )
    listBusyExpression = node.attributes.properties.find(
      (attribute) => attribute.name?.getText(readerSource) === 'busy',
    ).initializer.expression;
  if (
    ts.isJsxSelfClosingElement(node) &&
    node.tagName.getText(readerSource) === 'AnnotationHitPicker'
  )
    pickerSelection = node.attributes.properties.find(
      (attribute) => attribute.name?.getText(readerSource) === 'onSelect',
    ).initializer.expression;
  ts.forEachChild(node, findReader);
}
findReader(readerSource);
assert.equal(functions.size, 4);
assert.ok(cleanupEffect);
assert.ok(listBusyExpression);
assert.ok(pickerSelection);
const listBlocked = (context) =>
  runInNewContext(
    ts.transpileModule('(' + listBusyExpression.getText(readerSource) + ')', {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    context,
  );
assert.equal(
  listBlocked({
    busy: true,
    pendingSave: { current: Promise.resolve() },
    noteStatus: { busy: false },
    conflict: false,
  }),
  false,
  'keyboard clicks remain available while an annotation save can be awaited',
);
assert.equal(
  listBlocked({
    busy: true,
    pendingSave: { current: null },
    noteStatus: { busy: false },
    conflict: false,
  }),
  true,
  'reading a remote revision is not a pending annotation save',
);
assert.equal(
  listBlocked({
    busy: false,
    pendingSave: { current: null },
    noteStatus: { busy: true },
    conflict: false,
  }),
  true,
);
assert.equal(
  listBlocked({
    busy: false,
    pendingSave: { current: null },
    noteStatus: { busy: false },
    conflict: true,
  }),
  true,
);
const sourceFunctions = ts.transpileModule(
  [...functions.values()].map((node) => node.getText(readerSource)).join('\n'),
  { compilerOptions: { target: ts.ScriptTarget.ES2022 } },
).outputText;
class ApiError extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}
function pendingSelection() {
  const base = { annotations: structuredClone(visible), entities: [] };
  const document = structuredClone(base);
  document.annotations.find((item) => item.id === 'upper').comment = 'New unsaved comment';
  const workspace = { base: { document: base, revision: 'r1' }, document };
  let resolve,
    reject,
    requests = 0,
    selected = 'upper';
  const response = new Promise((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  const pages = [],
    errors = [],
    messages = [],
    notes = [],
    excerpts = [];
  const context = {
    busy: false,
    conflict: false,
    noteStatus: { busy: false },
    pendingSave: { current: null },
    selectionRequest: { current: 0 },
    workspaceRef: { current: workspace },
    sameDocument,
    ApiError,
    positionPages: positions.positionPages,
    annotationsAtPoint,
    visible: document.annotations,
    selection: null,
    window: { getSelection: () => context.selection },
    capturedSelection: { current: null },
    setExcerpt: (value) => excerpts.push(value),
    setSelectionPlacement() {},
    readPdfSelectionParts: () => assert.fail('a new text range must not be read while saving'),
    machineLayout: null,
    pane: { current: null },
    setNotesOpen: (value) => notes.push(value),
    setReadingTab: () => {},
    endpoint: '/test/pdf-annotations',
    api: () => {
      requests++;
      return response;
    },
    setBusy: (value) => {
      context.busy = value;
    },
    setConflict: (value) => {
      context.conflict = value;
    },
    setAnnotationError: (value) => errors.push(value),
    setMessage: (value) => messages.push(value),
    replaceWorkspace: (value) => {
      context.workspaceRef.current = value;
    },
    setSelectedId: (id) => {
      selected = id;
    },
    setHistorical() {},
    changePage: (page) => pages.push(page),
    hitPicker: {
      menu: null,
      dismiss() {
        this.menu = null;
      },
      show(menu) {
        this.menu = menu;
      },
      choose(id, callback) {
        if (this.menu?.annotations.some((item) => item.id === id)) {
          this.menu = null;
          callback(id);
        }
      },
    },
  };
  const callbacks = runInNewContext(
    sourceFunctions + '\n({ saveAnnotations, selectAnnotation, captureSelection });',
    context,
  );
  context.selectAnnotation = callbacks.selectAnnotation;
  const chooseHit = runInNewContext(
    ts.transpileModule('(' + pickerSelection.getText(readerSource) + ')', {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    context,
  );
  const unmount = runInNewContext(
    ts.transpileModule('(' + cleanupEffect.getText(readerSource) + ')', {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    context,
  )();
  return {
    context,
    callbacks,
    chooseHit,
    unmount,
    workspace,
    pages,
    errors,
    messages,
    notes,
    excerpts,
    resolve: (doc = document) => resolve({ document: doc, revision: 'r2' }),
    reject,
    selected: () => selected,
    requests: () => requests,
  };
}
let flow = pendingSelection();
let action = flow.callbacks.selectAnnotation('lower');
assert.equal(flow.selected(), 'upper');
assert.equal(flow.context.busy, true);
assert.equal(flow.requests(), 1);
assert.equal(
  flow.workspace.document.annotations.find((item) => item.id === 'upper').comment,
  'New unsaved comment',
);
flow.resolve();
await action;
assert.equal(flow.selected(), 'lower');
assert.deepEqual(flow.pages, [1]);
assert.equal(flow.context.workspaceRef.current.base.revision, 'r2');
assert.equal(
  flow.context.workspaceRef.current.document.annotations.find((item) => item.id === 'upper')
    .comment,
  'New unsaved comment',
);
for (const status of [503, 409]) {
  flow = pendingSelection();
  action = flow.callbacks.selectAnnotation('lower');
  flow.reject(new ApiError(status));
  await action;
  assert.equal(flow.selected(), 'upper');
  assert.deepEqual(flow.pages, []);
  assert.equal(
    flow.context.workspaceRef.current,
    flow.workspace,
    'failed CAS keeps the full draft and its original base',
  );
  assert.equal(flow.errors.at(-1), `HTTP ${status}`);
  assert.equal(flow.context.conflict, status === 409);
}
flow = pendingSelection();
const existingSave = flow.callbacks.saveAnnotations();
const firstIntent = flow.callbacks.selectAnnotation('lower');
const latestIntent = flow.callbacks.selectAnnotation('later');
flow.resolve();
await Promise.all([existingSave, firstIntent, latestIntent]);
assert.equal(flow.requests(), 1);
assert.equal(flow.selected(), 'later');
assert.deepEqual(flow.pages, [4]);
for (const unavailable of ['deleted', 'excluded']) {
  flow = pendingSelection();
  action = flow.callbacks.selectAnnotation('lower');
  const current = structuredClone(flow.workspace.document);
  if (unavailable === 'deleted')
    current.annotations = current.annotations.filter((item) => item.id !== 'lower');
  else current.entities = [{ annotation_id: 'lower', decision: 'excluded' }];
  flow.resolve(current);
  await action;
  assert.equal(flow.selected(), 'upper');
  assert.deepEqual(flow.pages, []);
  assert.match(flow.errors.at(-1), /删除或排除/);
}

// Overlapping originals offer every visible target; confirming uses the same save/CAS
// path as a single hit, including a later page of a multipage annotation.
function addOverlap(flow) {
  const duplicate = structuredClone(
    flow.workspace.document.annotations.find((item) => item.id === 'later'),
  );
  duplicate.id = 'overlap';
  duplicate.comment = 'Other annotation, same original coordinates';
  flow.workspace.document.annotations.push(duplicate);
}
for (const status of [200, 409, 503]) {
  flow = pendingSelection();
  addOverlap(flow);
  const saving = flow.callbacks.saveAnnotations().catch(() => {});
  flow.callbacks.captureSelection(originalClick());
  assert.deepEqual(
    flow.context.hitPicker.menu.annotations.map((item) => item.id),
    ['overlap', 'later'],
  );
  assert.equal(flow.context.hitPicker.menu.page, 5);
  assert.equal(flow.selected(), 'upper', 'Opening the chooser never selects a default');
  flow.chooseHit('later');
  assert.equal(flow.context.hitPicker.menu, null);
  assert.equal(flow.requests(), 1, 'The picker reuses the in-flight blur save');
  if (status === 200) flow.resolve();
  else flow.reject(new ApiError(status));
  await saving;
  await Promise.resolve();
  assert.equal(flow.selected(), status === 200 ? 'later' : 'upper');
  assert.deepEqual(flow.pages, [], 'Selecting a later-page overlap never jumps to its first page');
  if (status !== 200) assert.equal(flow.context.workspaceRef.current, flow.workspace);
}
flow = pendingSelection();
addOverlap(flow);
const earlierSelection = flow.callbacks.selectAnnotation('lower');
flow.callbacks.captureSelection(originalClick());
flow.resolve();
await earlierSelection;
assert.equal(
  flow.selected(),
  'upper',
  'Opening a new chooser invalidates the earlier pending selection',
);
assert.deepEqual(flow.notes, []);
flow = pendingSelection();
addOverlap(flow);
flow.callbacks.captureSelection(originalClick());
flow.callbacks.captureSelection(originalClick(2));
assert.equal(flow.context.hitPicker.menu, null, 'A new original click clears the old hit set');
flow = pendingSelection();
action = flow.callbacks.selectAnnotation(null);
flow.resolve();
await action;
assert.equal(flow.selected(), null);
assert.deepEqual(flow.pages, []);
flow = pendingSelection();
action = flow.callbacks.selectAnnotation('later');
flow.unmount();
flow.resolve();
await action;
assert.equal(flow.selected(), 'upper');
assert.deepEqual(flow.pages, [], 'unmounted reader cannot apply a late selection');
flow = pendingSelection();
flow.context.noteStatus.busy = true;
await flow.callbacks.selectAnnotation('later');
assert.equal(flow.requests(), 0);
assert.equal(flow.selected(), 'upper');

// The real original-page handler shares the same save coordinator, but must not jump
// to the first page of a multipage annotation when its later page is clicked.
function originalClick(pageNumber = 5, point = { x: 120, y: 40 }) {
  return {
    pageNumber,
    point,
    pages: [],
    element: {
      querySelector: () => null,
      getBoundingClientRect: () => ({ left: 100, top: 20, width: 400, height: 840 }),
    },
    viewport: { width: 400, height: 840, convertToPdfPoint: (x, y) => [x, 840 - y] },
  };
}
flow = pendingSelection();
let blurSave = flow.callbacks.saveAnnotations();
action = flow.callbacks.captureSelection(originalClick());
assert.equal(flow.selected(), 'upper');
assert.equal(flow.requests(), 1);
assert.deepEqual(flow.notes, []);
flow.resolve();
await Promise.all([blurSave, action]);
assert.equal(flow.selected(), 'later');
assert.deepEqual(flow.pages, [], 'original click keeps the currently visible later page');
assert.deepEqual(flow.notes, [true]);
assert.match(flow.messages.at(-1), /已选中原文高亮/);
assert.equal(
  flow.context.workspaceRef.current.document.annotations.find((item) => item.id === 'upper')
    .comment,
  'New unsaved comment',
);

for (const status of [503, 409]) {
  flow = pendingSelection();
  blurSave = flow.callbacks.saveAnnotations().catch(() => {});
  action = flow.callbacks.captureSelection(originalClick());
  flow.reject(new ApiError(status));
  await Promise.all([blurSave, action]);
  assert.equal(flow.selected(), 'upper');
  assert.equal(flow.context.workspaceRef.current, flow.workspace);
  assert.deepEqual(flow.pages, []);
  assert.deepEqual(flow.notes, []);
  assert.equal(flow.errors.at(-1), `HTTP ${status}`);
  assert.equal(flow.context.conflict, status === 409);
  assert.ok(!flow.messages.some((message) => message.includes('已选中原文')));
}
// The latest intent controls selection and side effects across both entry points.
for (const pdfLast of [false, true]) {
  flow = pendingSelection();
  const first = pdfLast
    ? flow.callbacks.selectAnnotation('lower')
    : flow.callbacks.captureSelection(originalClick());
  const second = pdfLast
    ? flow.callbacks.captureSelection(originalClick())
    : flow.callbacks.selectAnnotation('lower');
  flow.resolve();
  await Promise.all([first, second]);
  assert.equal(flow.requests(), 1);
  assert.equal(flow.selected(), pdfLast ? 'later' : 'lower');
  assert.deepEqual(flow.pages, pdfLast ? [] : [1]);
  assert.deepEqual(flow.notes, pdfLast ? [true] : []);
  assert.equal(
    flow.messages.some((message) => message.includes('已选中原文')),
    pdfLast,
  );
}
flow = pendingSelection();
flow.callbacks.captureSelection(originalClick(2));
assert.equal(flow.requests(), 0);
assert.equal(flow.selected(), 'upper', 'no hit does not cancel the current selection');

for (const mutate of [
  (state) => {
    state.noteStatus.busy = true;
  },
  (state) => {
    state.conflict = true;
  },
  (state) => {
    state.busy = true;
  },
]) {
  flow = pendingSelection();
  mutate(flow.context);
  flow.callbacks.captureSelection(originalClick());
  assert.equal(flow.requests(), 0);
  assert.equal(flow.selected(), 'upper');
  assert.deepEqual(flow.excerpts, []);
}
// Guard actual pendingSave as well as busy: React may not have rerendered its flag yet.
for (const renderedBusy of [false, true]) {
  flow = pendingSelection();
  blurSave = flow.callbacks.saveAnnotations();
  flow.context.busy = renderedBusy;
  flow.context.selection = { rangeCount: 1, isCollapsed: false };
  flow.callbacks.captureSelection(originalClick());
  assert.deepEqual(flow.excerpts, []);
  assert.equal(flow.context.selectionRequest.current, 0);
  flow.resolve();
  await blurSave;
}
flow = pendingSelection();
flow.workspace.document.annotations.find((item) => item.id === 'later').type = 'image';
action = flow.callbacks.captureSelection(originalClick());
flow.resolve();
await action;
assert.equal(flow.selected(), 'later');
assert.deepEqual(flow.pages, []);
assert.match(flow.messages.at(-1), /未生成文字摘录/);
flow = pendingSelection();
action = flow.callbacks.captureSelection(originalClick());
flow.unmount();
flow.resolve();
await action;
assert.equal(flow.selected(), 'upper');
assert.deepEqual(flow.pages, []);
assert.deepEqual(flow.notes, []);
for (const unavailable of ['deleted', 'excluded']) {
  flow = pendingSelection();
  action = flow.callbacks.captureSelection(originalClick());
  const current = structuredClone(flow.workspace.document);
  if (unavailable === 'deleted')
    current.annotations = current.annotations.filter((item) => item.id !== 'later');
  else current.entities = [{ annotation_id: 'later', decision: 'excluded' }];
  flow.resolve(current);
  await action;
  assert.equal(flow.selected(), 'upper');
  assert.deepEqual(flow.notes, []);
  assert.match(flow.errors.at(-1), /删除或排除/);
}

console.log(
  'Annotation list: visible-only search, PDF coordinate sorting, immutable records, comment previews and retained selection passed',
);
