import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { readerShortcutAction } from '../src/reader/reader-shortcuts.ts';

const ready = {
  key: 'h',
  ctrl: false,
  meta: false,
  alt: false,
  shift: false,
  repeat: false,
  composing: false,
  prevented: false,
  active: true,
  inReader: true,
  editing: false,
  interactive: false,
  canSave: true,
  canHighlight: true,
  canEdit: true,
  canDelete: true,
  hasTextSelection: false,
  canCancel: true,
};
const action = (patch) => readerShortcutAction({ ...ready, ...patch });
assert.equal(action({ key: 'h', hasTextSelection: true }), 'highlight');
// Enter writes a note: on the selection if there is one, else on the highlight that is selected.
assert.equal(action({ key: 'Enter', hasTextSelection: true }), 'comment');
assert.equal(action({ key: 'Enter', canHighlight: false }), 'edit');
// 译 / 留: T needs a selection to translate, L needs a result to keep; typing is never taken over.
assert.equal(action({ key: 't', canTranslate: true }), 'translate');
assert.equal(action({ key: 'T', canTranslate: true }), 'translate');
assert.equal(action({ key: 't' }), null);
assert.equal(action({ key: 'f', canTranslate: true }), 'lookup');
assert.equal(action({ key: 'f' }), null);
assert.equal(action({ key: 'l', canKeepGloss: true }), 'keep-gloss');
assert.equal(action({ key: 'l' }), null);
assert.equal(action({ key: 't', canTranslate: true, editing: true }), null);
assert.equal(action({ key: 't', canTranslate: true, ctrl: true }), null);
for (const key of ['Delete', 'Backspace']) {
  assert.equal(action({ key }), 'delete');
  assert.equal(action({ key, hasTextSelection: true }), null);
  assert.equal(action({ key, canDelete: false }), null);
  assert.equal(action({ key, editing: true }), null);
}
for (const modifier of ['ctrl', 'meta']) {
  assert.equal(action({ key: 's', [modifier]: true, editing: true }), 'save');
  assert.equal(action({ key: 's', [modifier]: true, canSave: false }), null);
}
for (const key of [
  'h',
  '1',
  '2',
  '3',
  '4',
  '5',
  '[',
  ']',
  'Enter',
  'Delete',
  'Backspace',
  'Escape',
]) {
  assert.equal(action({ key, editing: true }), null);
  for (const guard of ['repeat', 'composing', 'prevented', 'alt', 'shift'])
    assert.equal(action({ key, [guard]: true }), null);
  assert.equal(action({ key, active: false }), null);
  assert.equal(action({ key, inReader: false }), null);
}
for (const key of ['h', '1', '2', '3', '4', '5', '[', ']', 'Enter', 'Delete', 'Backspace'])
  assert.equal(action({ key, interactive: true }), null);
assert.equal(action({ key: 'Enter', canHighlight: false, hasTextSelection: true }), null);
assert.equal(action({ key: 'h', canHighlight: false }), null);
for (const [index, key] of ['1', '2', '3', '4', '5'].entries()) {
  assert.equal(action({ key, hasTextSelection: true }), `highlight-${index + 1}`);
  assert.equal(action({ key, canHighlight: false }), null);
}
assert.equal(action({ key: '[' }), 'toggle-notes');
assert.equal(action({ key: ']' }), 'toggle-notes');
assert.equal(action({ key: 'Enter', canHighlight: false, canEdit: false }), null);
assert.equal(action({ key: 'Escape' }), 'cancel');
assert.equal(action({ key: 'Escape', canCancel: false }), null);
assert.equal(action({ key: 's', ctrl: true, meta: true }), null);
assert.equal(action({ key: 's' }), null);
console.log(
  'Reader shortcuts: selection, save, edit, deletion, color 1-5 and notes toggle guards passed',
);

