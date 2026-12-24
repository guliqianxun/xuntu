import assert from 'node:assert/strict';
import { positionPageLabel } from '../src/reader/pdf-positions.mjs';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import {
  clampContextMenuPlacement,
  resolveRangeUpdateTarget,
} from '../src/reader/pdf-context-menu-state.ts';
import {
  HIGHLIGHT_COLORS,
  addAreaAnnotation,
  annotationEditPolicy,
  removeHighlight,
  replaceHighlightSelection,
  updateHighlight,
} from '../src/reader/highlight-editor-state.ts';

const document = {
  schema_version: 'pdf-1.1',
  source_sha256: 'a'.repeat(64),
  configuration: {
    current_annotator: 'local',
    annotators: [
      { id: 'local', name: 'Local', kind: 'human' },
      { id: 'model', name: 'Model', kind: 'model' },
    ],
    system: 'entity',
  },
  annotations: [
    {
      id: 'first',
      type: 'highlight',
      text: 'Unchanged exact source.',
      comment: '',
      color: '#ffd400',
      sortIndex: '00000|one',
      position: { pageIndex: 0, rects: [[10, 20, 30, 40]], nextPageRects: [[11, 21, 31, 41]] },
      dateCreated: '2026-01-01T00:00:00Z',
      dateModified: '2026-01-01T00:00:00Z',
      tags: [{ name: 'existing tag' }],
    },
  ],
  entities: [
    {
      annotation_id: 'first',
      annotator_id: 'local',
      target_id: 'group-identity',
      derived_from: null,
      decision: 'active',
      label: 'Method',
      notes: 'Existing review',
      question: '',
      resolution: '',
      status: 'reviewed',
      reviewer: 'Existing reviewer',
    },
  ],
};
const original = structuredClone(document);
const changed = updateHighlight(
  document,
  'first',
  { color: '#A28AE5', comment: 'My interpretation' },
  '2026-10-01T00:00:00Z',
);
assert.deepEqual(document, original, 'Updates cannot mutate the base revision');
assert.equal(changed.annotations[0].color, '#A28AE5');
assert.equal(changed.annotations[0].comment, 'My interpretation');
assert.equal(changed.annotations[0].dateModified, '2026-10-01T00:00:00Z');
for (const key of ['text', 'position', 'id', 'sortIndex', 'dateCreated', 'tags'])
  assert.deepEqual(changed.annotations[0][key], original.annotations[0][key]);
assert.equal(
  changed.entities,
  document.entities,
  'Presentation edits do not rewrite attribution or review',
);
assert.equal(changed.source_sha256, document.source_sha256);
assert.equal(updateHighlight(document, 'first', {}, 'later'), document);
assert.equal(updateHighlight(document, 'first', { comment: '' }, 'later'), document);
assert.equal(updateHighlight(document, 'first', { color: '#ffd400' }, 'later'), document);
for (const patch of [
  { text: 'Forged source' },
  { position: { pageIndex: 8 } },
  { id: 'new' },
  { color: 'red' },
  { color: '#123456<script>' },
  { color: undefined },
  { comment: null },
  [],
  null,
])
  assert.throws(() => updateHighlight(document, 'first', patch, 'later'));

const removed = removeHighlight(document, 'first');
assert.deepEqual(removed.annotations, []);
assert.deepEqual(removed.entities, []);
assert.deepEqual(document, original, 'Deleting the current record cannot mutate saved history');
assert.equal(removed.configuration, document.configuration);

for (const mutate of [
  (doc) => {
    doc.entities = [];
  },
  (doc) => {
    doc.annotations.push(structuredClone(doc.annotations[0]));
  },
  (doc) => {
    doc.entities.push(structuredClone(doc.entities[0]));
  },
  (doc) => {
    doc.configuration.current_annotator = 'model';
  },
  (doc) => {
    doc.entities[0].annotator_id = 'model';
  },
  (doc) => {
    doc.entities[0].decision = 'excluded';
  },
  (doc) => {
    doc.annotations[0].type = 'image';
  },
]) {
  const invalid = structuredClone(document);
  mutate(invalid);
  assert.ok(annotationEditPolicy(invalid, 'first').readOnlyReason);
  assert.throws(() => updateHighlight(invalid, 'first', { comment: 'edit' }, 'later'));
  assert.throws(() => removeHighlight(invalid, 'first'));
}
assert.throws(() => removeHighlight(document, 'missing'));

