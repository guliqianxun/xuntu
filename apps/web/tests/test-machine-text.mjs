import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pdfReaderSource } from './pdf-reader-source.mjs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import {
  codepointOffset,
  machineTextExcerpt,
  readMachineTextLayout,
} from '../src/reader/machine-text-selection.ts';
import {
  addHighlight,
  mergeAnnotationDraft,
  readAnnotationDraft,
} from '../src/reader/paper-reader-state.ts';
import { updateHighlight } from '../src/reader/highlight-editor-state.ts';
import { readPdfSelection } from '../src/reader/pdf-selection.ts';

const identity = {
  source_sha256: 'a'.repeat(64),
  archive_sha256: 'b'.repeat(64),
  layout_sha256: 'c'.repeat(64),
  layout_member: 'paper/layout.json',
};
const span = (n, text, line = 0) => ({
  id: `mineru-layout:${String(n).padStart(64, '0')}`,
  kind: 'machine_text',
  text,
  bbox: [10, 10 + n * 20, 150, 25 + n * 20],
  pdf_rect: [10, 200 - (25 + n * 20), 150, 200 - (10 + n * 20)],
  location_precision: 'layout_span',
  provenance: {
    ...identity,
    json_pointer: `/pdf_info/0/para_blocks/0/lines/${line}/spans/${n}`,
    span_type: 'text',
    raw_score: null,
  },
});
const layout = {
  schema: 'mineru-layout@1',
  origin: 'machine',
  ...identity,
  location_precision: 'layout_span',
  coordinates: { bbox: 'layout_points_top_left', pdf_rect: 'pdf_user_space_bottom_left' },
  pages: [
    {
      page_index: 0,
      width: 200,
      height: 200,
      status: 'supported',
      reason: null,
      spans: [span(0, ' A😀e\u0301'), span(1, ' tail '), span(2, 'Next line', 1)],
    },
    {
      page_index: 1,
      width: 200,
      height: 200,
      status: 'unsupported',
      reason: 'cropped_pdf_page',
      spans: [],
    },
  ],
};
const original = structuredClone(layout);
assert.equal(readMachineTextLayout(layout, identity.source_sha256, 2), layout);
assert.equal(codepointOffset('A😀e\u0301', 3), 2);
assert.equal(codepointOffset('A😀e\u0301', 5), 4, 'Combining marks remain separate codepoints');
for (const offset of [-1, 2, 9, 1.2]) assert.throws(() => codepointOffset('A😀B', offset));
const start = { spanId: layout.pages[0].spans[0].id, offset: 2 };
const end = { spanId: layout.pages[0].spans[2].id, offset: 4 };
const excerpt = machineTextExcerpt(layout, 0, start, end);
assert.equal(excerpt.text, '😀e\u0301 tail \nNext');
assert.equal(excerpt.xuntu_text_source.segments[0].start, 2);
assert.equal(excerpt.xuntu_text_source.segments[0].end, 5);
assert.deepEqual(
  excerpt.position.rects,
  layout.pages[0].spans.map((s) => s.pdf_rect),
  'Partial characters still save full span boxes',
);
assert.deepEqual(Object.keys(excerpt.position).sort(), ['pageIndex', 'rects']);
assert.equal(machineTextExcerpt(layout, 0, start, { spanId: start.spanId, offset: 3 }).text, '😀');
assert.equal(
  machineTextExcerpt(layout, 0, { spanId: start.spanId, offset: 5 }, end).text,
  ' tail \nNext',
);
assert.equal(
  machineTextExcerpt(layout, 0, start, { spanId: end.spanId, offset: 0 }).text,
  '😀e\u0301 tail ',
);
for (const args of [
  [1, start, end],
  [0, end, start],
  [0, { ...start, spanId: 'foreign' }, end],
  [0, { ...start, offset: 2.5 }, end],
  [0, start, { ...end, offset: 99 }],
  [0, start, start],
])
  assert.throws(() => machineTextExcerpt(layout, ...args));
