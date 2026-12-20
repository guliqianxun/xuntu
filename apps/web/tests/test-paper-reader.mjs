import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import { resolveAnchorNavigation } from '../src/reader/pdf-anchor-policy.mjs';
import {
  addHighlight,
  annotationDraftNeedsProtection,
  coalesceDisplayRects,
  draftGlossIds,
  mergeAnnotationDraft,
  mergePdfLineRects,
  readAnnotationDraft,
  sameDocument,
  selectionPdfRects,
  viewportRect,
} from '../src/reader/paper-reader-state.ts';

const bounds = { left: 100, top: 50, right: 500, bottom: 350, width: 400, height: 300 };
// Cropped PDF, 90-degree rotation, 2x PDF scale and 0.5x CSS scale.
const viewport = {
  width: 800,
  height: 600,
  convertToPdfPoint: (x, y) => [y / 2 + 10, x / 2 + 20],
  convertToViewportRectangle: ([x1, y1, x2, y2]) => [
    (y1 - 20) * 2,
    (x1 - 10) * 2,
    (y2 - 20) * 2,
    (x2 - 10) * 2,
  ],
};
const clientRect = { left: 120, top: 60, right: 140, bottom: 80, width: 20, height: 20 };
const positions = selectionPdfRects([clientRect, { ...clientRect }], bounds, viewport);
assert.deepEqual(positions, [[20, 40, 40, 60]]);
assert.deepEqual(viewportRect(positions[0], viewport), {
  left: 40,
  top: 20,
  width: 40,
  height: 40,
});
assert.deepEqual(
  selectionPdfRects(
    [{ left: 600, top: 80, right: 630, bottom: 100, width: 30, height: 20 }],
    bounds,
    viewport,
  ),
  [],
);
assert.deepEqual(selectionPdfRects([clientRect], { ...bounds, width: 0 }, viewport), []);
const flipped = {
  ...viewport,
  convertToPdfPoint: (x, y) => [x / 2 + 10, 500 - y / 2],
  convertToViewportRectangle: ([x1, y1, x2, y2]) => [
    (x1 - 10) * 2,
    (500 - y1) * 2,
    (x2 - 10) * 2,
    (500 - y2) * 2,
  ],
};
assert.deepEqual(selectionPdfRects([clientRect], bounds, flipped), [[30, 470, 50, 490]]);
assert.deepEqual(viewportRect([30, 470, 50, 490], flipped), {
  left: 40,
  top: 20,
  width: 40,
  height: 40,
});

const empty = {
  schema_version: 'pdf-1.1',
  source_sha256: 'a'.repeat(64),
  configuration: {
    annotators: [{ id: 'local', name: '本地标注', kind: 'human' }],
    current_annotator: 'local',
    system: 'entity',
  },
  annotations: [],
  entities: [],
};
const excerpt = {
  text: 'An exact selected excerpt.',
  position: { pageIndex: 0, rects: positions },
};
const first = addHighlight(empty, excerpt, 'first', '2026-10-01T00:00:00Z');
assert.equal(first.annotations[0].text, excerpt.text);
assert.deepEqual(first.annotations[0].position, excerpt.position);
assert.equal(first.entities[0].annotation_id, 'first');
assert.equal(first.entities[0].status, 'draft');
assert.equal(empty.annotations.length, 0);
assert.throws(() => addHighlight(empty, { ...excerpt, text: ' ' }, 'blank', 'today'));
const local = addHighlight(first, excerpt, 'local-addition', 'today');
const remote = addHighlight(
  first,
  { ...excerpt, text: 'Different evidence' },
  'remote-addition',
  'today',
);
const merged = mergeAnnotationDraft(first, local, remote);
assert.equal(merged.conflicts.length, 0);
assert.deepEqual(
  new Set(merged.document.annotations.map((item) => item.id)),
  new Set(['first', 'local-addition', 'remote-addition']),
);
assert.equal(merged.document.entities.length, 3);
assert.equal(first.annotations.length, 1);
const updatedRemote = structuredClone(first);
updatedRemote.annotations[0].text = 'New source wording';
const deletedLocal = { ...first, annotations: [], entities: [] };
assert.equal(mergeAnnotationDraft(first, deletedLocal, updatedRemote).conflicts.length, 1);
const keepServer = mergeAnnotationDraft(first, deletedLocal, updatedRemote, { first: 'current' });
assert.equal(keepServer.conflicts.length, 0);
assert.equal(keepServer.document.annotations[0].text, 'New source wording');
assert.equal(keepServer.document.entities.length, 1);
const keepDeletion = mergeAnnotationDraft(first, deletedLocal, updatedRemote, { first: 'local' });
assert.equal(keepDeletion.document.annotations.length, 0);
assert.equal(keepDeletion.document.entities.length, 0);
assert.throws(
  () => mergeAnnotationDraft(first, local, { ...remote, source_sha256: 'b'.repeat(64) }),
  /PDF 版本不同/,
);
assert.equal(sameDocument(first, { ...first, annotations: [{ ...first.annotations[0] }] }), true);
const draft = { base: { document: first, revision: 'r1' }, document: local };
assert.deepEqual(
  readAnnotationDraft({ getItem: () => JSON.stringify(draft) }, 'key', empty.source_sha256),
  draft,
);
assert.equal(
  readAnnotationDraft({ getItem: () => JSON.stringify(draft) }, 'key', 'b'.repeat(64)),
  null,
);
assert.equal(readAnnotationDraft({ getItem: () => '{broken' }, 'key', empty.source_sha256), null);
// 留 marks come back with the draft after a reload, but only for highlights it still holds.
const keptId = local.annotations[0].id;
const marked = { ...draft, glossIds: [keptId, 'gone', 7] };
const restored = readAnnotationDraft(
  { getItem: () => JSON.stringify(marked) },
  'key',
  empty.source_sha256,
);
assert.deepEqual(draftGlossIds(restored), [keptId]);
assert.deepEqual(draftGlossIds(draft), []);
// Storage failures require the exact exported snapshot; ordinary recoverable edits stay navigable.
assert.equal(annotationDraftNeedsProtection(draft, false, null), false);
assert.equal(annotationDraftNeedsProtection(draft, true, null), true);
assert.equal(annotationDraftNeedsProtection(draft, true, structuredClone(draft)), false);
const continuedDraft = { ...draft, document: addHighlight(local, excerpt, 'continued', 'today') };
assert.equal(annotationDraftNeedsProtection(continuedDraft, true, draft), true);
assert.equal(
  annotationDraftNeedsProtection(
    { ...draft, base: { ...draft.base, revision: 'r2' } },
    true,
    draft,
  ),
  true,
);
assert.equal(
  annotationDraftNeedsProtection({ base: draft.base, document: first }, true, null),
  false,
);
console.log(
  'Paper reader checks passed: crop/rotation/CSS scaling, fixed excerpts, paired records, concurrent additions, delete conflicts and recoverable drafts.',
);

