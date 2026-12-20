import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';

// custom-fields.ts announces schema changes on `window` and keeps the view in localStorage.
globalThis.window = new EventTarget();
const store = new Map();
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: (key) => store.delete(key),
  },
});

const {
  CUSTOM_FIELDS_CHANGED,
  FALLBACK_FIELDS,
  FIELDS_VIEW_KEY,
  NONE_GROUP,
  PACK_CLIPBOARD_LIMIT,
  deleteAlias,
  displayValue,
  facetValues,
  fieldLabel,
  fieldSections,
  fieldValue,
  fitsClipboard,
  flattenGroups,
  groupPapers,
  groupableDimensions,
  importPack,
  isCleanPaperTag,
  isFilterable,
  loadFieldsView,
  matchesFieldFilters,
  movePositions,
  packDiffSummary,
  paperFieldSearchText,
  rowBudgetExceeded,
  rowFieldDisplays,
  rulesFileChange,
  saveField,
  savePaperFields,
  saveFieldsView,
} = await import('../src/library/custom-fields.ts');
const { sortLibraryPapers, toggleRowSelection } = await import('../src/library/library-state.ts');

// Review fixes run one by one so a red run lists every failing finding, not just the first.
const failures = [];
function finding(id, check) {
  try {
    check();
  } catch (error) {
    failures.push(id);
    console.error(`FAIL ${id}: ${error.message.split('\n')[0]}`);
  }
}

const opt = (key, label, order, tone = 'neutral') => ({ key, label, order, tone });
const field = (key, extra) => ({
  key,
  label: key,
  group_key: null,
  value_type: 'single_select',
  allow_custom_values: false,
  options: [],
  display_mode: 'detail_only',
  sortable: false,
  filterable: true,
  rule_mode: 'manual',
  source_field: 'venue',
  is_system: false,
  position: 0,
  archived: false,
  rule_count: 0,
  value_count: 0,
  ...extra,
});
const tags = field('tags', {
  label: 'tags-label-from-server',
  value_type: 'multi_select',
  allow_custom_values: true,
  display_mode: 'row_badge',
  is_system: true,
});
// Option array order differs from `order` on purpose: 一区 sorts first.
const zone = field('zone', {
  label: '中科院分区',
  options: [opt('q2', '二区', 2, 'warn'), opt('q1', '一区', 1, 'ok')],
  display_mode: 'row_meta',
  sortable: true,
  rule_mode: 'lookup_with_override',
});
const method = field('method', {
  label: '方法',
  value_type: 'multi_select',
  options: [opt('cnn', 'CNN', 0, 'info'), opt('rnn', 'RNN', 1)],
  display_mode: 'row_badge',
});
const note = field('note', { label: '备注', value_type: 'text' });
const impact = field('impact', { label: '影响因子', value_type: 'number', sortable: true });
const old = field('old', {
  label: '旧字段',
  options: [opt('a', 'A', 0)],
  display_mode: 'row_meta',
  archived: true,
});
const fields = [tags, zone, method, note, impact, old];

const paper = (id, extra = {}) => ({
  id,
  title: id,
  filename: `${id}.pdf`,
  year: null,
  state: 'ready',
  page_count: 1,
  sha256: id,
  created_at: 0,
  ...extra,
});
const manual = (value) => ({ value, source: 'manual' });
const rule = (value) => ({ value, source: 'rule', matched_by: 'issn' });
const withFields = (id, values, extra = {}) =>
  paper(id, { custom_fields: Object.fromEntries(Object.entries(values)), ...extra });

// --- labels and values -----------------------------------------------------------------------
assert.equal(
  fieldLabel(tags),
  '文献标签',
  'the system field is named by the interface, not the data',
);
assert.equal(fieldLabel(zone), '中科院分区');

const ranked = withFields('ranked', {
  zone: rule('q1'),
  tags: manual(['深度学习', 'todo']),
  old: manual('a'),
});
assert.equal(fieldValue(ranked, 'zone'), 'q1');
assert.equal(fieldValue(ranked, 'missing'), null);
assert.equal(
  fieldValue(withFields('cleared', { zone: { value: null, source: 'manual_clear' } }), 'zone'),
  null,
);
assert.deepEqual(fieldValue(paper('legacy', { tags: ['a'] }), 'tags'), ['a'], 'tags fall back');
assert.equal(fieldValue(paper('bare'), 'tags'), null);

