import assert from 'node:assert/strict';
import {
  collectionOptions,
  collectionPaperIds,
  descendantIds,
  formatRelativeReadTime,
  isIncompleteMetadata,
  localMemberships,
  papersInCollection,
  sortLibraryPapers,
} from '../src/library/library-state.ts';

const collections = [
  { id: 'root', name: 'Research', parent_id: null, source: 'local', source_id: null },
  { id: 'child', name: 'Methods', parent_id: 'root', source: 'local', source_id: null },
  { id: 'sibling', name: 'Reading', parent_id: 'root', source: 'local', source_id: null },
  { id: 'zotero', name: 'Research', parent_id: null, source: 'zotero', source_id: 'source' },
];
const organization = {
  version: 1,
  collections,
  memberships: [
    { paper_id: 'paper1', collection_id: 'child' },
    { paper_id: 'paper1', collection_id: 'sibling' },
    { paper_id: 'paper2', collection_id: 'root' },
    { paper_id: 'paper1', collection_id: 'zotero' },
    { paper_id: 'paper3', collection_id: 'zotero' },
  ],
};
assert.deepEqual(
  papersInCollection(organization, 'root'),
  new Set(['paper1', 'paper2']),
  'a parent includes descendants without double-counting a paper',
);
assert.deepEqual(papersInCollection(organization, 'child'), new Set(['paper1']));
assert.deepEqual(
  papersInCollection(organization, 'zotero'),
  new Set(['paper1', 'paper3']),
  'same-name source and local collections stay independent',
);
assert.deepEqual(new Set(localMemberships(organization, 'paper1')), new Set(['child', 'sibling']));
assert.deepEqual(
  localMemberships(organization, 'paper3'),
  [],
  'Zotero membership does not count as local organization',
);
assert.deepEqual(descendantIds(collections, 'root'), new Set(['root', 'child', 'sibling']));
const child = collectionOptions(collections).find((item) => item.id === 'child');
assert.equal(child.path, 'Research / Methods');
assert.deepEqual(child.ancestors, ['root']);
assert.equal(child.depth, 1);
const moved = collections.map((item) =>
  item.id === 'child' ? { ...item, parent_id: null } : item,
);
assert.deepEqual(descendantIds(moved, 'root'), new Set(['root', 'sibling']));
assert.equal(collectionOptions(moved).find((item) => item.id === 'child').path, 'Methods');
const indexed = collectionPaperIds(organization);
for (const collection of collections) {
  assert.deepEqual(indexed.get(collection.id), papersInCollection(organization, collection.id));
}
assert.equal(
  isIncompleteMetadata({
    media_kind: 'pdf',
    author: 'Alice',
    year: '2025',
    doi: '10.1000/xyz',
  }),
  false,
);
assert.equal(
  isIncompleteMetadata({
    media_kind: 'pdf',
    author: 'Alice',
    year: '2025',
    doi: null,
    arxiv_id: null,
  }),
  true,
);
assert.equal(
  isIncompleteMetadata({
    media_kind: 'web',
    authors: ['Alice'],
    year: '2025',
  }),
  false,
);

