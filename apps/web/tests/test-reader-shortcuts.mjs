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

// Execute the real shared ReaderShell binding + PaperReader wiring (#73 Phase 2), so guard wiring
// and dispatch are verified across both readers.
const ts = await import('typescript');
const { runInNewContext } = await import('node:vm');
const { load, mount } = await import('./react-stand-in.mjs');
const { HIGHLIGHT_COLORS } = await import('../src/reader/highlight-editor-state.ts');

const source = readFileSync(new URL('../src/reader/PaperReader.tsx', import.meta.url), 'utf8');
const file = ts.createSourceFile(
  'PaperReader.tsx',
  source,
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);
let focusEffect;
let shortcutsProp;
function visit(node) {
  if (ts.isJsxAttribute(node) && node.name.getText(file) === 'shortcuts') {
    shortcutsProp = node.initializer.expression.getText(file);
  }
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(file) === 'useLayoutEffect' &&
    node.arguments[0]?.getText(file).includes('commentInput.current.focus')
  )
    focusEffect = node.arguments[0].getText(file);
  ts.forEachChild(node, visit);
}
visit(file);
assert.ok(shortcutsProp, 'PaperReader must pass unified shortcuts wiring to ReaderShell');
assert.ok(focusEffect);

class Element {
  constructor(editing = false, interactive = false) {
    this.editing = editing;
    this.interactive = interactive;
  }
  closest(selector) {
    if (selector.includes('input') && this.editing) return this;
    if (selector.includes('button') && this.interactive) return this;
    if (selector.includes('.paper-reader-canvas')) return this;
    return null;
  }
}

const { ReaderShell, focusReaderPane } = load(
  '../src/reader/ReaderShell.tsx',
  {
    './ReaderSplitLayout': {
      ReaderSplitLayout: function ReaderSplitLayout(props) {
        return { type: 'div', props };
      },
    },
    './reader-shortcuts': { readerShortcutAction },
    './highlight-editor-state': { HIGHLIGHT_COLORS },
  },
  {
    HTMLElement: Element,
    window: Object.assign(new EventTarget(), { innerWidth: 1280 }),
    document: { body: {}, documentElement: {}, querySelector: () => null },
  },
);

function runBinding(key, overrides = {}, eventOverrides = {}) {
  const calls = [];
  const selection = {
    isCollapsed: overrides.selectionCollapsed ?? true,
    anchorNode: {},
    removeAllRanges: () => calls.push('clear'),
  };
  const context = {
    HTMLElement: Element,
    window: { getSelection: () => selection },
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
    ink: { open: false, close: () => calls.push('ink:close') },
    pane: { current: { contains: () => true, querySelector: () => null } },
    HIGHLIGHT_COLORS,
    saveAnnotations: () => {
      calls.push('save');
      return Promise.resolve();
    },
    createHighlight: (color) =>
      calls.push(color === HIGHLIGHT_COLORS[0].color ? 'highlight' : `highlight:${color}`),
    deleteHighlight: (id) => calls.push(`delete:${id}`),
    setNotesOpen: (v) => calls.push(`notes:${v}`),
    commentSelection: () => calls.push('comment'),
    openNote: (id) => calls.push(`note:${id}`),
    setAreaMode: () => {},
    materialCapture: null,
    cancelMaterialCapture: () => calls.push('materialCapture:null'),
    setExcerpt: () => {},
    setSelectionPlacement: () => {},
    setMessage: () => {},
    canKeepGloss: false,
    translateExcerpt: () => calls.push('translate'),
    lookupExcerpt: () => calls.push('lookup'),
    keepGloss: () => calls.push('keep-gloss'),
    ...overrides,
  };
  const shortcuts = runInNewContext(
    ts.transpile(`(${shortcutsProp})`, { target: ts.ScriptTarget.ES2022 }),
    context,
  );
  const shell = mount(ReaderShell, {
    paperId: 'p1',
    label: '原文阅读',
    sidebarLabel: '文档研读与笔记侧栏',
    notesOpen: context.notesOpen,
    onCloseNotes: () => {},
    shortcuts,
    toolbar: null,
    sidebar: null,
    children: null,
  });
  const tree = shell.render();
  tree.props.onKeyDown({
    key,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    repeat: false,
    defaultPrevented: false,
    target: new Element(Boolean(overrides.editing), Boolean(overrides.interactive)),
    currentTarget: { contains: () => true },
    nativeEvent: {},
    preventDefault: () => calls.push('prevent'),
    ...eventOverrides,
  });
  shell.unmount();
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
assert.deepEqual(runBinding('2', { selectionCollapsed: false }), [
  'prevent',
  `highlight:${HIGHLIGHT_COLORS[1].color}`,
]);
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

let pointerFocused = 0;
for (const interactive of [false, true])
  focusReaderPane({
    button: 0,
    target: new Element(false, interactive),
    currentTarget: {
      focus: (options) => {
        assert.equal(options.preventScroll, true);
        pointerFocused++;
      },
    },
  });
assert.equal(pointerFocused, 1);
console.log(
  'Reader pointer scope: reader pane focuses before drag selection; interactive controls retain focus',
);