assert.equal(displayValue(zone, 'q1'), '一区');
assert.equal(displayValue(zone, 'qx'), 'qx', 'a removed option shows its key');
assert.equal(displayValue(zone, null), '');
assert.equal(displayValue(method, ['cnn', 'rnn']), 'CNN、RNN');
assert.equal(displayValue(method, []), '');
assert.equal(displayValue(tags, ['a', 'b']), 'a、b');
assert.equal(displayValue(impact, 3.5), '3.5');
assert.equal(displayValue(impact, 0), '0', 'zero is a value');
assert.equal(displayValue(note, 'hello <b>'), 'hello <b>');

const searchText = paperFieldSearchText(ranked, fields);
assert.ok(searchText.includes('一区'), 'searching 一区 finds the paper');
assert.ok(searchText.includes('深度学习'));
assert.ok(!searchText.includes('A'), 'archived fields are not searched');
assert.equal(paperFieldSearchText(paper('bare'), fields), '');

// --- row displays ----------------------------------------------------------------------------
assert.equal(isCleanPaperTag('ml'), true);
assert.equal(isCleanPaperTag('todo'), false);
assert.equal(isCleanPaperTag('  '), false);
const rowPaper = withFields('row', {
  zone: rule('q1'),
  method: manual(['cnn']),
  tags: manual(['ml', 'todo', 'Zotero import']),
  note: manual('only in detail'),
  old: manual('a'),
});
assert.deepEqual(rowFieldDisplays(rowPaper, fields), {
  meta: ['一区'],
  badges: [
    { key: 'tags:ml', label: '#ml', tone: 'info', title: '#ml' },
    { key: 'method:cnn', label: 'CNN', tone: 'info', title: '方法：CNN' },
  ],
});
assert.deepEqual(rowFieldDisplays(rowPaper, fields, 'zone').meta, [], 'group-by field is skipped');
assert.deepEqual(
  rowFieldDisplays(rowPaper, fields, 'method').badges.map((badge) => badge.label),
  ['#ml'],
);
assert.deepEqual(
  rowFieldDisplays(paper('legacy', { tags: ['x'] }), fields).badges.map((badge) => badge.label),
  ['#x'],
  'compat tags show as badges before the server projects them',
);
assert.deepEqual(rowFieldDisplays(paper('bare'), fields), { meta: [], badges: [] });

// --- grouping --------------------------------------------------------------------------------
assert.deepEqual(groupableDimensions(fields), [
  { id: 'year', label: '年份' },
  { id: 'venue', label: '期刊' },
  { id: 'verdict', label: '判定' },
  { id: 'field:zone', label: '中科院分区' },
]);

const ids = (groups) => groups.map((group) => [group.key, group.papers.map((item) => item.id)]);
assert.equal(NONE_GROUP, '__none__');

const byYear = groupPapers(
  [
    paper('y1', { year: '2021' }),
    paper('y2', { year: '2023' }),
    paper('y3', { year: null }),
    paper('y4', { year: '2023-05' }),
  ],
  'year',
  fields,
  [],
);
assert.deepEqual(ids(byYear), [
  ['2023', ['y2', 'y4']],
  ['2021', ['y1']],
  ['__none__', ['y3']],
]);
assert.equal(byYear.at(-1).label, '未设置 / 未匹配');

const byVenue = groupPapers(
  [
    paper('v1', { venue: 'Alpha' }),
    paper('v2', { venue: 'Beta' }),
    paper('v3', { venue: ' beta ' }),
    paper('v4', { venue: 'Gamma' }),
  ],
  'venue',
  fields,
  [],
);
assert.deepEqual(
  ids(byVenue).map(([, list]) => list),
  [['v2', 'v3'], ['v1'], ['v4']],
);
assert.deepEqual(
  byVenue.map((group) => group.label),
  ['beta', 'Alpha', 'Gamma'],
  'count desc, then name; a tie between spellings goes to the first in locale order',
);

