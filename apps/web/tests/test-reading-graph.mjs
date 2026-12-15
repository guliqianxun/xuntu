import assert from 'node:assert/strict';
import {
  connectNodes,
  dropGraphSources,
  deleteEdge,
  deleteNode,
  expandNodesForTarget,
  graphNodes,
  graphEdges,
  subtreeDescendants,
  toggleCollapsedNode,
  updateArgumentNote,
  updateArgumentComparison,
  cleanArgumentGraph,
  visibleGraph,
} from '../src/guide/reading-graph.ts';
import { blankClaim, emptyGuide, readGuide, guideMarkdown } from '../src/guide/reading-guide.ts';
import { initialGuide } from '../src/guide/reading-guide-example.ts';
const claim = blankClaim(1);
claim.relations = ['figure', 'table'].map((id, index) => ({
  id,
  title: id,
  explanation: 'Evidence',
  origin: 'reader',
  kind: 'supports',
  source: {
    page: index + 1,
    kind: 'figure',
    position: { pageIndex: index, rects: [[1, 2, 3, 4]] },
  },
}));
assert.equal(graphEdges(claim).length, 2);
assert.equal(
  connectNodes(claim, 'source:figure', 'source:table', 'limits').connections[0].sources.length,
  2,
  'New edges inherit endpoint evidence when no explicit source is given',
);
const source = structuredClone(claim.relations[0].source);
let next = connectNodes(claim, 'source:figure', 'source:table', 'limits', [source]);
source.position.rects[0][0] = 999;
assert.equal(
  next.connections[0].sources[0].position.rects[0][0],
  1,
  'Connections snapshot source geometry',
);
assert.throws(() => connectNodes(next, 'source:figure', 'source:table', 'limits'));
assert.throws(() => connectNodes(next, 'source:figure', 'missing', 'limits'));
assert.throws(() => connectNodes(next, 'claim', 'claim', 'limits'));
next = deleteEdge(next, 'base:figure');
assert.equal(next.relations.length, 2, 'Removing an edge preserves source node');
assert.equal(next.relations[0].detached, true);
next.graphPositions = { 'source:figure': { x: 400, y: 200 } };
assert.equal(graphNodes(next).find((n) => n.id === 'source:figure').x, 400);
assert.deepEqual(
  next.relations[0].source,
  claim.relations[0].source,
  'Moving does not change the source',
);
const guide = { ...emptyGuide('pdf'), claims: [next] };
assert.deepEqual(
  readGuide(JSON.stringify(guide), 'pdf', 2),
  guide,
  'Graph layout, detached edges, and sources survive reload',
);
assert.throws(() =>
  readGuide(
    JSON.stringify({
      ...guide,
      claims: [{ ...next, connections: [{ ...next.connections[0], to: 'absent' }] }],
    }),
    'pdf',
    2,
  ),
);
next = deleteNode(next, 'source:figure');
assert.equal(next.connections.length, 0);
assert.equal(next.graphPositions['source:figure'], undefined);
assert.equal(next.relations.length, 1);
assert.throws(() => deleteNode(next, 'claim'));
console.log(
  'Reading graph: editable edges, source snapshots, node removal, layout and reload validation passed.',
);

