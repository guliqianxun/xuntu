// #83: a save must not cost the reader the caret, and a caret that did fall to the page must not
// turn Backspace into "delete the selected highlight".
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { HIGHLIGHT_COLORS } from '../src/reader/highlight-editor-state.ts';
import { positionPageLabel } from '../src/reader/pdf-positions.mjs';
import { readerShortcutAction } from '../src/reader/reader-shortcuts.ts';
import { drawn, elements, load, mount } from './react-stand-in.mjs';

const failures = [];
function criterion(name, check) {
  try {
    check();
    console.log(`${name}: passed`);
  } catch (error) {
    failures.push(`${name}: ${error.message.split('\n')[0]}`);
  }
}

/** The source text of what `pick` finds in a reader: its real wiring, not a copy of it. */
function sourceOf(name, pick) {
  const text = readFileSync(new URL(`../src/reader/${name}.tsx`, import.meta.url), 'utf8');
  const file = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let found;
  const visit = (node) => {
    found ??= pick(node, file)?.getText(file);
    ts.forEachChild(node, visit);
  };
  visit(file);
  assert.ok(found, `${name}: wiring not found`);
  return found;
}
const run = (code, context) =>
  runInNewContext(ts.transpile(`(${code})`, { target: ts.ScriptTarget.ES2022 }), context);

/** An element that answers `closest` for the places it sits in. */
class Spot {
  constructor(...within) {
    this.within = within;
  }
  closest(selector) {
    return selector.split(',').some((part) => this.within.includes(part.trim())) ? this : null;
  }
}
const documentOf = { PaperReader: '.paper-reader-canvas', WebArticleReader: '.web-reader-scroll' };
const noSelection = { isCollapsed: true, anchorNode: null, removeAllRanges() {} };
const page = { body: {}, documentElement: {}, querySelector: () => null };
const readers = {
  PaperReader: (calls) => ({
    window: { getSelection: () => noSelection },
    active: true,
    workspace: {},
    busy: false,
    pendingSave: { current: null },
    conflict: false,
    excerpt: null,
    areaMode: false,
    materialCapture: null,
    canKeepGloss: false,
    translateExcerpt() {},
    keepGloss() {},
    commentSelection() {},
    selected: { id: 'a' },
    selectedPolicy: { readOnlyReason: null, deleteDisabledReason: null },
    ink: { open: false },
    pane: { current: null },
    notesOpen: true,
    setNotesOpen: () => calls.push('notes'),
    deleteHighlight: (id) => calls.push(`delete:${id}`),
  }),
  WebArticleReader: (calls) => ({
    figureEditor: null,
    selection: null,
    codeLineAnchor: null,
    selectedHighlight: { id: 'a' },
    shortcutBlocked: false,
    canKeepGloss: false,
    translateWebSelection() {},
    keepGloss() {},
    contextMenu: null,
    ink: { open: false },
    inlineEditingHlId: null,
    notesOpen: true,
    setNotesOpen: () => calls.push('notes'),
    deleteHighlight: (id) => calls.push(`delete:${id}`),
  }),
};

for (const [name, context] of Object.entries(readers))
  criterion(`${name}: deleting needs the caret in the document`, () => {
    const calls = [];
    const wiring = sourceOf(name, (node, file) =>
      ts.isJsxAttribute(node) && node.name.getText(file) === 'shortcuts'
        ? node.initializer.expression
        : undefined,
    );
    const shortcuts = run(wiring, context(calls));
    const fakeWindow = Object.assign(new EventTarget(), { innerWidth: 1280 });
    const { ReaderShell } = load(
      '../src/reader/ReaderShell.tsx',
      {
        './ReaderSplitLayout': { ReaderSplitLayout: () => null },
        './reader-shortcuts': { readerShortcutAction },
        './highlight-editor-state': { HIGHLIGHT_COLORS },
      },
      { window: fakeWindow, document: page, HTMLElement: Spot },
    );
    const shell = mount(ReaderShell, {
      paperId: 'p',
      label: '',
      sidebarLabel: '',
      notesOpen: true,
      onCloseNotes: () => {},
      shortcuts,
      toolbar: null,
      sidebar: null,
      children: null,
    });
    const tree = shell.render();
    /** The key pressed with the caret on `target`; true when the reader took it as a shortcut. */
    const press = (key, target) => {
      const event = Object.assign(new Event('keydown', { cancelable: true }), { key });
      Object.defineProperty(event, 'target', { value: target });
      if (target instanceof Spot)
        tree.props.onKeyDown({
          key,
          target,
          currentTarget: { contains: () => true },
          nativeEvent: {},
          preventDefault: () => event.preventDefault(),
        });
      else fakeWindow.dispatchEvent(event);
      return event.defaultPrevented;
    };
    for (const key of ['Delete', 'Backspace']) {
      for (const target of [page.body, page.documentElement])
        assert.equal(press(key, target), false, `${name}: ${key} with the caret on the page`);
      // A board in the sidebar takes the caret too (no box, no button).
      assert.equal(press(key, new Spot('aside')), false, `${name}: ${key} on a sidebar board`);
      assert.deepEqual(calls, [], `${name}: ${key} outside the document deletes nothing`);
      assert.equal(press(key, new Spot(documentOf[name])), true);
      assert.deepEqual(calls.splice(0), ['delete:a'], `${name}: ${key} in the document deletes`);
    }
    assert.equal(press('[', page.body), true, `${name}: other shortcuts still work from the page`);
    assert.deepEqual(calls, ['notes']);
    shell.unmount();
  });