const grades = [
  { key: 'keep', seal: '存', label: '可信', negative: false, reference_only: false },
  { key: 'bad', seal: '疑', label: '存疑', negative: true, reference_only: false },
];
const critique = (grade) => ({ verdict: grade.key, grade, reason: '', problem_count: 0 });
const byVerdict = groupPapers(
  [
    paper('c1', { critique: critique(grades[1]) }),
    paper('c2', { critique: null }),
    paper('c3', { critique: critique(grades[0]) }),
  ],
  'verdict',
  fields,
  grades,
);
assert.deepEqual(ids(byVerdict), [
  ['keep', ['c3']],
  ['bad', ['c1']],
  ['__none__', ['c2']],
]);
assert.equal(byVerdict[0].label, '可信');

const byZone = groupPapers(
  [
    withFields('z1', { zone: rule('q2') }),
    withFields('z2', { zone: manual('q1') }),
    withFields('z3', {}),
    withFields('z4', { zone: rule('q1') }),
    withFields('z5', { zone: manual('q9') }),
  ],
  'field:zone',
  fields,
  [],
);
assert.deepEqual(ids(byZone), [
  ['q1', ['z2', 'z4']],
  ['q2', ['z1']],
  ['q9', ['z5']],
  ['__none__', ['z3']],
]);
assert.deepEqual(
  byZone.map((group) => group.label),
  ['一区', '二区', 'q9', '未设置 / 未匹配'],
);
const allSet = groupPapers([withFields('z1', { zone: rule('q1') })], 'field:zone', fields, []);
assert.deepEqual(ids(allSet), [['q1', ['z1']]], 'no empty 未设置 group');
// Attachments travel with their parent in the caller; the grouping never pulls them in.
const parentOnly = [withFields('p', { zone: rule('q2') })];
const child = withFields('child', { zone: rule('q1'), parent_paper_id: 'p' });
assert.deepEqual(ids(groupPapers(parentOnly, 'field:zone', fields, [])), [['q2', ['p']]]);
assert.ok(!groupPapers(parentOnly, 'field:zone', fields, [])[0].papers.includes(child));

// --- filters ---------------------------------------------------------------------------------
const q1 = withFields('q1', {
  zone: rule('q1'),
  method: manual(['rnn']),
  note: manual('x'),
  impact: manual(0),
});
const q2 = withFields('q2', { zone: rule('q2'), method: manual(['cnn']) });
const unset = withFields('unset', {});
assert.equal(matchesFieldFilters(q1, {}, fields), true);
assert.equal(matchesFieldFilters(q1, { zone: ['q1'] }, fields), true);
assert.equal(matchesFieldFilters(q2, { zone: ['q1'] }, fields), false);
assert.equal(matchesFieldFilters(unset, { zone: ['q1'] }, fields), false);
assert.equal(matchesFieldFilters(q2, { zone: ['q1', 'q2'] }, fields), true, 'OR within a field');
assert.equal(matchesFieldFilters(unset, { zone: ['__none__'] }, fields), true);
assert.equal(matchesFieldFilters(q1, { zone: ['__none__'] }, fields), false);
assert.equal(
  matchesFieldFilters(q2, { zone: ['q2'], method: ['rnn'] }, fields),
  false,
  'AND across fields',
);
assert.equal(matchesFieldFilters(q1, { zone: ['q1'], method: ['rnn'] }, fields), true);
assert.equal(matchesFieldFilters(q1, { method: ['cnn', 'rnn'] }, fields), true, 'multi any');
assert.equal(matchesFieldFilters(q1, { note: ['__has__'] }, fields), true);
assert.equal(matchesFieldFilters(q2, { note: ['__has__'] }, fields), false);
assert.equal(matchesFieldFilters(q1, { impact: ['__none__'] }, fields), false, '0 is set');
assert.equal(matchesFieldFilters(q2, { impact: ['__none__'] }, fields), true);
assert.equal(matchesFieldFilters(q2, { gone: ['x'] }, fields), true, 'unknown field ignored');
assert.equal(matchesFieldFilters(q2, { old: ['a'] }, fields), true, 'archived field ignored');
assert.equal(matchesFieldFilters(q2, { zone: [] }, fields), true, 'empty selection ignored');
assert.equal(
  matchesFieldFilters(q2, { zone: ['q1'] }, [{ ...zone, filterable: false }]),
  true,
  'unfilterable field ignored',
);
assert.equal(
  matchesFieldFilters(paper('legacy', { tags: ['a'] }), { tags: ['a'] }, fields),
  true,
  'compat tags filter',
);