const sha = 'bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697';
let shared = initialGuide(sha, 15);
const parallel = () => shared.claims.find((c) => c.id === 'parallelism');
const noteId = 'note:legacy-premises';
const comparisonId = 'comparison:sequential-operations';
assert.equal(graphNodes(parallel(), shared).length, 9);
assert.equal(graphEdges(parallel(), shared).length, 8);
assert.deepEqual(
  graphEdges(parallel(), shared)
    .filter((e) => e.id.startsWith('argument:'))
    .map((e) => e.kind),
  ['premise', 'limits', 'tests', 'compares', 'compares'],
);
const translated = graphNodes(
  shared.claims.find((c) => c.id === 'translation'),
  shared,
);
assert(translated.some((n) => n.id === 'note:legacy-alternatives'));
assert(!translated.some((n) => n.id === noteId), 'Materials only appear under their owning claim');
shared = updateArgumentNote(shared, 'legacy-premises', {
  text: 'A shared edited premise',
  kind: 'boundaries',
});
assert.equal(
  graphNodes(parallel(), shared).find((n) => n.id === noteId).body,
  'A shared edited premise',
);
const premiseEdge = graphEdges(parallel(), shared).find((e) => e.from === noteId);
assert.equal(premiseEdge.kind, 'limits');
assert.equal(premiseEdge.explanation, 'A shared edited premise');
assert.deepEqual(premiseEdge.sources, shared.sources['argument-note:legacy-premises']);
shared = updateArgumentComparison(shared, 'sequential-operations', {
  dimension: 'Edited comparison',
  baseline: 'Shared baseline',
  judgement: 'Shared judgement',
});
assert.match(
  graphNodes(parallel(), shared).find((n) => n.id === comparisonId).body,
  /Shared baseline/,
);
assert.equal(
  graphEdges(parallel(), shared).find((e) => e.from === comparisonId).explanation,
  'Shared judgement',
);
assert.throws(() => connectNodes(parallel(), noteId, 'claim', 'limits', [], shared), /已有同类型/);
const linked = connectNodes(parallel(), noteId, comparisonId, 'tests', [], shared);
linked.graphPositions = { [noteId]: { x: 100, y: 200 }, [comparisonId]: { x: 300, y: 400 } };
shared = { ...shared, claims: shared.claims.map((c) => (c.id === linked.id ? linked : c)) };
assert.deepEqual(
  readGuide(JSON.stringify(shared), sha, 15),
  shared,
  'Shared node positions and custom links survive reload',
);
const markdown = guideMarkdown('Demo', shared)
  .split('## 2. Relations')[1]
  .split('## 3. Details')[0];
assert.match(markdown, /A shared edited premise/);
assert.match(markdown, /Edited comparison/);
assert.match(markdown, /Shared judgement/);
assert(!markdown.includes(noteId), 'Exports resolve shared node identifiers to readable titles');
const original = structuredClone(shared);
shared = updateArgumentNote(shared, 'legacy-premises', { claimId: undefined });
assert(!graphNodes(parallel(), shared).some((n) => n.id === noteId));
assert.equal(parallel().connections.length, 0, 'Unassigning a note cleans custom edges');
assert.equal(parallel().graphPositions[noteId], undefined);
assert.deepEqual(
  shared.sources['argument-note:legacy-premises'],
  original.sources['argument-note:legacy-premises'],
  'Unassignment preserves source snapshots',
);
assert.equal(
  shared.argumentNotes.find((n) => n.id === 'legacy-premises').text,
  'A shared edited premise',
);
assert.doesNotThrow(() => readGuide(JSON.stringify(shared), sha, 15));
shared = original;
assert.equal(
  graphNodes(parallel(), shared).find((n) => n.id === noteId).x,
  100,
  'Undo snapshots restore shared node geometry',
);
shared = cleanArgumentGraph({
  ...shared,
  frameworkComparisons: shared.frameworkComparisons.filter((c) => c.id !== 'sequential-operations'),
});
assert.equal(
  parallel().connections.length,
  0,
  'Deleting a comparison from Framework cleans graph references',
);
assert.equal(parallel().graphPositions[comparisonId], undefined);
const foreign = structuredClone(shared);
foreign.claims.find((c) => c.id === 'parallelism').graphPositions['note:legacy-alternatives'] = {
  x: 20,
  y: 20,
};
assert.throws(
  () => readGuide(JSON.stringify(foreign), sha, 15),
  'Cross-claim graph references are rejected',
);
shared = {
  ...shared,
  argumentNotes: [
    ...shared.argumentNotes,
    {
      id: 'unsourced',
      claimId: 'parallelism',
      kind: 'reason',
      text: 'Reader reasoning',
      attribution: 'inference',
    },
  ],
  sources: { ...shared.sources, ['claim:parallelism:statement']: [] },
};
const unsourced = graphNodes(parallel(), shared).find((n) => n.id === 'note:unsourced');
assert.deepEqual(unsourced.sources, []);
assert.equal(unsourced.source, undefined, 'Unsourced arguments never invent page anchors');
assert.equal(
  graphNodes(parallel(), shared).find((n) => n.id === 'claim').source,
  undefined,
  'Explicit source removal does not revive a fallback',
);
assert.deepEqual(
  connectNodes(parallel(), 'note:unsourced', 'claim', 'tests', [], shared).connections.at(-1)
    .sources,
  [],
);
assert.doesNotThrow(() => readGuide(JSON.stringify(shared), sha, 15));
console.log(
  'Shared arguments: ownership, two-way edits, semantic edges, source snapshots, export, reload and orphan cleanup passed.',
);

