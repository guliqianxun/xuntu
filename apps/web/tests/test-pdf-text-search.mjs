import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { searchPdfText, SEARCH_RESULT_LIMIT } from '../src/reader/pdf-text-search.ts';

const settle = () => new Promise((resolve) => setImmediate(resolve));
const item = (str, hasEOL = false) => ({ str, hasEOL });
function document(pages, options = {}) {
  const reads = new Map();
  let active = 0,
    maximum = 0;
  return {
    numPages: pages.length,
    reads,
    maximum: () => maximum,
    async getPage(page) {
      return {
        async getTextContent() {
          reads.set(page, (reads.get(page) ?? 0) + 1);
          active++;
          maximum = Math.max(maximum, active);
          try {
            await options.beforeRead?.(page, reads.get(page));
            if (pages[page - 1] instanceof Error) throw pages[page - 1];
            return { items: pages[page - 1] };
          } finally {
            active--;
          }
        },
      };
    },
  };
}
const search = (pdf, query, options = {}) =>
  searchPdfText(pdf, query, { signal: new AbortController().signal, ...options });

// Full-document search is independent of mounted pages and respects item/line boundaries.
let pdf = document([
  [
    item('Inter'),
    item('national ', true),
    item('collaboration 中文'),
    { type: 'beginMarkedContent' },
  ],
  [],
  new Error('unreadable'),
  [item('Page 4, line 12. Literal (x+y)?')],
]);
let result = await search(pdf, 'INTERNATIONAL   collaboration');
assert.equal(result.matches, 1);
assert.equal(result.results[0].text, 'International collaboration');
assert.deepEqual(result.emptyNativePages, [2]);
assert.deepEqual(result.failedPages, [3]);
assert.equal(result.scanned, 4);
assert.equal((await search(pdf, '中文')).matches, 1);
assert.equal((await search(pdf, '(x+y)?')).results[0].page, 4);
assert.equal((await search(pdf, 'inter national')).matches, 0, 'No invented space within a word');
assert.equal(pdf.reads.get(1), 1, 'Successful pages are reused across queries');
assert.equal(pdf.maximum(), 1);
assert.deepEqual(
  Object.keys(result.results[0]).sort(),
  ['after', 'before', 'page', 'source', 'text'],
  'No fictional glyph rectangle or fraction',
);

// A transient failure is retryable, while successful pages are never extracted again.
pdf = document([[item('stable')], [item('recovered')]], {
  beforeRead(page, count) {
    if (page === 2 && count === 1) throw new Error('temporary');
  },
});
assert.deepEqual((await search(pdf, 'recovered')).failedPages, [2]);
assert.equal((await search(pdf, 'recovered')).matches, 1);
assert.equal(pdf.reads.get(1), 1);
assert.equal(pdf.reads.get(2), 2);

const span = (text, line, index) => ({
  text,
  provenance: { json_pointer: `/pdf_info/0/para_blocks/0/lines/${line}/spans/${index}` },
});
const layout = {
  pages: [
    {
      status: 'supported',
      spans: [span('inter', 0, 0), span('national', 0, 1), span('cooperation', 1, 0)],
    },
    { status: 'unsupported', spans: [] },
    { status: 'supported', spans: [] },
  ],
};
pdf = document([
  [item('native only header')],
  [item('international cooperation')],
  [item('hidden native')],
]);
result = await search(pdf, 'international cooperation', { machineLayout: layout });
assert.deepEqual(
  result.results.map(({ page, source }) => [page, source]),
  [
    [1, 'machine'],
    [2, 'native'],
  ],
);
assert.deepEqual(result.emptyMachinePages, [3]);
assert.equal(
  pdf.reads.has(1),
  false,
  'Supported machine pages replace native text, as in the reader',
);
assert.equal((await search(pdf, 'inter national', { machineLayout: layout })).matches, 0);
assert.equal((await search(pdf, 'native only header', { machineLayout: layout })).matches, 0);
assert.equal((await search(pdf, 'native only header')).results[0].source, 'native');

// Cancellation stops scheduling new pages. Switching mode shares one extraction queue.
let release;
const gate = new Promise((resolve) => {
  release = resolve;
});
pdf = document([[item('old')], [item('new')], [item('last')]], { beforeRead: () => gate });
const controller = new AbortController();
const abandoned = search(pdf, 'old', { signal: controller.signal });
await settle();
controller.abort();
const abandonedCheck = assert.rejects(abandoned, { name: 'AbortError' });
const replacement = search(pdf, 'new', {
  machineLayout: { pages: [{ status: 'supported', spans: [] }] },
});
await settle();
assert.equal(pdf.reads.has(2), false, 'Different page reads are queued behind the in-flight read');
release();
await abandonedCheck;
assert.equal((await replacement).results[0].page, 2);
assert.equal(pdf.maximum(), 1);
assert.equal(pdf.reads.get(1), 1);
assert.equal((await search(document([[item('different document')]]), 'old')).matches, 0);