const facetPapers = [q1, q2, unset, withFields('q1b', { zone: manual('q1') })];
assert.deepEqual(facetValues(zone, facetPapers), [
  { key: 'q1', label: '一区', count: 2 },
  { key: 'q2', label: '二区', count: 1 },
  { key: '__none__', label: '未设置 / 未匹配', count: 1 },
]);
assert.deepEqual(facetValues(note, facetPapers), [
  { key: '__has__', label: '已填写', count: 1 },
  { key: '__none__', label: '未设置 / 未匹配', count: 3 },
]);
const tagPapers = [
  withFields('t1', { tags: manual(['b', 'a']) }),
  withFields('t2', { tags: manual(['b']) }),
  withFields('t3', {
    tags: manual(Array.from({ length: 60 }, (_, i) => `t${String(i).padStart(2, '0')}`)),
  }),
  withFields('t4', {}),
];
const tagFacets = facetValues(tags, tagPapers);
assert.deepEqual(tagFacets.slice(0, 3), [
  { key: 'b', label: 'b', count: 2 },
  { key: 'a', label: 'a', count: 1 },
  { key: 't00', label: 't00', count: 1 },
]);
assert.equal(tagFacets.length, 51, 'open vocab: top 50 values plus 未设置');
assert.deepEqual(tagFacets.at(-1), { key: '__none__', label: '未设置 / 未匹配', count: 1 });

// --- sorting ---------------------------------------------------------------------------------
const sortable = [
  withFields('s1', { zone: rule('q2'), impact: manual(3) }, { created_at: 5 }),
  withFields('s2', {}, { created_at: 9 }),
  withFields('s3', { zone: rule('q1'), impact: manual(9) }, { created_at: 1 }),
  withFields('s4', { zone: manual('q1'), impact: manual(0) }, { created_at: 3 }),
];
const order = (list) => list.map((item) => item.id);
assert.deepEqual(
  order(sortLibraryPapers(sortable, 'field:zone', undefined, fields)),
  ['s4', 's3', 's1', 's2'],
  'option order, then created_at desc, unset last',
);
assert.deepEqual(
  order(sortLibraryPapers(sortable, 'field:impact', undefined, fields)),
  ['s3', 's1', 's4', 's2'],
  'number desc, unset last',
);
assert.deepEqual(
  order(sortLibraryPapers(sortable, 'field:gone', undefined, fields)),
  ['s2', 's1', 's4', 's3'],
  'unknown field falls back to created_at desc',
);
assert.deepEqual(order(sortLibraryPapers(sortable, 'field:zone')), ['s2', 's1', 's4', 's3']);

// --- row budget, pack diff -------------------------------------------------------------------
const budget = [tags, zone, note];
assert.equal(rowBudgetExceeded(budget, 'note', 'row_meta'), true);
assert.equal(rowBudgetExceeded(budget, 'zone', 'row_badge'), false, 'moving within the budget');
assert.equal(rowBudgetExceeded(budget, 'note', 'detail_only'), false);
assert.equal(rowBudgetExceeded(budget, '', 'row_badge'), true, 'a new field');
assert.equal(rowBudgetExceeded([tags, old], '', 'row_meta'), false, 'archived fields do not count');