// #86: the page takes the caret back when the note box closes, so a highlight still selected then
// would go with the next Backspace, and the note just written on it.
criterion('PaperReader: a closed note box leaves no highlight selected', () => {
  const closeNote = sourceOf('PaperReader', (node, file) =>
    ts.isFunctionDeclaration(node) && node.name?.getText(file) === 'closeNote' ? node : undefined,
  );
  /** What is left after the box of highlight `a` closes with `selected` selected. */
  const left = (selected, byKey) => {
    const now = { note: 'a', selected };
    void run(closeNote, {
      setNote: (value) => (now.note = value),
      setSelectedId: (value) =>
        (now.selected = typeof value === 'function' ? value(now.selected) : value),
      pane: { current: null },
      // A save that never answers: the next key may come before it does.
      pendingSave: { current: new Promise(() => {}) },
    })('a', 'mine', byKey);
    return now;
  };
  assert.deepEqual(left('a', true), { note: null, selected: null }, 'closed by key');
  assert.deepEqual(left('a', false), { note: null, selected: null }, 'closed by blur');
  // Another highlight picked meanwhile (a long press opens its menu first) stays picked.
  assert.deepEqual(left('b', false), { note: null, selected: 'b' }, 'another one picked');
});

criterion(
  'PDF area: its buttons take the caret from an open note box after the click, not before',
  () => {
    const { PdfAreaHandles } = load('../src/reader/PdfAreaHandles.tsx', {
      './paper-reader-state': { viewportRect: () => ({ left: 0, top: 0, width: 9, height: 9 }) },
      './pdf-area-state': {},
    });
    const bar = elements(
      mount(PdfAreaHandles, { annotation: { color: '#ffd400' }, onEditImage() {} }).render(),
    ).find((node) => node.props?.role === 'toolbar');
    const asked = [];
    bar.props.onPointerDown({
      stopPropagation: () => asked.push('stop'),
      preventDefault: () => asked.push('prevent'),
    });
    assert.deepEqual(asked.sort(), ['prevent', 'stop']);
    // Left in the box, the caret would be behind the editor this opens, where Escape drops the note.
    const button = { focus: () => asked.push('focus') };
    bar.props.onClick({
      target: { closest: (selector) => (selector === 'button' ? button : null) },
    });
    assert.equal(asked.at(-1), 'focus');
  },
);

/** Can take the caret, cannot be written in, and says so to a screen reader while it saves. */
function assertHeld(box, what, saving = true) {
  assert.ok(!box.props.disabled, `${what}: a disabled box drops the caret on the page`);
  assert.equal(box.props.readOnly, true, `${what}: nothing can be typed`);
  assert.equal(Boolean(box.props['aria-busy']), saving, `${what}: aria-busy`);
}
function assertWritable(box, what) {
  assert.ok(!box.props.disabled && !box.props.readOnly && !box.props['aria-busy'], what);
}
const mathView = { hasInlineMath: () => false, InlineMathText: () => null, MathView: () => null };
const colors = { './highlight-editor-state': { HIGHLIGHT_COLORS } };
const highlight = {
  id: 'h',
  blockId: 'b',
  start: 0,
  end: 4,
  quote: 'text',
  color: HIGHLIGHT_COLORS[0].color,
  comment: 'mine',
};
const boxOf = (nodes) => nodes.find((node) => node.type === 'textarea');