const derived = structuredClone(document);
derived.annotations.push({ ...structuredClone(derived.annotations[0]), id: 'other' });
derived.entities.push({
  ...structuredClone(derived.entities[0]),
  annotation_id: 'other',
  annotator_id: 'model',
  derived_from: 'first',
  decision: 'excluded',
});
assert.equal(annotationEditPolicy(derived, 'first').readOnlyReason, null);
assert.ok(annotationEditPolicy(derived, 'first').deleteDisabledReason);
assert.throws(() => removeHighlight(derived, 'first'), /引用/);
assert.equal(
  updateHighlight(derived, 'first', { comment: 'My comment' }, 'later').entities[1],
  derived.entities[1],
);
derived.entities[1].derived_from = null;
assert.equal(
  annotationEditPolicy(derived, 'first').deleteDisabledReason,
  null,
  'A shared target_id is a grouping key, not a foreign key to this annotation',
);
assert.deepEqual(
  removeHighlight(derived, 'first').entities.map((item) => item.annotation_id),
  ['other'],
);

const regionRect = [-10, 20, 120, 180];
const withArea = addAreaAnnotation(document, 1, regionRect, 'area', '2026-10-01T00:00:00Z');
const area = withArea.annotations[1];
assert.equal(area.type, 'image');
assert.equal(area.text, '', 'A rectangle must not pretend to provide OCR or a source quote');
assert.equal(area.xuntu_annotator_id, 'local');
assert.equal(area.color, '#ffd400');
assert.equal(area.position.pageIndex, 1);
assert.deepEqual(area.position.rects, [regionRect]);
assert.equal(withArea.entities, document.entities, 'An image region must not add a text entity');
assert.deepEqual(document, original);
regionRect[0] = 0;
assert.equal(area.position.rects[0][0], -10, 'Stored geometry must not share the live drag array');
assert.equal(annotationEditPolicy(withArea, 'area').readOnlyReason, null);
const editedArea = updateHighlight(
  withArea,
  'area',
  { color: '#2ea8e5', comment: 'My region note' },
  'later',
);
assert.equal(editedArea.annotations[1].text, '');
assert.equal(editedArea.annotations[1].xuntu_annotator_id, 'local');
assert.equal(editedArea.annotations[1].position, area.position);
assert.equal(editedArea.annotations[1].comment, 'My region note');
assert.deepEqual(removeHighlight(editedArea, 'area'), document);
assert.throws(() => updateHighlight(withArea, 'area', { xuntu_annotator_id: 'model' }, 'later'));
for (const owner of [undefined, '', 'another-human', 'model']) {
  const imported = structuredClone(withArea);
  imported.annotations[1].xuntu_annotator_id = owner;
  assert.ok(annotationEditPolicy(imported, 'area').readOnlyReason);
  assert.throws(() => removeHighlight(imported, 'area'));
  assert.throws(() => updateHighlight(imported, 'area', { comment: 'edit' }, 'later'));
}
for (const [page, rect] of [
  [-1, [0, 0, 20, 30]],
  [1.5, [0, 0, 20, 30]],
  [false, [0, 0, 20, 30]],
  [0, [0, 0, 0, 30]],
  [0, [10, 0, 0, 30]],
  [0, [0, 0, 20, Infinity]],
  [0, [0, 0, 20, NaN]],
  [0, [0, 0, 20]],
])
  assert.throws(() => addAreaAnnotation(document, page, rect, 'invalid', 'now'));
assert.throws(() => addAreaAnnotation(document, 0, [0, 0, 20, 30], 'first', 'now'));
assert.throws(() => addAreaAnnotation(document, 0, [0, 0, 20, 30], '', 'now'));
assert.throws(() => addAreaAnnotation(document, 0, [0, 0, 20, 30], 'invalid', 'now', 'red'));
const modelDocument = structuredClone(document);
modelDocument.configuration.current_annotator = 'model';
assert.throws(() => addAreaAnnotation(modelDocument, 0, [0, 0, 20, 30], 'invalid', 'now'));