assert.deepEqual(layout, original);
for (const mutate of [
  (x) => {
    x.source_sha256 = 'd'.repeat(64);
  },
  (x) => {
    x.pages[0].spans[0].provenance.archive_sha256 = 'd'.repeat(64);
  },
  (x) => {
    x.pages[0].spans[0].pdf_rect[0] = 0;
  },
  (x) => {
    x.pages[0].spans[0].bbox[0] = NaN;
  },
  (x) => {
    x.pages[0].spans[0].pdf_rect[2] = Infinity;
  },
  (x) => {
    x.pages[0].spans[1].id = x.pages[0].spans[0].id;
  },
  (x) => {
    x.pages[1].spans.push(x.pages[0].spans[0]);
  },
  (x) => {
    x.pages[1].page_index = 0;
  },
  (x) => {
    x.pages[0].spans[0].provenance.json_pointer = '/forged';
  },
  (x) => {
    x.coordinates.pdf_rect = 'screen';
  },
]) {
  const bad = structuredClone(layout);
  mutate(bad);
  assert.throws(() => readMachineTextLayout(bad, identity.source_sha256, 2));
}
// PDF page_index and its JSON array ordinal are distinct in the backend contract.
const reordered = structuredClone(layout);
for (const item of reordered.pages[0].spans)
  item.provenance.json_pointer = item.provenance.json_pointer.replace(
    '/pdf_info/0/',
    '/pdf_info/1/',
  );
assert.equal(readMachineTextLayout(reordered, identity.source_sha256, 2), reordered);

const empty = {
  schema_version: 'pdf-1.1',
  source_sha256: identity.source_sha256,
  configuration: {
    annotators: [{ id: 'local', name: 'Local', kind: 'human' }],
    current_annotator: 'local',
    system: 'entity',
  },
  annotations: [],
  entities: [],
};
const saved = addHighlight(empty, excerpt, 'selected', 'today');
assert.deepEqual(saved.annotations[0].xuntu_text_source, excerpt.xuntu_text_source);
assert.equal(saved.entities[0].status, 'draft');
excerpt.xuntu_text_source.segments[0].start = 0;
excerpt.position.rects[0][0] = 0;
assert.equal(saved.annotations[0].xuntu_text_source.segments[0].start, 2);
assert.equal(saved.annotations[0].position.rects[0][0], 10);
const edited = updateHighlight(
  saved,
  'selected',
  { comment: 'My interpretation', color: '#2ea8e5' },
  'later',
);
assert.deepEqual(edited.annotations[0].xuntu_text_source, saved.annotations[0].xuntu_text_source);
const draft = { base: { revision: 'v1', document: saved }, document: edited };
assert.deepEqual(
  readAnnotationDraft({ getItem: () => JSON.stringify(draft) }, 'key', identity.source_sha256),
  draft,
);
const concurrent = structuredClone(saved);
concurrent.annotations[0].comment = 'Other comment';
const merged = mergeAnnotationDraft(saved, edited, concurrent, { selected: 'local' });
assert.deepEqual(
  merged.document.annotations[0].xuntu_text_source,
  saved.annotations[0].xuntu_text_source,
);
assert.throws(() =>
  addHighlight(empty, { ...excerpt, xuntu_text_source: null }, 'invalid', 'today'),
);
assert.throws(() =>
  addHighlight(
    empty,
    {
      ...excerpt,
      xuntu_text_source: { ...excerpt.xuntu_text_source, source_sha256: 'd'.repeat(64) },
    },
    'foreign',
    'today',
  ),
);