// Execute the real reader binding, so guard wiring and dispatch are verified too.
const ts = await import('typescript');
const { runInNewContext } = await import('node:vm');
const source = readFileSync(new URL('../src/reader/PaperReader.tsx', import.meta.url), 'utf8');
const file = ts.createSourceFile(
  'PaperReader.tsx',
  source,
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);
let handler;
let focusEffect;
let pointerHandler;
function visit(node) {
  if (
    ts.isJsxAttribute(node) &&
    node.name.getText(file) === 'onPointerDown' &&
    node.getText(file).includes('preventScroll')
  )
    pointerHandler = node.initializer.expression.getText(file);

  if (
    ts.isJsxAttribute(node) &&
    node.name.getText(file) === 'onKeyDown' &&
    node.getText(file).includes('readerShortcutAction')
  )
    handler = node.initializer.expression.getText(file);
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(file) === 'useLayoutEffect' &&
    node.arguments[0]?.getText(file).includes('commentInput.current.focus')
  )
    focusEffect = node.arguments[0].getText(file);
  ts.forEachChild(node, visit);
}
visit(file);
assert.ok(handler);
assert.ok(focusEffect);
function runBinding(key, overrides = {}, eventOverrides = {}) {
  const calls = [];
  class Element {
    closest(selector) {
      return selector.startsWith('input') && overrides.editing ? this : null;
    }
  }
  const selection = {
    isCollapsed: overrides.selectionCollapsed ?? true,
    anchorNode: {},
    removeAllRanges: () => calls.push('clear'),
  };
  const context = {
    HTMLElement: Element,
    window: { getSelection: () => selection },
    readerShortcutAction,
    active: true,
    workspace: {},
    dirty: true,
    busy: false,
    pendingSave: { current: null },
    conflict: false,
    excerpt: {},
    selected: { id: 'a' },
    selectedPolicy: { readOnlyReason: null, deleteDisabledReason: null },
    areaMode: true,
    notesOpen: true,
    pane: { current: { contains: () => true, querySelector: () => null } },
    HIGHLIGHT_COLORS: [
      { color: '#ffd400' },
      { color: '#ff6666' },
      { color: '#5fb236' },
      { color: '#2ea8e5' },
      { color: '#a28ae5' },
    ],
    saveAnnotations: () => {
      calls.push('save');
      return Promise.resolve();
    },
    createHighlight: (color) =>
      calls.push(color === '#ffd400' ? 'highlight' : `highlight:${color}`),
    deleteHighlight: (id) => calls.push(`delete:${id}`),
    setNotesOpen: (v) => calls.push(`notes:${v}`),
    commentSelection: () => calls.push('comment'),
    openNote: (id) => calls.push(`note:${id}`),
    setAreaMode: () => {},
    materialCapture: null,
    cancelMaterialCapture: () => calls.push(`materialCapture:null`),
    setExcerpt: () => {},
    setSelectionPlacement: () => {},
    setMessage: () => {},
    gloss: null,
    translateExcerpt: () => calls.push('translate'),
    lookupExcerpt: () => calls.push('lookup'),
    keepGloss: () => calls.push('keep-gloss'),
    ...overrides,
  };
  const fn = runInNewContext(
    ts.transpile(`(${handler})`, { target: ts.ScriptTarget.ES2022 }),
    context,
  );
  fn({
    key,
    target: new Element(),
    currentTarget: { contains: () => true },
    nativeEvent: {},
    preventDefault: () => calls.push('prevent'),
    ...eventOverrides,
  });
  return calls;
}
// Neither way of writing a note opens the sidebar or switches its tab.
assert.deepEqual(runBinding('Enter'), ['prevent', 'note:a']);
assert.deepEqual(runBinding('Enter', { selectionCollapsed: false }), ['prevent', 'comment']);
assert.deepEqual(runBinding('Escape', { areaMode: false, materialCapture: { mode: 'rebox' } }), [
  'prevent',
  'materialCapture:null',
  'clear',
]);
assert.deepEqual(runBinding('['), ['prevent', 'notes:false']);
assert.deepEqual(runBinding(']', { notesOpen: false }), ['prevent', 'notes:true']);
assert.deepEqual(runBinding('2', { selectionCollapsed: false }), ['prevent', 'highlight:#ff6666']);
assert.deepEqual(runBinding('Delete'), ['prevent', 'delete:a']);
assert.deepEqual(runBinding('s', { editing: true }, { ctrlKey: true }), ['prevent', 'save']);
for (const blocked of [
  { busy: true },
  { pendingSave: { current: Promise.resolve() } },
  { conflict: true },
  { selectedPolicy: { readOnlyReason: 'other owner' } },
  { selectedPolicy: { deleteDisabledReason: 'derived version' } },
])
  assert.deepEqual(runBinding('Delete', blocked), []);
assert.deepEqual(runBinding('Delete', {}, { nativeEvent: { keyCode: 229 } }), []);
assert.deepEqual(runBinding('Delete', {}, { currentTarget: { contains: () => false } }), []);
let focused = 0;
runInNewContext(ts.transpile(`(${focusEffect})()`, { target: ts.ScriptTarget.ES2022 }), {
  focusComment: true,
  notesOpen: true,
  commentInput: { current: { focus: () => focused++ } },
  setFocusComment: (v) => assert.equal(v, false),
});
assert.equal(focused, 1);
assert.match(source, /commentRef=\{commentInput\}/);
console.log('Reader binding: real handler guards, dispatch and comment focus passed');

assert.ok(pointerHandler);
let pointerFocused = 0;
class PointerTarget {
  constructor(interactive) {
    this.interactive = interactive;
  }
  closest() {
    return this.interactive ? this : null;
  }
}
const pointer = runInNewContext(
  ts.transpile(`(${pointerHandler})`, { target: ts.ScriptTarget.ES2022 }),
  { HTMLElement: PointerTarget },
);
for (const interactive of [false, true])
  pointer({
    target: new PointerTarget(interactive),
    currentTarget: {
      focus: (options) => {
        assert.equal(options.preventScroll, true);
        pointerFocused++;
      },
    },
  });
assert.equal(pointerFocused, 1);
console.log(
  'Reader pointer scope: PDF focuses before drag selection; interactive controls retain focus',
);
