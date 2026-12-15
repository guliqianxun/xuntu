import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pdfReaderSource } from './pdf-reader-source.mjs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { machineTextExcerpt } from '../src/reader/machine-text-selection.ts';
import { readPdfSelection, readPdfSelectionParts } from '../src/reader/pdf-selection.ts';
import {
  addHighlight,
  addHighlights,
  mergeAnnotationDraft,
} from '../src/reader/paper-reader-state.ts';
import { positionPages, positionPageLabel } from '../src/reader/pdf-positions.mjs';

const identity = {
  source_sha256: 'a'.repeat(64),
  archive_sha256: 'b'.repeat(64),
  layout_sha256: 'c'.repeat(64),
  layout_member: 'layout.json',
};
const span = (page, n, text) => ({
  id: `span-${page}-${n}`,
  text,
  pdf_rect: [10, 10 + n * 20, 50, 20 + n * 20],
  provenance: { json_pointer: `/pdf_info/${page}/para_blocks/0/lines/${n}/spans/0` },
});
const layout = {
  ...identity,
  pages: Array.from({ length: 5 }, (_, page) => ({
    page_index: page,
    status: 'supported',
    spans: [span(page, 0, `First😀${page}`), span(page, 1, `Last${page}`)],
  })),
};
const original = structuredClone(layout);
const result = machineTextExcerpt(
  layout,
  0,
  { spanId: 'span-0-0', offset: 5 },
  { spanId: 'span-4-1', offset: 2 },
  4,
);
assert.equal(
  result.text,
  '😀0\nLast0\nFirst😀1\nLast1\nFirst😀2\nLast2\nFirst😀3\nLast3\nFirst😀4\nLa',
);
assert.deepEqual(
  result.position.additionalPages.map((p) => p.pageIndex),
  [1, 2, 3, 4],
);
assert.deepEqual(
  result.xuntu_text_source.segments.map((s) => s.page_index),
  [0, 0, 1, 1, 2, 2, 3, 3, 4, 4],
);
assert.equal(result.xuntu_text_source.segments[0].start, 5);
assert.equal(result.xuntu_text_source.segments.at(-1).end, 2);
for (const [i, s] of result.xuntu_text_source.segments.entries()) {
  if (i > 0) assert.equal(s.start, 0);
  if (i < 9) assert.equal(s.end, Array.from(layout.pages[s.page_index].spans[i % 2].text).length);
}
assert.deepEqual(layout, original);
const single = machineTextExcerpt(
  layout,
  2,
  { spanId: 'span-2-0', offset: 0 },
  { spanId: 'span-2-1', offset: 3 },
);
assert.equal(Object.hasOwn(single.position, 'additionalPages'), false);
assert.ok(
  single.xuntu_text_source.segments.every((s) => !Object.hasOwn(s, 'page_index')),
  'Legacy single-page shape remains exact',
);
for (const mutate of [
  (x) => {
    x.pages[2].status = 'unsupported';
  },
  (x) => {
    x.pages[2].spans = [];
  },
]) {
  const invalid = structuredClone(layout);
  mutate(invalid);
  assert.throws(
    () =>
      machineTextExcerpt(
        invalid,
        0,
        { spanId: 'span-0-0', offset: 0 },
        { spanId: 'span-4-1', offset: 1 },
        4,
      ),
    /空白|不支持/,
  );
}
const large = structuredClone(layout);
large.pages[1].spans[0].text = '😀'.repeat(20001);
assert.throws(
  () =>
    machineTextExcerpt(
      large,
      0,
      { spanId: 'span-0-0', offset: 0 },
      { spanId: 'span-4-1', offset: 1 },
      4,
    ),
  /20,000/,
);
const many = {
  ...layout,
  pages: [
    {
      page_index: 0,
      status: 'supported',
      spans: Array.from({ length: 201 }, (_, i) => span(0, i, 'x')),
    },
  ],
};
assert.throws(
  () =>
    machineTextExcerpt(
      many,
      0,
      { spanId: 'span-0-0', offset: 0 },
      { spanId: 'span-0-200', offset: 1 },
    ),
  /200/,
);
const p = {
  pageIndex: 0,
  rects: [[1, 2, 3, 4]],
  additionalPages: [
    { pageIndex: 1, rects: [[5, 6, 7, 8]] },
    { pageIndex: 2, rects: [[9, 10, 11, 12]] },
  ],
};
assert.equal(positionPageLabel(p), '1–3');
assert.equal(positionPageLabel({ pageIndex: 8 }), '9');
assert.equal(positionPageLabel(undefined), '');
assert.deepEqual(positionPages(undefined), []);
assert.equal(
  positionPageLabel({ pageIndex: 3, rects: [[1, 2, 3, 4]], nextPageRects: [[1, 2, 3, 4]] }),
  '4–5',
);
assert.deepEqual(positionPages({ ...p, nextPageRects: [] }), []);
assert.deepEqual(positionPages({ ...p, additionalPages: [p.additionalPages[1]] }), []);
const document = {
  schema_version: 'pdf-1.1',
  source_sha256: identity.source_sha256,
  configuration: {
    annotators: [{ id: 'human', kind: 'human', name: 'Human' }],
    current_annotator: 'human',
    system: 'entity',
  },
  annotations: [],
  entities: [],
};
const saved = addHighlight(document, result, 'multi', 'today');
assert.deepEqual(saved.annotations[0].position, result.position);
const local = structuredClone(saved);
local.annotations[0].comment = 'My comment';
assert.deepEqual(
  mergeAnnotationDraft(saved, local, saved).document.annotations[0].position,
  result.position,
);