// Run the actual DOM adapter with a minimal range: no CSS measurements enter saved coordinates.
const require = createRequire(import.meta.url);
const code = ts.transpileModule(
  readFileSync(new URL('../src/reader/MachineTextLayer.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
globalThis.Node = { TEXT_NODE: 3 };
const nodes = layout.pages[0].spans.map((item) => {
  const text = { nodeType: 3 };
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
  childNodes: nodes.map((n) => n.element),
  contains: (node) => node === layer || nodes.some((n) => node === n.text || node === n.element),
  closest: () => null,
};
const range = {
  startContainer: nodes[0].text,
  startOffset: 2,
  endContainer: nodes[2].text,
  endOffset: 4,
};
let backwards = false;
const selection = {
  rangeCount: 1,
  isCollapsed: false,
  get anchorNode() {
    return backwards ? range.endContainer : range.startContainer;
  },
  get focusNode() {
    return backwards ? range.startContainer : range.endContainer;
  },
  getRangeAt: () => range,
};
const pages = [
  {
    pageNumber: 1,
    element: { querySelector: () => layer },
    viewport: { width: 200, height: 200 },
    kind: 'machine',
    ready: true,
  },
];
const read = () => readPdfSelection(selection, pages, layout);
assert.equal(read().text, '😀e\u0301 tail \nNext');
// Reversed mouse drag has ordered Range endpoints but opposite anchor/focus.
backwards = true;
assert.equal(read().text, '😀e\u0301 tail \nNext');
const outside = { nodeType: 3 };
range.endContainer = outside;
assert.throws(read, /页外|文字层/);
backwards = false;
range.endContainer = nodes[2].text;
selection.rangeCount = 2;
assert.throws(read);
selection.rangeCount = 1;
range.startOffset = 3;
assert.throws(read, /Unicode/);
range.startOffset = 2;
selection.isCollapsed = true;
assert.throws(read);
selection.isCollapsed = false;
// Exercise span-element and layer-element endpoints through the same public reader entry.
range.startContainer = nodes[0].element;
range.startOffset = 0;
range.endContainer = layer;
range.endOffset = layer.childNodes.length;
assert.equal(read().text, ' A😀e\u0301 tail \nNext line');
range.startContainer = layer;
range.startOffset = 1;
range.endContainer = nodes[2].element;
range.endOffset = 1;
assert.equal(read().text, ' tail \nNext line');
range.startContainer = nodes[0].text;
range.startOffset = 2;
const nativeNode = { nodeType: 3 };
const nativePage = {
  pageNumber: 2,
  element: { querySelector: () => ({ contains: (node) => node === nativeNode }) },
  kind: 'native',
  ready: true,
};
range.endContainer = nativeNode;
range.endOffset = 1;
assert.throws(() => readPdfSelection(selection, [...pages, nativePage], layout), /混选/);
range.endContainer = nodes[2].text;
range.endOffset = 4;
assert.throws(() => readPdfSelection(selection, pages, null), /版本已变化/);
console.log(
  'Machine text checks passed: runtime identity, Unicode, exact line joins, full-span geometry, mixed-layer rejection and provenance through edit/draft/CAS.',
);

// The page renderer must mount exactly one selectable text source per page.
const continuousSource = ts.createSourceFile(
  'ContinuousPdfPages.tsx',
  readFileSync(new URL('../src/reader/ContinuousPdfPages.tsx', import.meta.url), 'utf8'),
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let renderPage, pageBinding;
function inspectContinuous(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'RenderedPdfPage') renderPage = node;
  if (
    ts.isCallExpression(node) &&
    node.expression.getText(continuousSource) === 'useLayoutEffect' &&
    node.arguments[0]?.getText(continuousSource).includes('querySelector<HTMLDivElement>')
  )
    pageBinding = node;
  ts.forEachChild(node, inspectContinuous);
}
inspectContinuous(continuousSource);
assert.ok(renderPage);
assert.ok(pageBinding);
const Page = () => null,
  MachineTextLayer = () => null;
const viewport = { width: 200, height: 200 };
let stateIndex = 0;
const renderCode = ts.transpileModule(renderPage.getText(continuousSource), {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.ReactJSX,
  },
}).outputText;
const rendered = runInNewContext(renderCode + '\nRenderedPdfPage;', {
  exports: {},
  require,
  Page,
  MachineTextLayer,
  PdfAreaSelector: () => null,
  useRef: (initial) => ({ current: initial }),
  useState: (initial) => [
    stateIndex++ === 0 ? viewport : typeof initial === 'function' ? initial() : initial,
    () => {},
  ],
  useMemo: (factory) => factory(),
  useCallback: (fn) => fn,
  useLayoutEffect() {},
});
function elements(value) {
  if (Array.isArray(value)) return value.flatMap(elements);
  if (!value || typeof value !== 'object') return [];
  return [value, ...elements(value.props?.children)];
}
for (const machinePage of [undefined, layout.pages[0], layout.pages[1]]) {
  stateIndex = 0;
  let highlightRendering;
  const nodes = elements(
    rendered({
      pageNumber: 1,
      width: 200,
      onTextLayerReady() {},
      onPageInteraction() {},
      areaMode: false,
      onAreaSelected() {},
      renderHighlights: (_pageNumber, _viewport, rendering) => {
        highlightRendering = rendering;
        return null;
      },
      machinePage,
      textLayerMode: 'machine',
      machineLoading: false,
      canvas: true,
      decisions: new Map(),
    }),
  );
  assert.equal(
    nodes.find((n) => n.type === Page).props.renderTextLayer,
    machinePage?.status !== 'supported',
  );
  assert.equal(
    nodes.filter((n) => n.type === MachineTextLayer).length,
    machinePage?.status === 'supported' ? 1 : 0,
  );
  assert.equal(highlightRendering.ready, false, 'unrendered text/canvas cannot enable overlays');
  assert.equal(highlightRendering.kind, machinePage?.status === 'supported' ? 'machine' : 'native');
}
// Remounting a page for native <-> machine mode must invalidate the candidate layer's DOM ref.
const pageElement = { current: null },
  modeContext = {
    active: true,
    currentPage: 1,
    range: [0, 1],
    width: 200,
    machineLayout: null,
    pageElement,
    onTextLayerReady() {},
  };
const dependencies = () =>
  runInNewContext(pageBinding.arguments[1].getText(continuousSource), modeContext);
const nativeDependencies = dependencies();
modeContext.machineLayout = layout;
assert.ok(
  dependencies().some((value, index) => value !== nativeDependencies[index]),
  'Mode switch must rebind candidate pageElement',
);
const oldNode = {},
  newNode = {};
pageElement.current = oldNode;
const bind = runInNewContext(
  ts.transpileModule('const bind = ' + pageBinding.arguments[0].getText(continuousSource), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\nbind;',
  {
    ...modeContext,
    root: { current: { querySelector: () => newNode } },
  },
);
bind();
assert.equal(pageElement.current, newNode);

// Closing the switch or changing paper/version cancels loading and suppresses late responses.
const readerSource = ts.createSourceFile(
  'PaperReader.tsx',
  pdfReaderSource,
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let loadEffect, clearEffect;
function inspectReader(node) {
  if (ts.isCallExpression(node) && node.arguments[0]) {
    const body = node.arguments[0].getText(readerSource);
    if (node.expression.getText(readerSource) === 'useEffect' && body.includes('/machine-text'))
      loadEffect = node.arguments[0];
    if (
      node.expression.getText(readerSource) === 'useLayoutEffect' &&
      body.includes('removeAllRanges')
    )
      clearEffect = node.arguments[0];
  }
  ts.forEachChild(node, inspectReader);
}
inspectReader(readerSource);
assert.ok(loadEffect);
assert.ok(clearEffect);
const effects = [];
let resolveLoad;
const load = runInNewContext(
  ts.transpileModule('const load = ' + loadEffect.getText(readerSource), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\nload;',
  {
    AbortController,
    window: { setTimeout, clearTimeout },
    machineEnabled: true,
    paperId: 'paper',
    sourceSha256: identity.source_sha256,
    pageCount: 2,
    machineTextVersion: 'v1',
    readMachineTextLayout,
    setMachineData: (value) => effects.push(['data', value]),
    setMachineError: (value) => effects.push(['error', value]),
    setMachineLoading: (value) => effects.push(['loading', value]),
    api: () =>
      new Promise((resolve) => {
        resolveLoad = resolve;
      }),
  },
);
const cleanup = load();
cleanup();
resolveLoad(layout);
await new Promise((resolve) => setImmediate(resolve));
assert.deepEqual(
  effects,
  [
    ['data', null],
    ['error', ''],
    ['loading', true],
  ],
  'Old response must not update the new view',
);
const cleared = [];
const clear = runInNewContext(
  ts.transpileModule('const clear = ' + clearEffect.getText(readerSource), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText + '\nclear;',
  {
    capturedSelection: { current: null },
    setExcerpt: (value) => cleared.push(['excerpt', value]),
    setSelectionPlacement: (value) => cleared.push(['palette', value]),
    window: {
      getSelection: () => ({ anchorNode: {}, removeAllRanges: () => cleared.push(['dom']) }),
    },
    pane: { current: { contains: () => true } },
  },
);
clear();
assert.deepEqual(cleared, [['excerpt', null], ['palette', null], ['dom']]);
console.log(
  'Machine reader lifecycle checks passed: exclusive rendering, native fallback, fresh candidate DOM refs and discarded late loads/selections.',
);

const layerExports = {};
runInNewContext(code, {
  exports: layerExports,
  require: (name) =>
    name === 'react'
      ? { useRef: () => ({ current: null }), useLayoutEffect() {} }
      : name.endsWith('.css')
        ? {}
        : name === './paper-reader-state'
          ? { viewportRect: () => ({ left: 10, top: 20, width: 80, height: 12 }) }
          : require(name),
});
const layerView = layerExports.MachineTextLayer({
  page: layout.pages[0],
  viewport: { width: 200, height: 500 },
  onReady() {},
});
assert.equal(layerView.props.style.width, 200);
assert.equal(
  layerView.props.style.height,
  500,
  'Layer bounds use rendered PDF viewport, never the virtual slot estimate',
);
assert.equal(
  layerView.props.className,
  'machine-text-layer',
  'Candidate native glyph matching must not see this fitted text',
);
console.log(
  'Machine layer bounds check passed: actual rendered viewport independently of virtual slot estimates.',
);