// Dragging preserves all pages and anchors, appends to existing evidence, and keeps the layout fixed.
const dropBase = initialGuide(sha, 15);
const dropClaim = dropBase.claims.find((c) => c.id === 'parallelism');
const dragged = [
  {
    page: 8,
    kind: 'text',
    origin: 'selection',
    quote: 'A new source',
    position: { pageIndex: 7, rects: [[1, 2, 30, 40]] },
  },
  {
    page: 9,
    kind: 'text',
    origin: 'selection',
    quote: 'Continued source',
    position: { pageIndex: 8, rects: [[2, 4, 40, 50]] },
  },
];
const dropped = dropGraphSources(dropBase, 'parallelism', dragged, {
  position: { x: 900, y: 450 },
});
const nextDropClaim = dropped.guide.claims.find((c) => c.id === 'parallelism');
assert.equal(nextDropClaim.relations.length, dropClaim.relations.length + 1);
assert(
  nextDropClaim.relations.at(-1).detached,
  'A blank canvas drop does not invent a semantic relation',
);
assert.deepEqual(nextDropClaim.graphPositions[dropped.nodeId], { x: 900, y: 450 });
for (const old of graphNodes(dropClaim, dropBase))
  assert.deepEqual(nextDropClaim.graphPositions[old.id], { x: old.x, y: old.y });
assert.equal(
  graphNodes(nextDropClaim, dropped.guide).find((n) => n.id === dropped.nodeId).sources.length,
  2,
);
dragged[0].position.rects[0][0] = 999;
assert.equal(
  graphNodes(nextDropClaim, dropped.guide).find((n) => n.id === dropped.nodeId).sources[0].position
    .rects[0][0],
  1,
  'Drag data is snapshotted',
);
const incoming = graphNodes(nextDropClaim, dropped.guide).find(
  (n) => n.id === dropped.nodeId,
).sources;
for (const nodeId of [
  'claim',
  'source:complexity-table',
  'note:legacy-premises',
  'comparison:sequential-operations',
]) {
  // Resolve the original source ID from the actual guide rather than depending on its display title.
  const targetId = nodeId.startsWith('source:') ? `source:${dropClaim.relations[0].id}` : nodeId;
  const added = dropGraphSources(dropBase, 'parallelism', incoming, { nodeId: targetId });
  const again = dropGraphSources(added.guide, 'parallelism', incoming, { nodeId: targetId });
  const sourcesOf = (g) =>
    graphNodes(
      g.claims.find((c) => c.id === 'parallelism'),
      g,
    ).find((n) => n.id === targetId).sources;
  assert.equal(sourcesOf(added.guide).length, sourcesOf(dropBase).length + 2);
  assert.deepEqual(
    sourcesOf(again.guide),
    sourcesOf(added.guide),
    'Repeated drops deduplicate evidence',
  );
  assert.doesNotThrow(() => readGuide(JSON.stringify(added.guide), sha, 15));
  assert.equal(
    added.guide.claims.find((c) => c.id === 'parallelism').relations.length,
    dropClaim.relations.length,
  );
  assert(guideMarkdown('Paper', added.guide).includes('A new source'));
}
assert.doesNotThrow(() => readGuide(JSON.stringify(dropped.guide), sha, 15));
assert.throws(() =>
  dropGraphSources(dropBase, 'translation', incoming, { nodeId: 'note:legacy-premises' }),
);
assert.throws(() => dropGraphSources(dropBase, 'parallelism', [], { position: { x: 0, y: 0 } }));
assert.throws(() =>
  dropGraphSources(dropBase, 'parallelism', incoming, { position: { x: NaN, y: 0 } }),
);
console.log(
  'Source drops: blank canvas placement, stable layout, multi-page snapshots, all node types, deduplication, export and reload passed.',
);

