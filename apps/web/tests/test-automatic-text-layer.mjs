import assert from 'node:assert/strict';
import { needsMachineText } from '../src/reader/automatic-text-layer.ts';
import { searchPdfText } from '../src/reader/pdf-text-search.ts';
const span = (text, rect) => ({
  text,
  pdf_rect: rect,
  provenance: { json_pointer: '/lines/0/spans/0' },
});
const page = {
  status: 'supported',
  spans: [
    span('body '.repeat(60), [20, 100, 520, 600]),
    span('caption '.repeat(10), [20, 30, 520, 70]),
  ],
};
const item = (text, x, y) => ({
  str: text,
  width: 300,
  height: 10,
  transform: [10, 0, 0, 10, x, y],
  dir: 'ltr',
  hasEOL: true,
});
const body = item('body '.repeat(60), 20, 300);
const caption = item('caption '.repeat(10), 20, 40);
assert.equal(needsMachineText({ items: [body, caption] }, page), false);
assert.equal(needsMachineText({ items: [caption] }, page), true);
assert.equal(needsMachineText({ items: [] }, page), true);
assert.equal(needsMachineText({ items: [] }, { status: 'unsupported', spans: [] }), false);
assert.equal(
  needsMachineText(
    { items: [] },
    { status: 'supported', spans: [span('短标题', [0, 0, 100, 20])] },
  ),
  true,
);
assert.equal(
  needsMachineText({ items: [{ ...body, transform: [0, 10, -10, 0, 20, 300] }] }, page),
  false,
);
const cjk = {
  status: 'supported',
  spans: Array.from({ length: 10 }, (_, i) =>
    span('这是中文正文', [20, 100 + i * 12, 500, 112 + i * 12]),
  ),
};
assert.equal(needsMachineText({ items: [item('1', 20, 10)] }, cjk), true);
const pdf = {
  numPages: 2,
  async getPage(number) {
    return {
      async getTextContent() {
        return { items: number === 1 ? [body, caption] : [caption] };
      },
    };
  },
};
const result = await searchPdfText(pdf, 'body', {
  signal: new AbortController().signal,
  textLayerMode: 'auto',
  machineLayout: { pages: [page, page] },
});
assert.equal(result.results.find((match) => match.page === 1)?.source, 'native');
assert.equal(result.results.find((match) => match.page === 2)?.source, 'machine');
console.log(
  'Automatic text source: native body, image body, short/CJK, rotation and matching search passed.',
);

const split = {
  status: 'supported',
  spans: Array.from({ length: 10 }, (_, i) => span('abcdefghij', [i * 30, 100, (i + 1) * 30, 120])),
};
assert.equal(needsMachineText({ items: [item('abcdefghij'.repeat(10), 0, 105)] }, split), false);