// Execute the actual stateless component with React elements; no browser or PDF needed.
const require = createRequire(import.meta.url);
const exports = {};
const source = readFileSync(new URL('../src/reader/HighlightEditor.tsx', import.meta.url), 'utf8');
const code = ts.transpileModule(source, {
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.ReactJSX,
  },
}).outputText;
runInNewContext(code, {
  exports,
  require: (name) =>
    name === './highlight-editor-state'
      ? { HIGHLIGHT_COLORS }
      : name.endsWith('pdf-positions.mjs')
        ? { positionPageLabel }
        : require(name),
});
const { HighlightEditor } = exports;
function elements(value) {
  if (!value || typeof value !== 'object') return [];
  if (Array.isArray(value)) return value.flatMap(elements);
  return [value, ...elements(value.props?.children)];
}
const events = [];
const props = {
  annotation: document.annotations[0],
  busy: false,
  onChange: (...args) => events.push(['change', ...args]),
  onDelete: (...args) => events.push(['delete', ...args]),
  onBlur: () => events.push(['blur']),
};
let nodes = elements(HighlightEditor(props));
const editor = nodes.find((item) => item.type === 'textarea');
assert.equal(editor.props.value, '');
editor.props.onChange({ target: { value: 'Draft survives in parent state' } });
assert.equal(events[0][0], 'change');
assert.equal(events[0][1], 'first');
assert.equal(events[0][2].comment, 'Draft survives in parent state');
assert.deepEqual(
  document,
  original,
  'The component delegates drafts rather than mutating annotations',
);
const editorSection = nodes.find((item) => item.type === 'section');
const internalControl = {};
const editorTarget = { contains: (target) => target === internalControl };
assert.equal(editor.props.onBlur, undefined, 'The section owns focus-exit saving');
editorSection.props.onBlur({ currentTarget: editorTarget, relatedTarget: internalControl });
assert.equal(events.length, 1, 'Moving to color or delete must not begin a save before its click');
editorSection.props.onBlur({ currentTarget: editorTarget, relatedTarget: {} });
assert.deepEqual(events[1], ['blur']);
nodes.find((item) => item.props?.['aria-label'] === '改为蓝色高亮').props.onClick();
assert.equal(events[2][2].color, '#2ea8e5');
nodes.find((item) => item.type === 'button' && item.props.children === '删除高亮').props.onClick();
assert.deepEqual(events[3], ['delete', 'first']);
editorSection.props.onBlur({ currentTarget: editorTarget, relatedTarget: null });
assert.deepEqual(events[4], ['blur'], 'Leaving the editor without another focus target also saves');
assert.equal(
  nodes.filter((item) => ['input', 'textarea'].includes(item.type)).length,
  1,
  'Exact source and PDF position have no editing controls',
);
nodes = elements(HighlightEditor({ ...props, annotation: changed.annotations[0] }));
assert.equal(nodes.find((item) => item.type === 'textarea').props.value, 'My interpretation');
assert.equal(
  nodes.find((item) => item.props?.['aria-label'] === '改为紫色高亮').props['aria-pressed'],
  true,
);
for (const extra of [{ busy: true }, { readOnlyReason: 'Another annotator' }]) {
  nodes = elements(HighlightEditor({ ...props, ...extra }));
  assert.equal(nodes.find((item) => item.type === 'fieldset').props.disabled, true);
  // During a save the comment box itself stays focusable: test-reader-focus.mjs.
  assert.equal(
    nodes.find((item) => item.type === 'button' && item.props.children === '删除高亮').props
      .disabled,
    true,
  );
}
assert.equal(nodes.find((item) => item.type === 'textarea').props.disabled, true);
nodes = elements(
  HighlightEditor({ ...props, deleteDisabledReason: 'Derived version depends on this source' }),
);
assert.equal(nodes.find((item) => item.type === 'textarea').props.disabled, false);
assert.equal(
  nodes.find((item) => item.type === 'button' && item.props.children === '删除高亮').props.disabled,
  true,
);
nodes = elements(HighlightEditor({ ...props, annotation: area }));
assert.equal(nodes[0].props['aria-label'], '编辑当前区域标注');
assert.equal(nodes.filter((item) => item.type === 'blockquote').length, 0);
assert.ok(nodes.some((item) => item.props?.children === '无文字摘录；此标注保存原文区域的位置。'));
assert.equal(
  nodes.find((item) => item.type === 'textarea').props['aria-label'],
  '当前区域标注的批注',
);
assert.ok(nodes.find((item) => item.type === 'button' && item.props.children === '删除区域标注'));