assert.deepEqual(
  packDiffSummary({
    meta: { name: 'p' },
    groups: [{ op: '+' }, { op: '=' }, { op: '~' }],
    fields: [{ op: '+' }, { op: '+' }, { op: '~' }],
    aliases: { add: 3, same: 1, differ: 2, lines: [] },
    rules: [
      { add: 5, change: 1, remove: 0, conflict: true },
      { add: 2, change: 0, remove: 4, conflict: false },
    ],
    estimated_matches: {},
    errors: [],
  }),
  {
    groups: { add: 1, change: 1, same: 1 },
    fields: { add: 2, change: 1, same: 0 },
    aliases: { add: 3, same: 1, differ: 2 },
    rules: { add: 7, change: 1, remove: 4, conflicts: 1 },
  },
);
assert.equal(PACK_CLIPBOARD_LIMIT, 128 * 1024);

// --- view persistence ------------------------------------------------------------------------
assert.equal(FIELDS_VIEW_KEY, 'xuntu:library-fields-view@1');
assert.deepEqual(loadFieldsView(), { groupBy: null, filters: {}, collapsed: {} });
saveFieldsView({ groupBy: 'field:zone', filters: { zone: ['q1', '__none__'] }, collapsed: {} });
assert.deepEqual(loadFieldsView(), {
  groupBy: 'field:zone',
  filters: { zone: ['q1', '__none__'] },
  collapsed: {},
});
store.set(FIELDS_VIEW_KEY, JSON.stringify({ groupBy: 7, filters: { zone: 'q1', ok: ['a', 1] } }));
assert.deepEqual(
  loadFieldsView(),
  { groupBy: null, filters: { ok: ['a'] }, collapsed: {} },
  'bad shapes dropped',
);
store.set(FIELDS_VIEW_KEY, '{not json');
assert.deepEqual(loadFieldsView(), { groupBy: null, filters: {}, collapsed: {} });

// --- API calls (fetch stubbed; no backend) ---------------------------------------------------
const requests = [];
let events = 0;
window.addEventListener(CUSTOM_FIELDS_CHANGED, () => (events += 1));
globalThis.fetch = async (url, options) => {
  requests.push({
    url,
    method: options.method ?? 'GET',
    body: options.body && JSON.parse(options.body),
  });
  return { ok: true, status: 200, json: async () => ({ label: '标签' }) };
};
const fieldBody = {
  key: 'zone',
  label: 'Z',
  value_type: 'single_select',
  display_mode: 'row_meta',
};
await saveField(3, fieldBody, 'zone');
assert.deepEqual(requests.at(-1), {
  url: '/api/fields/zone',
  method: 'PUT',
  body: { base_version: 3, label: 'Z', display_mode: 'row_meta' },
});
await saveField(3, { label: 'N', value_type: 'number' });
assert.deepEqual(requests.at(-1), {
  url: '/api/fields',
  method: 'POST',
  body: { base_version: 3, label: 'N', value_type: 'number' },
});
assert.equal(events, 2, 'schema mutations announce themselves');
await savePaperFields('p 1', { values: { zone: null }, reset: ['tags'] });
assert.deepEqual(requests.at(-1), {
  url: '/api/papers/p%201/fields',
  method: 'PUT',
  body: { values: { zone: null }, reset: ['tags'] },
});
assert.equal(events, 2, 'value writes do not reload the schema');
await deleteAlias(4, 'Foo & Bar');
assert.equal(requests.at(-1).url, '/api/venue-aliases?alias=Foo+%26+Bar&base_version=4');
assert.equal(requests.at(-1).method, 'DELETE');
await importPack(5, { schema: 'xuntu-field-pack@1' }, { zone: 'use_incoming' });
assert.deepEqual(requests.at(-1).body, {
  base_version: 5,
  pack: { schema: 'xuntu-field-pack@1' },
  rule_resolution: { zone: 'use_incoming' },
});
assert.equal(events, 4);