criterion('PDF comment keeps the caret during a save', () => {
  const { HighlightEditor } = load('../src/reader/HighlightEditor.tsx', {
    './pdf-positions.mjs': { positionPageLabel },
    ...colors,
  });
  const editor = (extra) =>
    HighlightEditor({
      annotation: {
        id: 'a',
        type: 'highlight',
        text: 't',
        color: '#ffd400',
        position: { pageIndex: 0, rects: [] },
      },
      busy: false,
      conflict: false,
      onChange() {},
      onDelete() {},
      ...extra,
    });
  const draw = (extra) => boxOf(elements(editor(extra)));
  assertWritable(draw({}), 'PDF comment');
  assertHeld(draw({ busy: true }), 'PDF comment, saving');
  assertHeld(draw({ conflict: true }), 'PDF comment, in conflict', false);
  assert.equal(draw({ readOnlyReason: 'Another annotator' }).props.disabled, true);
  // Leaving a locked box asks for no save: a second request would cross the one running.
  let left = 0;
  const leave = (extra) =>
    editor({ ...extra, onBlur: () => left++ }).props.onBlur({
      currentTarget: { contains: () => false },
      relatedTarget: null,
    });
  leave({ busy: true });
  leave({ conflict: true });
  assert.equal(left, 0);
  leave({});
  assert.equal(left, 1);
});
criterion('Sidebar comment keeps the caret during a save', () => {
  const { WebHighlightsPanel } = load('../src/reader/WebArticlePanels.tsx', {
    '../ui/MathView': mathView,
    './PdfOutlinePanel': {},
    ...colors,
  });
  const draw = (busy) =>
    boxOf(
      drawn(
        mount(WebHighlightsPanel, {
          highlights: [highlight],
          selectedHlId: null,
          busy,
          renderMath: false,
          commentRefs: { current: new Map() },
        }).render(),
      ),
    );
  assertWritable(draw(false), 'Sidebar comment');
  assertHeld(draw(true), 'Sidebar comment, saving');
});
criterion('Inline comment keeps the caret and its draft during a save', () => {
  const { WebInlineNotes } = load('../src/reader/WebArticleBlocks.tsx', {
    '../ui/MathView': mathView,
    './WebInlineFigure': {},
    './web-article-state': {},
    ...colors,
  });
  const committed = [];
  const draw = (busy) =>
    boxOf(
      elements(
        WebInlineNotes({
          block: { block_id: 'b', kind: 'paragraph' },
          blockHighlights: [highlight],
          showInlineNotes: true,
          selectedHlId: 'h',
          inlineEditingHlId: 'h',
          inlineDraftComment: 'half written',
          busy,
          skipInlineBlurSaveRef: { current: false },
          onCommit: async (...args) => void committed.push(args),
        }),
      ),
    );
  const submit = { key: 'Enter', ctrlKey: true, preventDefault() {} };
  assertWritable(draw(false), 'Inline comment');
  assertHeld(draw(true), 'Inline comment, saving');
  // A commit during a save closes the box and is then refused: what was typed would be gone.
  draw(true).props.onBlur();
  draw(true).props.onKeyDown(submit);
  assert.deepEqual(committed, [], 'a draft is not handed over while another save is running');
  draw(false).props.onBlur();
  draw(false).props.onKeyDown(submit);
  assert.deepEqual(committed, [
    ['h', 'half written'],
    ['h', 'half written'],
  ]);
});
criterion('An inline box takes the caret when it opens, not from another box after a save', () => {
  const effect = sourceOf('WebArticleReader', (node, file) =>
    ts.isCallExpression(node) &&
    node.expression.getText(file) === 'useEffect' &&
    node.arguments[0].getText(file).includes('inlineTextareaRef.current')
      ? node.arguments[0]
      : undefined,
  );
  /** What the box is told, with the caret on `caret`, when it opens or when a save has ended. */
  const told = (caret, alreadyOpen) => {
    const seen = [];
    run(effect, {
      inlineEditingHlId: 'h',
      busy: false,
      inlineOpenedRef: { current: alreadyOpen ? 'h' : null },
      document: { activeElement: caret },
      inlineTextareaRef: {
        current: {
          value: 'half',
          focus: () => seen.push('focus'),
          setSelectionRange: (...at) => seen.push(at),
        },
      },
    })();
    return seen;
  };
  const intoBox = ['focus', [4, 4]];
  for (const caret of [new Spot(), new Spot('textarea'), new Spot('input')])
    assert.deepEqual(told(caret, false), intoBox, 'a box that just opened takes the caret');
  assert.deepEqual(told(new Spot(), true), intoBox, 'a caret left on the page comes back');
  for (const box of ['textarea', 'input'])
    assert.deepEqual(told(new Spot(box), true), [], `the caret stays in the ${box} in use`);
});

assert.deepEqual(failures, [], `failed:\n${failures.join('\n')}`);
