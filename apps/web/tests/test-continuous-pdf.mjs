import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import {
  layoutPdfPages,
  pageAtOffset,
  pdfAnchorOffset,
  pdfScrollAnchor,
  retainPagesForSelection,
  visiblePdfPages,
} from '../src/reader/continuous-pdf-state.ts';

// Selecting words on a mounted page must not update virtualization state and
// replace the DOM nodes the browser is selecting.
assert.equal(retainPagesForSelection(null, [1, 1], [0, 2]), null);
assert.deepEqual(retainPagesForSelection(null, [1, 3], [0, 2]), [1, 3]);
const held = [0, 3];
assert.equal(retainPagesForSelection(held, [1, 2], [1, 3]), held);
assert.deepEqual(retainPagesForSelection(held, [0, 4], [1, 3]), [0, 4]);

// Mixed portrait, rotated landscape and short pages retain their own dimensions.
const ratios = Array.from({ length: 61 }, (_, index) => [1.5, 0.75, 1.25][index % 3]);
const pages = layoutPdfPages(ratios, 800);
assert.equal(pages[0].height, 1200);
assert.equal(pages[1].height, 600);
assert.equal(pages[2].top, 1840);
assert.equal(pageAtOffset(pages, -50), 0);
assert.equal(pageAtOffset(pages, pages[30].top), 30);
assert.equal(pageAtOffset(pages, pages[60].bottom + 1000), 60);
for (const target of [0, 1, 30, 59, 60]) {
  const [first, last] = visiblePdfPages(pages, pages[target].top, 720);
  assert.ok(first <= target && last >= target);
  assert.ok(last - first < 7, 'a 61-page paper must not mount every canvas');
}
const twoPages = layoutPdfPages([0.5, 0.5], 800);
assert.deepEqual(visiblePdfPages(twoPages, 0, 900), [0, 1]);
// Sidebar width and zoom changes preserve the same page and relative reading position,
// including the last page where the browser may clamp its old scrollTop.
for (const index of [0, 1, 30, 60]) {
  const anchor = pdfScrollAnchor(pages, pages[index].top + pages[index].height * 0.6);
  for (const width of [420, 1000, 1200]) {
    const resized = layoutPdfPages(ratios, width);
    const offset = pdfAnchorOffset(resized, anchor);
    assert.equal(pageAtOffset(resized, offset), index);
    assert.ok(Math.abs((offset - resized[index].top) / resized[index].height - 0.6) < 1e-10);
  }
}

// Test callback orchestration only: forward the actual registry and preserve the selection
// module result. Real DOM geometry/Unicode cases run in test-multipage-selection/test-machine-text.
const source = ts.createSourceFile(
  'PaperReader.tsx',
  readFileSync(new URL('../src/reader/PaperReader.tsx', import.meta.url), 'utf8'),
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let callback;
function find(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'captureSelection') callback = node;
  ts.forEachChild(node, find);
}
find(source);
assert.ok(callback);
const code = ts.transpileModule(callback.getText(source), {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText;
const rect = { left: 120, top: 60, right: 140, bottom: 80, width: 20, height: 20 };
const viewport = { width: 800, height: 600 };
const domRange = {
  startContainer: {},
  startOffset: 0,
  endContainer: {},
  endOffset: 8,
  getBoundingClientRect: () => rect,
};
let selection = { rangeCount: 1, isCollapsed: false, getRangeAt: () => domRange };
const registeredPages = [{ pageNumber: 2, element: {}, viewport, kind: 'native', ready: true }];
const selectedExcerpt = {
  text: 'Exact second-page words',
  position: { pageIndex: 1, rects: [[20, 40, 40, 60]] },
};
let selectionResult = [selectedExcerpt];
const excerpts = [],
  messages = [],
  calls = [];
const capture = runInNewContext(code + '\ncaptureSelection;', {
  busy: false,
  conflict: false,
  pendingSave: { current: null },
  capturedSelection: { current: null },
  noteStatus: { busy: false },
  machineLayout: null,
  page: 1,
  window: { getSelection: () => selection },
  setExcerpt: (value) => excerpts.push(value),
  setMessage: (value) => messages.push(value),
  readPdfSelectionParts: (received, pages, layout) => {
    calls.push({ selection: received, pages, layout });
    if (selectionResult instanceof Error) throw selectionResult;
    return selectionResult;
  },
  pane: { current: null },
  setSelectionPlacement() {},
  hitPicker: { dismiss() {} },
});
const interaction = { pageNumber: 2, viewport, element: {}, pages: registeredPages };
capture(interaction);
assert.equal(calls[0].selection, selection);
assert.equal(
  calls[0].pages,
  registeredPages,
  'The callback must use the registry, not invent a ready page',
);
assert.equal(calls[0].layout, null);
assert.equal(
  excerpts.at(-1),
  selectionResult,
  'Preserve all selection fields without recomputing text or geometry',
);
assert.equal(
  excerpts.at(-1)[0].position.pageIndex,
  1,
  'Scroll-derived toolbar page does not rewrite selection position',
);
for (const reason of ['mixed layers', 'empty text', 'too long', 'geometry unavailable']) {
  selectionResult = new Error(reason);
  capture(interaction);
  assert.equal(excerpts.at(-1), null);
  assert.equal(messages.at(-1), reason);
}
selectionResult = new Error('registry not ready');
const emptyRegistry = [];
capture({ ...interaction, pages: emptyRegistry });
assert.equal(
  calls.at(-1).pages,
  emptyRegistry,
  'An empty registry must not trigger a single-page fallback',
);
assert.equal(excerpts.at(-1), null);
const count = calls.length;
selection = { ...selection, rangeCount: 0, isCollapsed: true };
capture(interaction);
assert.equal(calls.length, count, 'Collapsed selections have nothing to parse');
assert.equal(excerpts.at(-1), null);
console.log(
  'Continuous PDF checks passed: mixed page layouts, bounded rendering, resize anchors and strict selection-registry orchestration.',
);