// M1.3: Graph subtree collapse, expand-for-target, persistence validation, and stale cleanup
{
  let treeClaim = blankClaim(1);
  treeClaim.relations = ['parent', 'child', 'sibling'].map((id, idx) => ({
    id,
    title: id,
    explanation: 'Evidence',
    origin: 'reader',
    kind: 'supports',
    detached: id === 'child',
    source: { page: idx + 1, position: { pageIndex: idx, rects: [[1, 2, 10, 20]] } },
  }));
  treeClaim = connectNodes(treeClaim, 'source:child', 'source:parent', 'illustrates');

  const allNodes = graphNodes(treeClaim);
  const allEdges = graphEdges(treeClaim);
  assert.deepEqual(
    [...subtreeDescendants(allNodes, allEdges, 'source:parent')],
    ['source:child'],
    'Collapsing parent hides only its strict downstream subtree',
  );
  assert.equal(subtreeDescendants(allNodes, allEdges, 'source:sibling').size, 0);

  // Toggle collapse on parent hides child while keeping sibling and claim visible
  const collapsedParent = toggleCollapsedNode(treeClaim, 'source:parent');
  const viewAfterParent = visibleGraph(collapsedParent);
  assert.equal(viewAfterParent.totalHidden, 1);
  assert.equal(viewAfterParent.hiddenByNode.get('source:parent'), 1);
  assert.ok(!viewAfterParent.nodes.some((n) => n.id === 'source:child'));
  assert.ok(viewAfterParent.nodes.some((n) => n.id === 'source:sibling'));

  // Reload validation accepts valid collapsedNodes and rejects unknown IDs
  const collapsedGuide = { ...emptyGuide('pdf'), claims: [collapsedParent] };
  assert.deepEqual(readGuide(JSON.stringify(collapsedGuide), 'pdf', 3), collapsedGuide);
  assert.throws(() =>
    readGuide(
      JSON.stringify({
        ...collapsedGuide,
        claims: [{ ...collapsedParent, collapsedNodes: ['source:nonexistent'] }],
      }),
      'pdf',
      3,
    ),
  );

  // Expanding for a hidden target restores visibility automatically
  const autoExpanded = expandNodesForTarget(collapsedParent, {}, 'source:child');
  assert.equal(autoExpanded.collapsedNodes, undefined);

  // Collapsing claim hides all satellite nodes
  const collapsedAll = toggleCollapsedNode(treeClaim, 'claim');
  assert.equal(visibleGraph(collapsedAll).nodes.length, 1);
  assert.equal(visibleGraph(collapsedAll).totalHidden, 3);

  // Deleting a collapsed node cleans up collapsedNodes
  const afterDelete = deleteNode(collapsedParent, 'source:parent');
  assert.equal(afterDelete.collapsedNodes, undefined);
}
console.log(
  'Graph subtree collapse: descendant detection, toggle, auto-expand, reload validation and cleanup passed.',
);