// Complete counts remain distinct from bounded navigation results, including a long PDF.
pdf = document(
  Array.from({ length: 61 }, (_, index) => [item(index === 60 ? 'Last page target' : '')]),
);
assert.equal((await search(pdf, 'target')).results[0].page, 61);
result = await search(document([[item('x '.repeat(SEARCH_RESULT_LIMIT + 7))]]), 'x');
assert.equal(result.matches, SEARCH_RESULT_LIMIT + 7);
assert.equal(result.results.length, SEARCH_RESULT_LIMIT);
await assert.rejects(search({ numPages: 401 }, 'x'), /400/);

// Run the actual component/effects with controllable asynchronous searches.
const require = createRequire(import.meta.url);
const { renderToStaticMarkup } = require('react-dom/server');
const code = ts.transpileModule(
  readFileSync(new URL('../src/reader/PdfTextSearch.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
class FakeElement {
  constructor(editable = false) {
    this.editable = editable;
    this.focused = 0;
  }
  closest() {
    return this.editable ? this : null;
  }
  focus() {
    this.focused++;
  }
  select() {}
}
function harness() {
  const slots = [],
    pending = [],
    requests = [],
    listeners = new Map(),
    navigations = [];
  let cursor = 0,
    tree;
  let props = {
    pdf: { numPages: 6 },
    active: true,
    machineEnabled: false,
    machineLayout: null,
    machineError: '',
    onNavigate: (page) => navigations.push(page),
  };
  const exports = {};
  runInNewContext(code, {
    exports,
    AbortController,
    Element: FakeElement,
    window: {
      addEventListener: (name, fn) => listeners.set(name, fn),
      removeEventListener: (name, fn) => {
        if (listeners.get(name) === fn) listeners.delete(name);
      },
    },
    require: (name) =>
      name === './pdf-text-search.css'
        ? {}
        : name === './ReaderIcon'
          ? { ReaderIcon: () => null }
          : name === './pdf-text-search'
            ? {
                searchQuery: (text) => text.replace(/\s+/gu, ' ').trim(),
                searchPdfText: (pdf, query, options) =>
                  new Promise((resolve, reject) =>
                    requests.push({ pdf, query, options, resolve, reject }),
                  ),
              }
            : name === 'react'
              ? {
                  useState(initial) {
                    const index = cursor++;
                    if (!(index in slots))
                      slots[index] = typeof initial === 'function' ? initial() : initial;
                    return [
                      slots[index],
                      (next) => {
                        slots[index] = typeof next === 'function' ? next(slots[index]) : next;
                      },
                    ];
                  },
                  useRef(initial) {
                    const index = cursor++;
                    return (slots[index] ??= { current: initial });
                  },
                  useEffect(effect, dependencies) {
                    const index = cursor++,
                      previous = slots[index];
                    if (
                      previous &&
                      dependencies.every((value, i) => value === previous.dependencies[i])
                    )
                      return;
                    pending.push(() => {
                      previous?.cleanup?.();
                      slots[index] = { dependencies, cleanup: effect() };
                    });
                  },
                }
              : require(name),
  });
  function render(next = {}) {
    props = { ...props, ...next };
    cursor = 0;
    tree = exports.PdfTextSearch(props);
    for (const element of elements(tree))
      if (element.props?.ref)
        element.props.ref.current ??= new FakeElement(element.type === 'input');
    return renderToStaticMarkup(tree);
  }
  const find = (predicate) => {
    const found = elements(tree).find(predicate);
    assert.ok(found, 'Expected component control');
    return found;
  };
  return {
    render,
    requests,
    listeners,
    navigations,
    flush: () => pending.splice(0).forEach((run) => run()),
    input: () => find((element) => element.type === 'input'),
    button: (label) =>
      find(
        (element) =>
          element.type === 'button' &&
          (element.props['aria-label'] === label || element.props.children === label),
      ),
    section: () => find((element) => element.type === 'section'),
  };
}
const completed = (text, page = 4, extras = {}) => ({
  scanned: 6,
  total: 6,
  matches: 2,
  failedPages: [],
  emptyNativePages: [],
  emptyMachinePages: [],
  results: [
    { page, source: 'native', before: '', text, after: ' context' },
    { page: 6, source: 'native', before: '', text, after: '' },
  ],
  ...extras,
});
let app = harness();
assert.ok(!app.render().includes('查找文字'));
app.flush();
let prevented = false;
app.listeners.get('keydown')({
  key: 'f',
  ctrlKey: true,
  target: new FakeElement(true),
  preventDefault: () => {
    prevented = true;
  },
});
assert.equal(prevented, false, 'Shortcut does not steal editor input shortcuts');
app.listeners.get('keydown')({
  key: 'f',
  metaKey: true,
  target: new FakeElement(),
  preventDefault: () => {
    prevented = true;
  },
});
assert.equal(prevented, true);
app.render();
app.flush();
assert.ok(app.input().props.ref.current.focused > 0);
app.input().props.onChange({ target: { value: 'old' } });
app.render();
app.flush();
assert.equal(app.requests.length, 1);
app.input().props.onChange({ target: { value: 'new' } });
app.render();
app.flush();
assert.equal(app.requests[0].options.signal.aborted, true);
app.requests[0].resolve(completed('OLD CONTENT'));
await settle();
assert.ok(!app.render().includes('OLD CONTENT'));
app.requests[1].resolve(completed('<new match>'));
await settle();
let markup = app.render();
assert.match(markup, /找到 2 处/);
assert.match(markup, /&lt;new match&gt;/);
assert.match(markup, /仅定位到页/);
const enter = (shiftKey = false) =>
  app.input().props.onKeyDown({
    key: 'Enter',
    shiftKey,
    nativeEvent: { isComposing: false },
    preventDefault() {},
  });
enter();
app.render();
enter();
app.render();
enter(true);
app.render();
assert.deepEqual(app.navigations, [4, 6, 4]);
app.section().props.onKeyDown({ key: 'Escape', preventDefault() {}, stopPropagation() {} });
assert.ok(!app.render().includes('查找文字'));
app.flush();
assert.equal(app.requests[1].options.signal.aborted, true);

// Already visible results disappear synchronously on document/mode changes.
app.button('查找正文').props.onClick();
app.render();
app.flush();
app.requests[2].resolve(completed('PREVIOUS PDF'));
await settle();
app.render();
assert.ok(!app.render({ pdf: { numPages: 3 } }).includes('PREVIOUS PDF'));
app.flush();
assert.equal(app.requests[2].options.signal.aborted, true);
app.requests[3].resolve(completed('NATIVE OLD'));
await settle();
app.render();
markup = app.render({ machineEnabled: true });
app.flush();
assert.ok(!markup.includes('NATIVE OLD'));
assert.match(markup, /正在准备可查找文字/);
assert.equal(
  app.requests.length,
  4,
  'Does not silently search native while machine identity is unavailable',
);
app.render({ machineLayout: { pages: [] } });
app.flush();
app.requests[4].resolve(
  completed('MACHINE', 2, {
    results: [{ page: 2, source: 'machine', before: '', text: 'MACHINE', after: '' }],
    failedPages: [3],
    emptyNativePages: [1],
  }),
);
await settle();
markup = app.render();
assert.match(markup, /机器文字 · 未核验/);
assert.match(markup, /读取失败页：3/);
assert.match(markup, /未提取到原生文字的页：1/);
app.button('重试失败页').props.onClick();
assert.ok(!app.render().includes('MACHINE'));
app.flush();
assert.equal(app.requests.length, 6);
app.render({ active: false });
app.flush();
assert.equal(app.listeners.has('keydown'), false);
assert.equal(app.requests[5].options.signal.aborted, true);
app.requests[5].resolve(completed('LATE CLOSED'));
await settle();
assert.ok(!app.render().includes('LATE CLOSED'));

// Zero-match wording and failures cannot imply a completed search of image-only pages.
app = harness();
app.render();
app.flush();
app.button('查找正文').props.onClick();
app.render();
app.flush();
app.input().props.onChange({ target: { value: 'missing' } });
app.render();
app.flush();
app.requests[0].resolve(
  completed('', 1, { matches: 0, results: [], emptyNativePages: [1, 2], failedPages: [3] }),
);
await settle();
markup = app.render();
assert.match(markup, /不能据此判断全文无匹配/);
assert.match(markup, /可能是扫描或图片页/);
console.log(
  'PDF text search: full-document, cache/retry, machine boundaries, cancellation, limits, component keyboard and identity checks passed',
);