const sampleSortPapers = [
  {
    id: 'p-old',
    title: 'Zeta Paper',
    filename: 'zeta.pdf',
    year: '2021',
    state: 'imported',
    page_count: 10,
    sha256: 'a',
    created_at: 100,
    last_opened_at: null,
  },
  {
    id: 'p-read-older',
    title: 'Alpha Paper',
    filename: 'alpha.pdf',
    year: '2024',
    state: 'imported',
    page_count: 10,
    sha256: 'b',
    created_at: 200,
    last_opened_at: 500,
  },
  {
    id: 'p-read-newest',
    title: 'Beta Paper',
    filename: 'beta.pdf',
    year: '2022',
    state: 'imported',
    page_count: 10,
    sha256: 'c',
    created_at: 150,
    last_opened_at: 900,
  },
];
assert.deepEqual(
  sortLibraryPapers(sampleSortPapers, 'recent_read').map((p) => p.id),
  ['p-read-newest', 'p-read-older', 'p-old'],
);
assert.deepEqual(
  sortLibraryPapers(sampleSortPapers, 'created_desc').map((p) => p.id),
  ['p-read-older', 'p-read-newest', 'p-old'],
);
assert.deepEqual(
  sortLibraryPapers(sampleSortPapers, 'year_desc').map((p) => p.id),
  ['p-read-older', 'p-read-newest', 'p-old'],
);
assert.deepEqual(
  sortLibraryPapers(sampleSortPapers, 'year_asc').map((p) => p.id),
  ['p-old', 'p-read-newest', 'p-read-older'],
);
assert.deepEqual(
  sortLibraryPapers(sampleSortPapers, 'title_asc').map((p) => p.id),
  ['p-read-older', 'p-read-newest', 'p-old'],
);
assert.equal(formatRelativeReadTime(null), null);
assert.equal(formatRelativeReadTime(970, 1_000_000), '刚刚读过');
assert.equal(formatRelativeReadTime(700, 1_000_000), '5 分钟前读过');

console.log('Library hierarchy, filtering and independent memberships passed');

// 「问题文献」: a negative verdict or a marked problem. 好评 is a grade and does not count.
const { hasCritique } = await import('../src/library/library-state.ts');
const judged = (critique) => hasCritique({ critique });
const graded = (negative, problem_count) =>
  judged({
    verdict: 'k',
    grade: { key: 'k', seal: '字', label: '名', negative },
    reason: '',
    problem_count,
  });
assert.equal(graded(false, 0), false);
assert.equal(graded(true, 0), true);
assert.equal(graded(false, 2), true);
assert.equal(judged({ verdict: null, grade: null, reason: '', problem_count: 1 }), true);
assert.equal(judged(null), false);

// Shift-range selection and drag payload helpers for filing batches into collections.
const { applySelectionToggle, parseDraggedPaperIds, resolveDraggedPaperIds } =
  await import('../src/library/library-state.ts');
const visible = ['p1', 'p2', 'p3', 'p4', 'p5'];
const afterFirst = applySelectionToggle(visible, new Set(), null, 'p2', false);
assert.deepEqual([...afterFirst], ['p2']);
const afterShift = applySelectionToggle(visible, afterFirst, 'p2', 'p4', true);
assert.deepEqual([...afterShift], ['p2', 'p3', 'p4']);
const afterReverseShift = applySelectionToggle(visible, afterFirst, 'p4', 'p1', true);
assert.deepEqual([...afterReverseShift], ['p2', 'p1', 'p3', 'p4']);

// FL-3: React may run the updater after the handler has moved the anchor to the clicked row.
{
  const { toggleRowSelection } = await import('../src/library/library-state.ts');
  assert.equal(typeof toggleRowSelection, 'function', 'FL-3: toggleRowSelection exists');
  const anchor = { current: null };
  let selected = new Set();
  const later = [];
  const deferred = (update) => later.push(update);
  toggleRowSelection(anchor, deferred, visible, 'p2', false);
  toggleRowSelection(anchor, deferred, visible, 'p5', true);
  for (const update of later) selected = update(selected);
  assert.deepEqual([...selected].sort(), ['p2', 'p3', 'p4', 'p5'], 'Shift+click selects the range');
  assert.equal(anchor.current, 'p5');
}

assert.deepEqual(resolveDraggedPaperIds('p3', afterShift), ['p2', 'p3', 'p4']);
assert.deepEqual(resolveDraggedPaperIds('p5', afterShift), ['p5']);
assert.deepEqual(parseDraggedPaperIds(JSON.stringify(['p1', 'p2', 'p1', '', 42])), ['p1', 'p2']);
assert.deepEqual(parseDraggedPaperIds('not-json'), []);
