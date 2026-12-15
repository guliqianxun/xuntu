import assert from 'node:assert/strict';
import { resolveAnchorNavigation } from '../src/reader/pdf-anchor-policy.mjs';

const sourceSha256 = 'a'.repeat(64);
const native = {
  id: 'highlight',
  type: 'highlight',
  text: 'Saved quotation',
  position: { pageIndex: 0, rects: [[10, 10, 50, 30]] },
};
const anchor = {
  ...structuredClone(native),
  native_annotation_id: native.id,
  source_sha256: sourceSha256,
};
const resolve = (annotations, snapshot = anchor, hash = sourceSha256) =>
  resolveAnchorNavigation(snapshot, annotations, hash);

assert.deepEqual(resolve([native]), { kind: 'current', location: { annotationID: 'highlight' } });
assert.equal(
  resolve([
    { ...native, color: '#ffffff', position: { rects: native.position.rects, pageIndex: 0 } },
  ]).kind,
  'current',
);

for (const changed of [
  { ...native, text: 'Changed quotation' },
  { ...native, position: { ...native.position, pageIndex: 1 } },
  { ...native, position: { ...native.position, rects: [[50, 50, 90, 80]] } },
  { ...native, type: 'underline' },
]) {
  const target = resolve([changed]);
  assert.equal(target.kind, 'historical');
  assert.deepEqual(target.location, { pageIndex: 0 });
  assert.match(target.message, /历史高亮未重新绘制/);
}
assert.deepEqual(resolve([]).location, { pageIndex: 0 });
assert.equal(resolve([native], anchor, 'b'.repeat(64)).kind, 'unavailable');
assert.equal(resolve([native], native).kind, 'unavailable');
assert.equal(resolve([native], { ...native, source_sha256: sourceSha256 }).kind, 'current');
assert.equal(resolve([], { ...anchor, position: { pageIndex: -1 } }).kind, 'unavailable');
assert.equal(resolveAnchorNavigation(null, [], sourceSha256).kind, 'unavailable');
console.log(
  'PASS: fixed excerpts, native ID reuse, deleted highlights, legacy anchors and PDF version checks',
);

const machine = {
  ...structuredClone(native),
  xuntu_text_source: {
    kind: 'mineru_layout',
    layout_sha256: 'b'.repeat(64),
    segments: [{ span_id: 'line1', start: 0, end: 10 }],
    precision: 'layout_span',
  },
};
const machineAnchor = {
  ...structuredClone(machine),
  native_annotation_id: native.id,
  source_sha256: sourceSha256,
};
assert.equal(resolve([machine], machineAnchor).kind, 'current');
for (const current of [
  native,
  {
    ...machine,
    xuntu_text_source: { ...machine.xuntu_text_source, layout_sha256: 'c'.repeat(64) },
  },
  {
    ...machine,
    xuntu_text_source: {
      ...machine.xuntu_text_source,
      segments: [{ span_id: 'line1', start: 1, end: 10 }],
    },
  },
]) {
  assert.equal(resolve([current], machineAnchor).kind, 'historical');
}
assert.equal(resolve([machine], anchor).kind, 'historical');
assert.equal(resolve([{ ...native, xuntu_text_source: null }], anchor).kind, 'historical');
assert.equal(
  resolve([{ ...machine, color: '#00ff00', comment: 'My explanation' }], machineAnchor).kind,
  'current',
);
console.log('PASS: machine text source identity, source changes and native legacy compatibility');