// --- Management dialog helpers ----------------------------------------------------------------
const csv = 'issn,value\n1234-5678,q1';
assert.deepEqual(rulesFileChange('zones.csv', csv, 'upsert'), { mode: 'upsert', csv });
const jsonRule = { match_kind: 'issn', pattern: '1234-5678', value: 'q1' };
assert.deepEqual(rulesFileChange('Z.JSON', JSON.stringify({ rules: [jsonRule] }), 'replace'), {
  mode: 'replace',
  rules: [jsonRule],
});
assert.deepEqual(
  rulesFileChange(
    'z.json',
    `\uFEFF${JSON.stringify([{ ...jsonRule, match_key_norm: '12345678' }])}`,
    'upsert',
  ),
  { mode: 'upsert', rules: [jsonRule] },
  'a bare list with a BOM; a saved GET lookup-rules row drops the keys the PUT forbids',
);
assert.throws(() => rulesFileChange('z.json', '{"x": 1}', 'upsert'), /规则/);
assert.throws(() => rulesFileChange('z.json', 'not json', 'upsert'), /规则/);

assert.equal(fitsClipboard('a'.repeat(PACK_CLIPBOARD_LIMIT)), true);
assert.equal(fitsClipboard('a'.repeat(PACK_CLIPBOARD_LIMIT + 1)), false);
assert.equal(fitsClipboard('区'.repeat(50_000)), false, 'UTF-8 bytes count, not characters');

const rows = (...keys) => keys.map((key, position) => ({ key, position }));
assert.deepEqual(movePositions(rows('a', 'b', 'c'), 0, 1), [
  { key: 'b', position: 0 },
  { key: 'a', position: 1 },
]);
assert.deepEqual(
  movePositions(
    ['a', 'b', 'c'].map((key) => ({ key, position: 0 })),
    2,
    -1,
  ),
  [
    { key: 'c', position: 1 },
    { key: 'b', position: 2 },
  ],
  'tied positions are spread out so the move sticks',
);
assert.deepEqual(movePositions(rows('a', 'b'), 0, -1), [], 'already first');
assert.deepEqual(movePositions(rows('a', 'b'), 1, 1), [], 'already last');

// --- Review round 1 --------------------------------------------------------------------------
const metaTags = { ...tags, display_mode: 'row_meta' };
finding('FL-7', () => {
  assert.deepEqual(
    rowFieldDisplays(rowPaper, [metaTags]).meta,
    ['ml'],
    'workflow pseudo-tags stay out of the bibliography line too',
  );
  assert.deepEqual(
    rowFieldDisplays(withFields('t', { tags: manual(['todo']) }), [metaTags]).meta,
    [],
    'only pseudo-tags: nothing to show',
  );
});

finding('FL-6', () => {
  assert.deepEqual(
    FALLBACK_FIELDS.map((item) => [item.key, item.is_system, item.display_mode]),
    [['tags', true, 'row_badge']],
  );
  assert.equal(fieldLabel(FALLBACK_FIELDS[0]), '文献标签');
  assert.deepEqual(
    rowFieldDisplays(rowPaper, FALLBACK_FIELDS).badges.map((badge) => badge.label),
    ['#ml'],
    'without a schema, rows keep their tag badges',
  );
  assert.deepEqual(
    rowFieldDisplays(paper('legacy', { tags: ['海雾', 'todo'] }), FALLBACK_FIELDS).badges.map(
      (badge) => badge.label,
    ),
    ['#海雾'],
  );
});

const hiddenZone = { ...zone, key: 'hz', label: '隐藏分区', display_mode: 'hidden' };
finding('D4', () => {
  assert.deepEqual(
    groupableDimensions([zone, hiddenZone]).map((item) => item.id),
    ['year', 'venue', 'verdict', 'field:zone'],
    'a hidden field is not offered for grouping',
  );
  assert.equal(isFilterable(zone), true);
  assert.equal(isFilterable(hiddenZone), false);
  assert.equal(isFilterable({ ...zone, filterable: false }), false);
  assert.equal(isFilterable(old), false);
  assert.equal(
    matchesFieldFilters(withFields('h', { hz: rule('q2') }), { hz: ['q1'] }, [hiddenZone]),
    true,
    'a stored filter on a field hidden since is ignored',
  );
  assert.deepEqual(rowFieldDisplays(withFields('h', { hz: rule('q1') }), [hiddenZone]), {
    meta: [],
    badges: [],
  });
});

