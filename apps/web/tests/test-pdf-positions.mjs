import assert from 'node:assert/strict';
import { positionPages, positionPageLabel } from '../src/reader/pdf-positions.mjs';

const original = {
  pageIndex: 0,
  rects: [[10, 10, 30, 20]],
  additionalPages: [{ pageIndex: 1, rects: [[5, 5, 25, 15]] }],
};
const before = structuredClone(original);
assert.equal(positionPageLabel(original), '1–2');
assert.equal(positionPages(original).length, 2);
assert.deepEqual(original, before);

for (const invalid of [
  [10, 10, 10, 20],
  [10, 20, 30, 10],
  [10, 10, Infinity, 20],
  [10, 10, '30', 20],
  [10, 10, 30],
  null,
]) {
  for (const pageIndex of [0, 1]) {
    const document = structuredClone(original);
    const page = pageIndex === 0 ? document : document.additionalPages[0];
    page.rects.push(invalid);
    assert.deepEqual(positionPages(document), [], 'Never draw a partial extended excerpt');
    assert.equal(positionPageLabel(document), '', 'Never label rejected evidence as complete');
  }
}
const extraField = structuredClone(original);
extraField.additionalPages[0].unexpected = true;
assert.deepEqual(positionPages(extraField), [], 'Match the server additional-page contract');

assert.deepEqual(positionPages({ pageIndex: 3 }), [{ pageIndex: 3, rects: [] }]);
assert.equal(
  positionPageLabel({ pageIndex: 0, rects: [[1, 1, 1, 1]], nextPageRects: [[2, 2, 2, 2]] }),
  '1–2',
  'Legacy zero-area positions remain readable',
);
console.log('PDF position checks passed: complete extended geometry and legacy compatibility.');