// Exercise the component's real callback without a browser or a PDF renderer.
// A nonempty return is reported as an error by mountNoteGraph, even if the page moved.
const componentSource = ts.createSourceFile(
  'PaperReader.tsx',
  readFileSync(new URL('../src/reader/PaperReader.tsx', import.meta.url), 'utf8'),
  ts.ScriptTarget.ESNext,
  true,
  ts.ScriptKind.TSX,
);
let navigationFunction;
function findNavigation(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'navigateAnchor')
    navigationFunction = node;
  ts.forEachChild(node, findNavigation);
}
findNavigation(componentSource);
assert.ok(navigationFunction, 'PaperReader must provide its anchor navigation callback');
const navigationCode = ts.transpileModule(navigationFunction.getText(componentSource), {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText;
const navigationEvents = [];
const navigate = runInNewContext(navigationCode + '\nnavigateAnchor;', {
  resolveAnchorNavigation,
  workspaceRef: { current: { document: first } },
  sourceSha256: empty.source_sha256,
  pageCount: 1,
  changePage: (page) => navigationEvents.push(['page', page]),
  setSelectedId: () => {},
  setHistorical: () => {},
  setMessage: (message) => navigationEvents.push(['message', message]),
  pane: { current: { scrollIntoView: () => {} } },
});
const fixedAnchor = { ...first.annotations[0], source_sha256: empty.source_sha256 };
assert.equal(navigate(fixedAnchor), '');
assert.deepEqual(navigationEvents[0], ['page', 1]);
assert.match(navigationEvents.at(-1)[1], /已定位保存的 PDF 出处/);
navigationEvents.length = 0;
assert.equal(navigate({ ...fixedAnchor, id: 'deleted' }), '');
assert.match(navigationEvents.at(-1)[1], /固定的历史出处/);
navigationEvents.length = 0;
assert.equal(navigate({ source_sha256: empty.source_sha256, position: { pageIndex: 0 } }), '');
assert.match(navigationEvents.at(-1)[1], /历史高亮未重新绘制/);
for (const anchor of [
  null,
  { ...fixedAnchor, source_sha256: 'b'.repeat(64) },
  { ...fixedAnchor, position: { pageIndex: 1 } },
]) {
  navigationEvents.length = 0;
  assert.ok(navigate(anchor), 'Unavailable sources must still report an error');
  assert.equal(navigationEvents.length, 0);
}
console.log(
  'Anchor navigation checks passed: successful and historical navigation report status, while unavailable sources still report errors.',
);

// Intra-word LaTeX underline splits merge into clean per-line bars without altering multi-line bounds.
const fragmentedWordRects = [
  [247.37, 356.47, 254.66, 369.55],
  [254.89, 356.47, 273.37, 369.55],
  [270.62, 356.47, 277.91, 369.55],
  [278.15, 356.47, 295.6, 369.55],
  [53.79, 345.55, 67.62, 358.63],
  [66.89, 345.55, 87.14, 358.63],
];
assert.deepEqual(mergePdfLineRects(fragmentedWordRects), [
  [247.37, 356.47, 295.6, 369.55],
  [53.79, 345.55, 87.14, 358.63],
]);
assert.deepEqual(
  coalesceDisplayRects([
    [10, 170, 90, 190],
    [95, 170, 140, 190],
  ]),
  [[10, 170, 140, 190]],
);