finding('E2E-2', () => {
  const tgrs = 'ieee transactions on geoscience and remote sensing';
  const tgrsLabel = 'IEEE Transactions on Geoscience and Remote Sensing';
  const keyed = (id, venue, venue_key, venue_label) => paper(id, { venue, venue_key, venue_label });
  const groups = groupPapers(
    [
      keyed(
        'k1',
        'Computers &amp; Geosciences',
        'computers and geosciences',
        'Computers &amp; Geosciences',
      ),
      keyed(
        'k2',
        'Computers & Geosciences',
        'computers and geosciences',
        'Computers & Geosciences',
      ),
      keyed('k3', 'IEEE TGRS', tgrs, tgrsLabel),
      keyed('k4', 'CVPR 2023', 'cvpr', 'CVPR 2023'),
      keyed('k5', 'CVPR 2024', 'cvpr', 'CVPR 2024'),
      keyed('k6', '', '', ''),
      keyed('k7', tgrsLabel, tgrs, tgrsLabel),
    ],
    'venue',
    fields,
    [],
  );
  assert.deepEqual(ids(groups), [
    ['computers and geosciences', ['k1', 'k2']],
    ['cvpr', ['k4', 'k5']],
    [tgrs, ['k3', 'k7']],
    ['__none__', ['k6']],
  ]);
  assert.deepEqual(
    groups.map((group) => group.label),
    ['Computers & Geosciences', 'CVPR 2023', tgrsLabel, '未设置 / 未匹配'],
    'spellings and aliases share the server key; a tie goes to the first label in locale order',
  );
});

// --- Review round 2 --------------------------------------------------------------------------
finding('R2-FE-4 / R2E-4 / E2E-2', () => {
  const keyed = (id, venue_label) =>
    paper(id, { venue: venue_label, venue_key: 'rse', venue_label });
  const list = [
    keyed('a', 'The Remote Sensing of Environment'),
    keyed('b', 'Remote Sensing of Environment'),
    keyed('c', 'Remote Sensing of Environment'),
  ];
  for (const order of [list, [...list].reverse()]) {
    assert.deepEqual(
      groupPapers(order, 'venue', fields, []).map((group) => group.label),
      ['Remote Sensing of Environment'],
      'the most common spelling names the group, whatever the sort',
    );
  }
});

finding('ACC-10 / R2-FE-2', () => {
  const secret = field('secret', { display_mode: 'hidden', options: [opt('a', '甲', 0)] });
  assert.equal(
    paperFieldSearchText(withFields('s', { secret: manual('a') }), [secret]),
    '',
    'a hidden field is not searched',
  );
});

finding('ACC-2 (collapse persists)', () => {
  store.delete(FIELDS_VIEW_KEY);
  assert.deepEqual(loadFieldsView().collapsed, {});
  const view = {
    groupBy: 'field:zone',
    filters: {},
    collapsed: { 'field:zone': ['q2'], venue: ['rse', '__none__'] },
  };
  saveFieldsView(view);
  assert.deepEqual(loadFieldsView(), view, 'collapsed groups survive a reload, per dimension');
  store.set(
    FIELDS_VIEW_KEY,
    JSON.stringify({ groupBy: 'year', collapsed: { year: ['2020', 3], venue: 'x' } }),
  );
  assert.deepEqual(loadFieldsView().collapsed, { year: ['2020'] }, 'bad shapes dropped');
  store.delete(FIELDS_VIEW_KEY);
});

finding('ACC-4 / UI-3 (fieldSections)', () => {
  const groupOf = (key, name, collapsed_default = false) => ({
    key,
    name,
    description: '',
    position: 0,
    collapsed_default,
  });
  const sections = fieldSections(
    [
      field('f1', { group_key: 'gb' }),
      field('f2'),
      field('f3', { group_key: 'ga' }),
      field('f4', { group_key: 'gone' }),
      field('f5', { group_key: 'gb' }),
    ],
    [groupOf('ga', 'A'), groupOf('gb', 'B'), groupOf('gc', 'C')],
  );
  assert.deepEqual(
    sections.map((section) => [section.group?.key ?? null, section.fields.map((f) => f.key)]),
    [
      [null, ['f2', 'f4']],
      ['ga', ['f3']],
      ['gb', ['f1', 'f5']],
    ],
    'ungrouped (or in a deleted group) first, then the groups in order; empty groups dropped',
  );
});