// DOM adapter: each page uses its own real viewport/rects; page labels are outside every text layer.
class FakeRange {
  constructor(start, end) {
    this.startContainer = start;
    this.startOffset = 0;
    this.endContainer = end;
    this.endOffset = end?.textContent?.length || 0;
  }
  coordinates() {
    const coordinate = (node, offset) =>
      node.nodes
        ? offset === 0
          ? node.nodes[0].rank
          : node.nodes.at(-1).rank + node.nodes.at(-1).textContent.length
        : node.rank + offset;
    return [
      coordinate(this.startContainer, this.startOffset),
      coordinate(this.endContainer, this.endOffset),
    ];
  }
  selectNodeContents(layer) {
    this.startContainer = layer.nodes[0];
    this.startOffset = 0;
    this.endContainer = layer.nodes.at(-1);
    this.endOffset = this.endContainer.textContent.length;
  }
  cloneRange() {
    const r = new FakeRange(this.startContainer, this.endContainer);
    r.startOffset = this.startOffset;
    r.endOffset = this.endOffset;
    return r;
  }
  compareBoundaryPoints(kind, other) {
    return this.coordinates()[kind === 0 ? 0 : 1] - other.coordinates()[kind === 0 ? 0 : 1];
  }
  setStart(node, offset) {
    this.startContainer = node;
    this.startOffset = offset;
  }
  setEnd(node, offset) {
    this.endContainer = node;
    this.endOffset = offset;
  }
  intersectsNode(node) {
    const [a, b] = this.coordinates();
    return node.rank + node.textContent.length > a && node.rank < b;
  }
  getClientRects() {
    const [a, b] = this.coordinates();
    return allNodes
      .filter((n) => n.rank + n.textContent.length > a && n.rank < b && n.textContent.trim())
      .map((n) => n.rect);
  }
}
const allNodes = [];
const nativePages = Array.from({ length: 4 }, (_, i) => {
  const top = i * 250;
  const node = {
    nodeType: 3,
    textContent: `Page ${i + 1} words`,
    rank: i * 100,
    rect: { left: 10, top: top + 10, right: 90, bottom: top + 30, width: 80, height: 20 },
  };
  allNodes.push(node);
  const layer = {
    nodes: [node],
    childNodes: [node],
    contains: (n) => n === node || n === layer,
    getBoundingClientRect: () => ({
      left: 0,
      top,
      right: 200,
      bottom: top + 200,
      width: 200,
      height: 200,
    }),
    ownerDocument: {
      createRange: () => new FakeRange(),
      createTreeWalker: () => {
        let index = 0;
        return { nextNode: () => layer.nodes[index++] || null };
      },
    },
  };
  return {
    pageNumber: i + 1,
    element: { querySelector: () => layer },
    viewport: { width: 200, height: 200, convertToPdfPoint: (x, y) => [x, 200 - y + i * 10] },
    kind: 'native',
    ready: true,
  };
});
globalThis.Node = { TEXT_NODE: 3 };
globalThis.NodeFilter = { SHOW_TEXT: 4, SHOW_ELEMENT: 1 };
globalThis.Range = { START_TO_START: 0, END_TO_END: 2 };
const range = new FakeRange(allNodes[0], allNodes[3]);
range.startOffset = 5;
range.endOffset = 6;
const selection = {
  rangeCount: 1,
  isCollapsed: false,
  anchorNode: allNodes[0],
  focusNode: allNodes[3],
  getRangeAt: () => range,
};
const native = readPdfSelection(selection, nativePages, null);
assert.equal(native.text, '1 words\nPage 2 words\nPage 3 words\nPage 4');
assert.deepEqual(JSON.parse(JSON.stringify(native.position)), {
  pageIndex: 0,
  rects: [[10, 170, 90, 190]],
  additionalPages: [
    { pageIndex: 1, rects: [[10, 180, 90, 200]] },
    { pageIndex: 2, rects: [[10, 190, 90, 210]] },
    { pageIndex: 3, rects: [[10, 200, 90, 220]] },
  ],
});
assert.throws(
  () =>
    readPdfSelection(
      selection,
      nativePages.filter((p) => p.pageNumber !== 2),
      null,
    ),
  /尚未载入/,
);
assert.throws(
  () =>
    readPdfSelection(
      selection,
      nativePages.map((p) => (p.pageNumber === 2 ? { ...p, kind: 'machine' } : p)),
      layout,
    ),
  /混选/,
);
assert.throws(
  () =>
    readPdfSelection(
      selection,
      nativePages.map((p) => (p.pageNumber === 2 ? { ...p, ready: false } : p)),
      null,
    ),
  /尚未载入/,
);
const previous = allNodes[1].textContent;
allNodes[1].textContent = '';
assert.throws(() => readPdfSelection(selection, nativePages, null), /没有可选文字/);
allNodes[1].textContent = previous;
assert.equal(range.startOffset, 5, 'Capture and failed retries never mutate the browser range');
assert.equal(range.endOffset, 6);
console.log(
  'Multi-page checks passed: 5-page exact machine quote, per-page native geometry, legacy shape, mixed/missing/blank rejection, limits and immutable recovery.',
);

