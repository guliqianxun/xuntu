import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { annotationsAtPoint } from '../src/reader/annotation-hit-state.ts';
import { pdfAreaRectangle } from '../src/reader/pdf-area-state.ts';

const bounds = { left: 100, top: 50, width: 400, height: 300 };
// PDF crop + rotation + canvas/CSS scaling, matching the text-selection geometry contract.
const viewport = { width: 800, height: 600, convertToPdfPoint: (x, y) => [y / 2 + 10, x / 2 + 20] };
assert.deepEqual(
  pdfAreaRectangle({ x: 120, y: 60 }, { x: 160, y: 90 }, bounds, viewport),
  [20, 40, 50, 80],
);

// The real selector must ignore a still-estimated parent slot while other page metadata
// is delayed. Execute its pointer handlers with CSS bounds derived from its rendered box.
const require = createRequire(import.meta.url);
const areaExports = {};
const selectorCode = ts.transpileModule(
  readFileSync(new URL('../src/reader/PdfAreaSelector.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
runInNewContext(selectorCode, {
  exports: areaExports,
  require: (name) => {
    if (name === 'react')
      return { useRef: (value) => ({ current: value }), useState: (value) => [value, () => {}] };
    if (name === './pdf-area-state') return { pdfAreaRectangle };
    return require(name);
  },
});
for (const slotHeight of [800 * Math.SQRT2, 600]) {
  for (const cssScale of [1, 0.5]) {
    const saved = [];
    const selector = areaExports.PdfAreaSelector({
      pageNumber: 41,
      viewport,
      onSelect: (...args) => saved.push(args),
    });
    const target = {
      getBoundingClientRect: () => ({
        left: 100,
        top: 50,
        width: (selector.props.style?.width ?? 800) * cssScale,
        height: (selector.props.style?.height ?? slotHeight) * cssScale,
      }),
      setPointerCapture() {},
      hasPointerCapture: () => true,
      releasePointerCapture() {},
    };
    const event = (x, y) => ({
      button: 0,
      pointerId: 1,
      currentTarget: target,
      clientX: 100 + x * cssScale,
      clientY: 50 + y * cssScale,
      preventDefault() {},
      stopPropagation() {},
    });
    selector.props.onPointerDown(event(100, 100));
    selector.props.onPointerUp(event(300, 300));
    assert.equal(saved.length, 1);
    assert.equal(saved[0][0], 41);
    assert.deepEqual(
      saved[0][1],
      [60, 70, 160, 170],
      'metadata completion must not change the captured PDF region',
    );
    selector.props.onPointerDown(event(100, 100));
    selector.props.onPointerCancel();
    selector.props.onPointerUp(event(300, 300));
    assert.equal(saved.length, 1, 'a cancelled pointer must never save a region');
  }
}
assert.deepEqual(
  pdfAreaRectangle({ x: 160, y: 90 }, { x: 120, y: 60 }, bounds, viewport),
  [20, 40, 50, 80],
);
assert.deepEqual(
  pdfAreaRectangle({ x: 120, y: 60 }, { x: 800, y: 900 }, bounds, viewport),
  [20, 40, 310, 420],
);
assert.equal(pdfAreaRectangle({ x: 120, y: 60 }, { x: 123, y: 64 }, bounds, viewport), null);
assert.equal(pdfAreaRectangle({ x: 120, y: 60 }, { x: Infinity, y: 80 }, bounds, viewport), null);
assert.equal(
  pdfAreaRectangle({ x: 120, y: 60 }, { x: 160, y: 90 }, { ...bounds, width: 0 }, viewport),
  null,
);
const flipped = { width: 800, height: 600, convertToPdfPoint: (x, y) => [x / 2 - 50, 500 - y / 2] };
assert.deepEqual(
  pdfAreaRectangle({ x: 120, y: 60 }, { x: 160, y: 90 }, bounds, flipped),
  [-30, 460, 10, 490],
);
// Coordinates stay identical when the same visible region is captured after CSS resizing.
assert.deepEqual(
  pdfAreaRectangle(
    { x: 140, y: 70 },
    { x: 220, y: 130 },
    { ...bounds, width: 800, height: 600 },
    viewport,
  ),
  [20, 40, 50, 80],
);

// The reader must select a stored region even when the scanned page has no text layer.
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
const code = ts.transpileModule(callback.getText(source), {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText;
const annotations = [
  { id: 'area', type: 'image', position: { pageIndex: 1, rects: [[20, 40, 50, 80]] } },
];
const intents = [];
const capture = runInNewContext(code + '\ncaptureSelection;', {
  busy: false,
  conflict: false,
  pendingSave: { current: null },
  capturedSelection: { current: null },
  noteStatus: { busy: false },
  window: { getSelection: () => null },
  visible: annotations,
  annotationsAtPoint,
  setExcerpt() {},
  setSelectionPlacement() {},
  hitPicker: { dismiss() {} },
  selectAnnotation: (id, origin) => intents.push({ id, origin }),
});
capture({
  pages: [],
  pageNumber: 2,
  element: { querySelector: () => null, getBoundingClientRect: () => bounds },
  viewport,
  point: { x: 140, y: 70 },
});
assert.deepEqual(intents, [{ id: 'area', origin: 'pdf' }]);
intents.length = 0;
capture({
  pages: [],
  pageNumber: 1,
  element: { querySelector: () => null, getBoundingClientRect: () => bounds },
  viewport,
  point: { x: 140, y: 70 },
});
assert.equal(intents.length, 0, 'a region on another page must not be selected');
console.log(
  'PDF region checks passed: crop/rotation/scaling, reverse and clipped drags, tiny/invalid cancellation and selecting a region without any text layer.',
);