finding('FL-3 / E2E-4', () => {
  const grouped = groupPapers(
    [
      withFields('a', { zone: rule('q1') }),
      withFields('b', { zone: rule('q2') }),
      withFields('c', { zone: rule('q1') }),
      withFields('d', {}),
      withFields('e', { zone: rule('q2') }),
    ],
    'field:zone',
    fields,
    [],
  );
  const onScreen = (collapsedKey) =>
    flattenGroups(grouped, (group) => group.key === collapsedKey).map((item) =>
      'papers' in item ? `#${item.key}` : item.id,
    );
  assert.deepEqual(onScreen(null), ['#q1', 'a', 'c', '#q2', 'b', 'e', '#__none__', 'd']);
  assert.deepEqual(onScreen('q2'), ['#q1', 'a', 'c', '#q2', '#__none__', 'd']);
  const rowIds = (collapsedKey) => onScreen(collapsedKey).filter((id) => !id.startsWith('#'));
  // React may run a state updater only after the click handler has moved the anchor on.
  const click = (order, steps) => {
    const anchor = { current: null };
    let selected = new Set();
    for (const [id, shift] of steps) {
      const queued = [];
      toggleRowSelection(anchor, (update) => queued.push(update), order, id, shift);
      for (const update of queued) selected = update(selected);
    }
    return [...selected].sort();
  };
  assert.deepEqual(
    click(rowIds(null), [
      ['a', false],
      ['e', true],
    ]),
    ['a', 'b', 'c', 'e'],
  );
  assert.deepEqual(
    click(rowIds('q2'), [
      ['a', false],
      ['d', true],
    ]),
    ['a', 'c', 'd'],
    'a collapsed group is skipped',
  );
});

// --- S6 frontend: 1,000 papers filter + group + sort under 50 ms -----------------------------
const zones = ['q1', 'q2', 'q3', 'q4'];
const big = [
  ...fields,
  field('zone_more', {
    options: zones.map((key, i) => opt(key, key, i)),
    sortable: true,
    rule_mode: 'lookup_with_override',
  }),
  ...Array.from({ length: 4 }, (_, i) => field(`extra${i}`, { value_type: 'text' })),
];
const library = Array.from({ length: 1000 }, (_, i) =>
  withFields(
    `paper${i}`,
    {
      zone: i % 7 ? rule(i % 2 ? 'q1' : 'q2') : { value: null, source: 'manual_clear' },
      zone_more: rule(zones[i % 4]),
      method: manual(i % 3 ? ['cnn'] : ['rnn', 'cnn']),
      tags: manual([`tag${i % 40}`, 'ml']),
      impact: manual(i % 11),
      note: manual(`note ${i}`),
      ...Object.fromEntries(Array.from({ length: 4 }, (_, k) => [`extra${k}`, manual(`v${i}`)])),
    },
    { created_at: i, year: String(2000 + (i % 25)), venue: `Venue ${i % 30}` },
  ),
);
const filters = { zone: ['q1', '__none__'], method: ['cnn'], tags: ['ml'] };
const runs = [];
for (let run = 0; run < 7; run += 1) {
  const start = performance.now();
  const matched = library.filter((item) => matchesFieldFilters(item, filters, big));
  const sorted = sortLibraryPapers(matched, 'field:impact', undefined, big);
  const groups = groupPapers(sorted, 'field:zone_more', big, []);
  runs.push(performance.now() - start);
  assert.equal(
    groups.reduce((sum, group) => sum + group.papers.length, 0),
    matched.length,
  );
}
runs.sort((a, b) => a - b);
const median = runs[Math.floor(runs.length / 2)];
assert.ok(median < 50, `filter + sort + group of 1,000 papers took ${median.toFixed(1)} ms`);
assert.deepEqual(failures, [], 'review round 1 checks');

console.log(`Custom field checks passed (1,000 papers: ${median.toFixed(1)} ms median)`);