const resized = replaceHighlightSelection(
  changed,
  'first',
  {
    text: 'Expanded full sentence source.',
    position: { pageIndex: 1, rects: [[12, 24, 180, 42]] },
  },
  '2026-11-01T00:00:00Z',
);
assert.equal(resized.annotations[0].id, 'first');
assert.equal(resized.annotations[0].color, '#A28AE5');
assert.equal(resized.annotations[0].comment, 'My interpretation');
assert.equal(resized.annotations[0].text, 'Expanded full sentence source.');
assert.deepEqual(resized.annotations[0].position, { pageIndex: 1, rects: [[12, 24, 180, 42]] });
assert.equal(
  resized.entities[0].status,
  'draft',
  'Changing highlight bounds downgrades prior review status to draft',
);
assert.throws(
  () =>
    replaceHighlightSelection(
      withArea,
      'area',
      { text: 'Cannot convert region', position: { pageIndex: 1, rects: [[1, 2, 30, 40]] } },
      'later',
    ),
  /文字高亮/,
);
assert.throws(
  () =>
    replaceHighlightSelection(
      document,
      'first',
      {
        text: 'Cross-layer attempt',
        position: { pageIndex: 0, rects: [[1, 2, 30, 40]] },
        xuntu_text_source: { source_sha256: 'a'.repeat(64), layout_sha256: 'b'.repeat(64) },
      },
      'later',
    ),
  /跨原生与机器/,
);
console.log(
  'Highlight editor checks passed: attribution, immutable evidence, paired deletion, derived sources, controlled comment drafts and busy state.',
);

// Right-click context menu smart target resolution: point hit -> selected -> unique geometric overlap
const newExcerpt = [
  {
    text: 'Expanded full sentence over existing mark.',
    position: { pageIndex: 0, rects: [[8, 18, 140, 42]] },
  },
];
const overlapHit = resolveRangeUpdateTarget(
  document,
  document.annotations,
  newExcerpt,
  undefined,
  [],
);
assert.equal(
  overlapHit?.reason,
  'overlap',
  'Overlapping an existing highlight resolves range update without pre-clicking',
);
assert.equal(overlapHit?.annotation.id, 'first');

const selectedHit = resolveRangeUpdateTarget(
  document,
  document.annotations,
  [{ text: 'Non-overlapping line', position: { pageIndex: 0, rects: [[10, 90, 120, 105]] } }],
  document.annotations[0],
  [],
);
assert.equal(selectedHit?.reason, 'selected');

const pointHit = resolveRangeUpdateTarget(
  document,
  document.annotations,
  [{ text: 'Non-overlapping line', position: { pageIndex: 0, rects: [[10, 90, 120, 105]] } }],
  undefined,
  [document.annotations[0]],
);
assert.equal(pointHit?.reason, 'point');

// Ambiguous overlap across 2 separate highlights never guesses blindly
const twoMarks = structuredClone(document);
twoMarks.annotations.push({
  ...structuredClone(twoMarks.annotations[0]),
  id: 'second',
  position: { pageIndex: 0, rects: [[60, 20, 110, 40]] },
});
twoMarks.entities.push({
  ...structuredClone(twoMarks.entities[0]),
  annotation_id: 'second',
  target_id: 'second-group',
});
assert.equal(
  resolveRangeUpdateTarget(twoMarks, twoMarks.annotations, newExcerpt, undefined, []),
  null,
);
assert.deepEqual(
  clampContextMenuPlacement(
    { x: 990, y: 780 },
    { width: 224, height: 320 },
    { width: 1024, height: 800 },
  ),
  { left: 792, top: 472 },
);
console.log('PDF right-click context menu target resolution and viewport clamping passed.');