// Selection lifetime: autoscroll expands retained text, pointer cancellation never offers a save.
const continuous = ts.createSourceFile(
  'ContinuousPdfPages.tsx',
  readFileSync(new URL('../src/reader/ContinuousPdfPages.tsx', import.meta.url), 'utf8'),
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let lifecycle;
function visit(node) {
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(continuous) === 'useEffect' &&
    node.arguments[0]?.getText(continuous).includes("'pointercancel'")
  )
    lifecycle = node.arguments[0];
  ts.forEachChild(node, visit);
}
visit(continuous);
assert.ok(lifecycle);
const listeners = new Map(),
  captured = [],
  pinEvents = [];
const gesture = { current: { dragging: true, keyboard: false } };
const firstNode = {},
  lastNode = {};
let currentSelection = {
  isCollapsed: true,
  anchorNode: firstNode,
  focusNode: firstNode,
  removeAllRanges() {
    this.isCollapsed = true;
  },
};
const nodesToPages = new Map([
  [firstNode, 1],
  [lastNode, 6],
]);
const effect = runInNewContext(
  ts.transpileModule('const effect = ' + lifecycle.getText(continuous), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\neffect;',
  {
    gesture,
    window: { getSelection: () => currentSelection },
    nodePage: (node) => nodesToPages.get(node) ?? null,
    setRetained: (value) => pinEvents.push(value),
    retain: (a, b) => pinEvents.push([a, b]),
    selectionPages: { current: new Map([[6, { pageNumber: 6, element: {}, viewport: {} }]]) },
    interactionRef: { current: (event) => captured.push(event) },
    document: {
      addEventListener: (kind, callback) => listeners.set(kind, callback),
      removeEventListener: (kind) => listeners.delete(kind),
    },
  },
);
const cleanup = effect();
listeners.get('selectionchange')();
assert.equal(pinEvents.length, 0, 'Initial pointerdown collapse must keep the origin mounted');
currentSelection.isCollapsed = false;
currentSelection.focusNode = lastNode;
listeners.get('selectionchange')();
assert.deepEqual(pinEvents.at(-1), [0, 5]);
listeners.get('pointerup')({ type: 'pointerup', clientX: 1, clientY: 2 });
assert.equal(captured.length, 1);
assert.equal(captured[0].pageNumber, 6);
listeners.get('keyup')({ type: 'keyup' });
assert.equal(captured.length, 1, 'Unrelated typing cannot recapture an old PDF selection');
currentSelection.anchorNode = {};
currentSelection.focusNode = {};
listeners.get('selectionchange')();
assert.equal(pinEvents.at(-1), null, 'Selecting sidebar text releases all retained pages');
gesture.current = { dragging: true, keyboard: false };
currentSelection.anchorNode = firstNode;
currentSelection.focusNode = lastNode;
listeners.get('pointercancel')();
assert.equal(currentSelection.isCollapsed, true);
assert.equal(gesture.current, null);
assert.equal(pinEvents.at(-1), null);
assert.equal(captured.length, 1);
cleanup();
assert.equal(listeners.size, 0);
console.log(
  'Selection retention checks passed: 6-page range remains pinned, cancelled drags never save, unrelated selection/typing releases or leaves selection alone.',
);

// React-PDF layers have multiple span children and an endOfContent div. A container range
// yields a whole-page rectangle; only text-node subranges may contribute highlight geometry.
const firstLayer = nativePages[0].element.querySelector();
const extraText = {
  nodeType: 3,
  textContent: ' extra',
  rank: 20,
  rect: { left: 95, top: 10, right: 140, bottom: 30, width: 45, height: 20 },
};
firstLayer.nodes.push(
  { nodeType: 1, tagName: 'SPAN', textContent: ' extra', rank: 20 },
  extraText,
  { nodeType: 1, tagName: 'DIV', className: 'endOfContent', textContent: '', rank: 30 },
);
allNodes.push(extraText);
const getRects = FakeRange.prototype.getClientRects;
let containerReads = 0;
FakeRange.prototype.getClientRects = function () {
  if (this.startContainer !== this.endContainer) {
    containerReads++;
    return [
      { left: 0, top: 0, right: 200, bottom: 200, width: 200, height: 200 },
      ...getRects.call(this),
    ];
  }
  return getRects.call(this);
};
const withoutContainers = readPdfSelection(selection, nativePages, null);
assert.equal(withoutContainers.text, '1 words extra\nPage 2 words\nPage 3 words\nPage 4');
assert.equal(containerReads, 0);
assert.deepEqual(JSON.parse(JSON.stringify(withoutContainers.position.rects)), [
  [10, 170, 90, 190],
  [95, 170, 140, 190],
]);
assert.ok(!withoutContainers.position.rects.some((r) => r[0] === 0 && r[2] === 200));
FakeRange.prototype.getClientRects = getRects;

// A nonfocusable PDF text selection receives Shift+Arrow at body, not at the reader root.
const repeat = effect();
captured.length = 0;
gesture.current = null;
currentSelection = {
  isCollapsed: false,
  anchorNode: firstNode,
  focusNode: lastNode,
  removeAllRanges() {
    this.isCollapsed = true;
  },
};
listeners.get('keydown')({ shiftKey: true, key: 'ArrowRight', target: { closest: () => null } });
assert.equal(gesture.current.keyboard, true);
listeners.get('keyup')({ type: 'keyup' });
assert.equal(captured.length, 1);
gesture.current = null;
listeners.get('keydown')({
  shiftKey: true,
  key: 'ArrowRight',
  target: { closest: () => ({ tagName: 'TEXTAREA' }) },
});
assert.equal(
  gesture.current,
  null,
  'Editing a sidebar field must not reactivate an old PDF selection',
);
repeat();
console.log(
  'Native glyph geometry and body-keyboard checks passed: no container/endOfContent boxes and no stale excerpt after Shift expansion.',
);

// Changing only the DOM end offset invalidates the previous palette before recapture.
const reader = ts.createSourceFile(
  'PaperReader.tsx',
  pdfReaderSource,
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let discardEffect;
function findDiscard(node) {
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(reader) === 'useEffect' &&
    node.arguments[0]?.getText(reader).includes('discardDetachedSelection')
  )
    discardEffect = node.arguments[0];
  ts.forEachChild(node, findDiscard);
}
findDiscard(reader);
assert.ok(discardEffect);
const savedRange = {
  startContainer: firstNode,
  startOffset: 2,
  endContainer: lastNode,
  endOffset: 4,
};
let liveRange = { ...savedRange };
const capturedSelection = { current: { ...savedRange } },
  invalidated = [],
  readerListeners = new Map();
const discard = runInNewContext(
  ts.transpileModule('const install = ' + discardEffect.getText(reader), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\ninstall;',
  {
    capturedSelection,
    window: {
      getSelection: () => ({
        rangeCount: 1,
        isCollapsed: false,
        anchorNode: firstNode,
        focusNode: lastNode,
        getRangeAt: () => liveRange,
      }),
    },
    pane: { current: { contains: () => true } },
    setExcerpt: (value) => invalidated.push(['excerpt', value]),
    setSelectionPlacement: (value) => invalidated.push(['palette', value]),
    document: {
      addEventListener: (kind, fn) => readerListeners.set(kind, fn),
      removeEventListener: (kind) => readerListeners.delete(kind),
    },
  },
);
const removeDiscard = discard();
readerListeners.get('selectionchange')();
assert.deepEqual(invalidated, [], 'An unchanged DOM range keeps its captured excerpt');
liveRange = { ...savedRange, endOffset: 5 };
readerListeners.get('selectionchange')();
assert.deepEqual(invalidated, [
  ['excerpt', null],
  ['palette', null],
]);
assert.equal(capturedSelection.current, null);
removeDiscard();
assert.equal(readerListeners.size, 0);
console.log(
  'Captured selection identity check passed: expanding one character invalidates the old excerpt and color palette.',
);

// Machine selections use the production DOM entry too: no view import, alternate wrapper,
// CSS rectangles or synthetic codepoint boundaries can bypass this full adapter conversion.
const machineDom = layout.pages.map((page) => {
  const children = page.spans.map((item) => {
    const text = { nodeType: 3, textContent: item.text };
    const element = {
      dataset: { machineSpan: item.id },
      textContent: item.text,
      firstChild: text,
      childNodes: [text],
      closest: () => element,
    };
    text.parentElement = element;
    return { text, element };
  });
  const layer = {
    childNodes: children.map((item) => item.element),
    closest: () => null,
    contains: (node) =>
      node === layer || children.some((item) => item.text === node || item.element === node),
  };
  return {
    layer,
    children,
    page: {
      pageNumber: page.page_index + 1,
      kind: 'machine',
      ready: true,
      element: { querySelector: (selector) => (selector === '.machine-text-layer' ? layer : null) },
      viewport: {
        convertToPdfPoint() {
          throw new Error('Machine coordinates must come from the fixed layout');
        },
      },
    },
  };
});
const machinePages = machineDom.map((item) => item.page);
const machineRange = {
  startContainer: machineDom[0].children[0].text,
  startOffset: 7,
  endContainer: machineDom[4].children[1].text,
  endOffset: 2,
};
let reverseMachine = false;
const machineSelection = {
  rangeCount: 1,
  isCollapsed: false,
  get anchorNode() {
    return reverseMachine ? machineRange.endContainer : machineRange.startContainer;
  },
  get focusNode() {
    return reverseMachine ? machineRange.startContainer : machineRange.endContainer;
  },
  getRangeAt: () => machineRange,
};
const machineCaptured = readPdfSelection(machineSelection, machinePages, layout);
assert.equal(
  machineCaptured.text,
  '0\nLast0\nFirst😀1\nLast1\nFirst😀2\nLast2\nFirst😀3\nLast3\nFirst😀4\nLa',
);
assert.equal(
  machineCaptured.xuntu_text_source.segments[0].start,
  6,
  'UTF-16 offset 7 becomes codepoint 6 after emoji',
);
assert.equal(machineCaptured.xuntu_text_source.segments.at(-1).end, 2);
assert.deepEqual(
  machineCaptured.position,
  result.position,
  'Partial selection retains all full-span rectangles on five pages',
);
assert.deepEqual(
  machineCaptured.xuntu_text_source.segments.map((item) => item.page_index),
  [0, 0, 1, 1, 2, 2, 3, 3, 4, 4],
);
reverseMachine = true;
assert.deepEqual(
  readPdfSelection(machineSelection, machinePages, layout),
  machineCaptured,
  'Backward drag retains ordered Range boundaries',
);
reverseMachine = false;
assert.throws(
  () =>
    readPdfSelection(
      machineSelection,
      machinePages.filter((page) => page.pageNumber !== 3),
      layout,
    ),
  /尚未载入/,
);
assert.throws(
  () =>
    readPdfSelection(
      machineSelection,
      machinePages.map((page) => (page.pageNumber === 3 ? { ...page, ready: false } : page)),
      layout,
    ),
  /尚未载入/,
);
const middleNative = { ...nativePages[2], pageNumber: 3 };
assert.throws(
  () =>
    readPdfSelection(
      machineSelection,
      machinePages.map((page) => (page.pageNumber === 3 ? middleNative : page)),
      layout,
    ),
  /混选/,
);
const endNative = nativePages[3];
const originalEnd = machineRange.endContainer;
machineRange.endContainer = allNodes[3];
assert.throws(
  () => readPdfSelection(machineSelection, [...machinePages.slice(0, 3), endNative], layout),
  /混选/,
);
machineRange.endContainer = originalEnd;
for (const status of ['unsupported', 'empty']) {
  const incompatible = structuredClone(layout);
  if (status === 'empty') incompatible.pages[2].spans = [];
  else incompatible.pages[2].status = status;
  assert.throws(
    () => readPdfSelection(machineSelection, machinePages, incompatible),
    /空白|不支持/,
  );
}
assert.throws(() => readPdfSelection(machineSelection, machinePages, null), /版本已变化/);
assert.equal(machineRange.startOffset, 7);
assert.equal(machineRange.endOffset, 2, 'Rejected captures never alter the real range');
assert.deepEqual(layout, original);
console.log(
  'Production machine DOM checks passed: five pages, Unicode endpoints, reverse drag, complete provenance, missing pages and mixed layers.',
);

// Mixed native -> machine -> native capture keeps exact per-source storage and one revision.
allNodes[0].textContent = 'Page 1 words';
const middleText = 'First😀1';
const middleNode = { ...allNodes[1], textContent: middleText };
const middleSpan = {
  dataset: { machineSpan: 'span-1-0' },
  textContent: middleText,
  firstChild: middleNode,
  childNodes: [middleNode],
};
middleSpan.closest = () => middleSpan;
middleNode.parentElement = middleSpan;
const middleLayer = {
  nodes: [middleNode],
  childNodes: [middleSpan],
  closest: () => null,
  contains: (node) => [middleLayer, middleSpan, middleNode].includes(node),
};
const mixedPages = [
  nativePages[0],
  {
    ...nativePages[1],
    kind: 'machine',
    machinePage: layout.pages[1],
    element: { querySelector: () => middleLayer },
  },
  nativePages[2],
];
const mixedRange = new FakeRange(allNodes[0], allNodes[2]);
mixedRange.startOffset = 5;
mixedRange.endOffset = 6;
const mixedSelection = { rangeCount: 1, isCollapsed: false, getRangeAt: () => mixedRange };
const mixed = readPdfSelectionParts(mixedSelection, mixedPages, layout);
assert.deepEqual(
  mixed.map((part) => part.text),
  ['1 words extra', middleText, 'Page 3'],
);
assert.deepEqual(
  mixed.map((part) => !!part.xuntu_text_source),
  [false, true, false],
);
assert.deepEqual(
  mixed.map((part) => part.position.pageIndex),
  [0, 1, 2],
);
assert.equal(
  mixed[1].xuntu_text_source.segments[0].end,
  7,
  'Machine boundary preserves Unicode codepoints',
);
assert.deepEqual(readPdfSelectionParts(selection, nativePages, null), [
  readPdfSelection(selection, nativePages, null),
]);
assert.throws(
  () => readPdfSelectionParts(mixedSelection, mixedPages, structuredClone(layout)),
  /版本/,
);
assert.throws(
  () =>
    readPdfSelectionParts(
      mixedSelection,
      mixedPages.filter((page) => page.pageNumber !== 2),
      layout,
    ),
  /尚未载入/,
);
assert.throws(
  () =>
    readPdfSelectionParts(
      mixedSelection,
      mixedPages.map((page) => (page.pageNumber === 2 ? { ...page, ready: false } : page)),
      layout,
    ),
  /尚未载入/,
);
const machineStart = new FakeRange(middleNode, allNodes[2]);
machineStart.startOffset = 5;
machineStart.endOffset = 6;
assert.deepEqual(
  readPdfSelectionParts(
    { ...mixedSelection, getRangeAt: () => machineStart },
    mixedPages,
    layout,
  ).map((part) => part.text),
  ['😀1', 'Page 3'],
);
const machineEnd = new FakeRange(allNodes[0], middleNode);
machineEnd.startOffset = 5;
machineEnd.endOffset = 7;
assert.equal(
  readPdfSelectionParts({ ...mixedSelection, getRangeAt: () => machineEnd }, mixedPages, layout)[1]
    .text,
  'First😀',
);
const priorMiddle = allNodes[1].textContent;
allNodes[1].textContent = '';
assert.throws(() => readPdfSelectionParts(selection, nativePages, null), /没有可选文字/);
allNodes[1].textContent = priorMiddle;
// Each part fits 20k independently, but the complete gesture exceeds the shared limit.
const priorFirst = allNodes[0].textContent;
allNodes[0].textContent = 'x'.repeat(20000);
assert.throws(() => readPdfSelectionParts(mixedSelection, mixedPages, layout), /20,000/);
allNodes[0].textContent = priorFirst;
// Two individually valid machine groups cannot bypass the 200-span gesture limit.
const splitLayout = structuredClone(layout);
function denseMachinePage(index, count) {
  const pageLayout = splitLayout.pages[index];
  pageLayout.spans = Array.from({ length: count }, (_, number) => span(index, number, 'x'));
  const children = pageLayout.spans.map((item, number) => {
    const text = { nodeType: 3, textContent: item.text, rank: index * 100 + number / 1000 };
    const element = {
      dataset: { machineSpan: item.id },
      textContent: item.text,
      firstChild: text,
      childNodes: [text],
    };
    element.closest = () => element;
    text.parentElement = element;
    return { text, element };
  });
  const layer = {
    childNodes: children.map((item) => item.element),
    nodes: children.map((item) => item.text),
    closest: () => null,
    contains: (node) =>
      node === layer || children.some((item) => item.text === node || item.element === node),
  };
  return {
    children,
    page: {
      pageNumber: index + 1,
      kind: 'machine',
      ready: true,
      machinePage: pageLayout,
      element: { querySelector: () => layer },
    },
  };
}
const denseFirst = denseMachinePage(1, 101),
  denseLast = denseMachinePage(3, 100);
const denseRange = new FakeRange(denseFirst.children[0].text, denseLast.children.at(-1).text);
assert.throws(
  () =>
    readPdfSelectionParts(
      { ...mixedSelection, getRangeAt: () => denseRange },
      [denseFirst.page, nativePages[2], denseLast.page],
      splitLayout,
    ),
  /200 个/,
);
const atomic = addHighlights(document, mixed, ['part-a', 'part-b', 'part-c'], 'today', '#ff6666');
assert.equal(document.annotations.length, 0);
assert.deepEqual(
  atomic.annotations.map((annotation) => annotation.color),
  ['#ff6666', '#ff6666', '#ff6666'],
);
assert.deepEqual(atomic.annotations[1].xuntu_text_source, mixed[1].xuntu_text_source);
assert.throws(() =>
  addHighlights(
    document,
    [...mixed, { text: '', position: mixed[0].position }],
    ['a', 'b', 'c', 'd'],
    'today',
    '#ff6666',
  ),
);
assert.equal(document.annotations.length, 0, 'A rejected final part cannot leak earlier parts');
assert.throws(() => addHighlights(document, mixed, ['a', 'a', 'c'], 'today', '#ff6666'));
console.log(
  'Mixed selection checks passed: native/machine/native, exact Unicode provenance, version/readiness failure, single-source compatibility and atomic additions.',
);

// Execute the real reader handler: all parts publish once and share one existing CAS save.
let createNode;
function findCreate(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'createHighlight') createNode = node;
  ts.forEachChild(node, findCreate);
}
findCreate(reader);
assert.ok(createNode);
const events = [],
  creationErrors = [];
let nextId = 0;
const pendingCreation = { current: null };
const selectedPages = { current: new Map(mixedPages.map((page) => [page.pageNumber, page])) };
const create = runInNewContext(
  ts.transpileModule(createNode.getText(reader), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\ncreateHighlight;',
  {
    workspaceRef: { current: { document } },
    excerpt: mixed,
    busy: false,
    pendingSave: pendingCreation,
    noteStatus: { busy: false },
    conflict: false,
    window: {
      getSelection: () => ({ ...mixedSelection, removeAllRanges: () => events.push('clear') }),
    },
    selectionPageRegistry: selectedPages,
    machineLayout: layout,
    readPdfSelectionParts,
    addHighlights,
    crypto: { randomUUID: () => `created-${nextId++}` },
    replaceWorkspace: (workspace) =>
      events.push(['replace', workspace.document.annotations.length]),
    setSelectedId: (id) => events.push(['selected', id]),
    setHistorical: () => {},
    setNotesOpen: () => events.push('comment'),
    setReadingTab: () => {},
    setExcerpt: () => {},
    setMessage: () => {},
    saveAnnotations: () => {
      events.push('save');
      return Promise.resolve();
    },
    setAnnotationError: (message) => creationErrors.push(message),
  },
);
create('#ffd400', true);
assert.deepEqual(events, [['replace', 3], ['selected', 'created-0'], 'comment', 'clear', 'save']);
assert.deepEqual(creationErrors, []);
selectedPages.current.delete(2);
create('#ffd400');
assert.equal(
  events.filter((event) => event === 'save').length,
  1,
  'Stale registry rejects all parts before another save',
);
assert.match(creationErrors[0], /尚未载入/);
console.log(
  'Reader batch handler passed: one publish, one save, first-part comment, stale capture rejected atomically.',
);

pendingCreation.current = Promise.resolve();
const beforePending = creationErrors.length;
create('#ffd400');
assert.equal(
  creationErrors.length,
  beforePending,
  'An active save blocks a second capture before registry inspection',
);
assert.equal(events.filter((event) => event === 'save').length, 1);

// The reading-guide selection uses the same fresh DOM/provenance check as annotation capture.
let readingCaptureNode;
function findReadingCapture(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'captureReadingSelection')
    readingCaptureNode = node;
  ts.forEachChild(node, findReadingCapture);
}
findReadingCapture(reader);
assert.ok(readingCaptureNode);
const readingSources = [],
  readingErrors = [];
const readingPages = { current: new Map(mixedPages.map((page) => [page.pageNumber, page])) };
const captureReading = runInNewContext(
  ts.transpileModule(readingCaptureNode.getText(reader), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\ncaptureReadingSelection;',
  {
    excerpt: mixed,
    window: { getSelection: () => ({ ...mixedSelection, removeAllRanges: () => {} }) },
    selectionPageRegistry: readingPages,
    machineLayout: layout,
    readPdfSelectionParts,
    structuredClone,
    crypto: { randomUUID: () => 'reading-source' },
    setGuideSelection: (value) => readingSources.push(value),
    setNotesOpen: () => {},
    setExcerpt: () => {},
    setMessage: () => {},
    setAnnotationError: (value) => readingErrors.push(value),
  },
);
captureReading();
assert.deepEqual(readingSources[0].parts, mixed);
assert.notEqual(readingSources[0].parts, mixed, 'Keep an independent selection snapshot');
assert.deepEqual(readingSources[0].parts[1].xuntu_text_source, mixed[1].xuntu_text_source);
readingPages.current.delete(2);
captureReading();
assert.equal(readingSources.length, 1, 'A stale mixed selection cannot create reading evidence');
assert.equal(readingErrors.length, 1);
console.log(
  'Reading selection: real capture handler preserves mixed-page provenance and rejects stale DOM selection.',
);

// Zero-advance PDF.js kerning spaces between underlined/styled glyphs are omitted while real word spaces remain.
{
  const kerningNodes = [
    {
      nodeType: 3,
      textContent: 'a',
      rects: [{ left: 100, top: 20, right: 105, bottom: 32, width: 5, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: ' ',
      rects: [{ left: 105, top: 20, right: 108, bottom: 32, width: 3, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: 'M',
      rects: [{ left: 109, top: 20, right: 117, bottom: 32, width: 8, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: ' ',
      rects: [{ left: 117, top: 20, right: 120, bottom: 32, width: 3, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: 'ulti-',
      rects: [{ left: 117, top: 20, right: 135, bottom: 32, width: 18, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: ' ',
      rects: [{ left: 135, top: 20, right: 138, bottom: 32, width: 3, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: 'M',
      rects: [{ left: 135, top: 20, right: 143, bottom: 32, width: 8, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: ' ',
      rects: [{ left: 143, top: 20, right: 146, bottom: 32, width: 3, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: 'odal',
      rects: [{ left: 143, top: 20, right: 160, bottom: 32, width: 17, height: 12 }],
    },
    { nodeType: 1, tagName: 'BR', textContent: '', rects: [] },
    {
      nodeType: 3,
      textContent: 'Net',
      rects: [{ left: 40, top: 36, right: 54, bottom: 48, width: 14, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: ' ',
      rects: [{ left: 54, top: 36, right: 57, bottom: 48, width: 3, height: 12 }],
    },
    {
      nodeType: 3,
      textContent: 'work',
      rects: [{ left: 54, top: 36, right: 75, bottom: 48, width: 21, height: 12 }],
    },
  ];
  const kernLayer = {
    contains: (n) => n === kernLayer || kerningNodes.includes(n),
    getBoundingClientRect: () => ({
      left: 0,
      top: 0,
      right: 300,
      bottom: 200,
      width: 300,
      height: 200,
    }),
    ownerDocument: {
      createRange() {
        let current = null;
        return {
          selectNodeContents() {},
          cloneRange() {
            return this;
          },
          compareBoundaryPoints: () => 0,
          setStart(n) {
            current = n;
          },
          setEnd() {},
          getClientRects: () => current?.rects || [],
        };
      },
      createTreeWalker() {
        let idx = 0;
        return { nextNode: () => kerningNodes[idx++] || null };
      },
    },
  };
  const kernRange = {
    startContainer: kerningNodes[0],
    startOffset: 0,
    endContainer: kerningNodes.at(-1),
    endOffset: 4,
    cloneRange() {
      return {
        ...this,
        compareBoundaryPoints: () => 0,
        intersectsNode: () => true,
      };
    },
  };
  const kernExcerpt = readPdfSelection(
    { rangeCount: 1, isCollapsed: false, getRangeAt: () => kernRange },
    [
      {
        pageNumber: 1,
        element: { querySelector: () => kernLayer },
        viewport: { width: 300, height: 200, convertToPdfPoint: (x, y) => [x, 200 - y] },
        kind: 'native',
        ready: true,
      },
    ],
    null,
  );
  assert.equal(kernExcerpt.text, 'a Multi-Modal\nNetwork');
}
