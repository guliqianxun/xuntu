import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

// 管理字段 (CustomFieldsDialog and its three tabs), mounted with a tiny React stand-in over the
// real custom-fields.ts API and a stubbed fetch, so every request body is the one the server gets.
globalThis.window = new EventTarget();
const realFields = await import('../src/library/custom-fields.ts');
const realApi = await import('../src/app/api.ts');
const { serverText } = await import('../src/app/i18n.ts');

// --- React stand-in: function components render in place, hooks keep slots per instance ------
let current = null;
const react = {
  useState: (initial) => current.useState(initial),
  useRef: (initial) => current.useRef(initial),
  useMemo: (make, deps) => current.useMemo(make, deps),
  useCallback: (fn, deps) => current.useMemo(() => fn, deps),
  useEffect: (effect, deps) => current.useEffect(effect, deps),
};
const jsx = (type, props, key) => ({ type, props, key });
const sameDeps = (a, b) =>
  Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => v === b[i]);

class FakeFormData {
  constructor(form) {
    this.fields = form.fields ?? {};
  }
  get(name) {
    return name in this.fields ? this.fields[name] : null;
  }
}

function load(file, deps) {
  const source = ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const exports = {};
  runInNewContext(source, {
    exports,
    window: globalThis.window,
    Event,
    AbortController,
    URLSearchParams,
    FormData: FakeFormData,
    crypto: globalThis.crypto,
    require: (name) => {
      if (name === 'react') return react;
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name in deps) return deps[name];
      throw new Error(`Unexpected dependency ${name} in ${file}`);
    },
  });
  return exports;
}

function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
function content(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (Array.isArray(node)) return node.map(content).join('');
  if (typeof node !== 'object') return String(node);
  return content(node.props?.children);
}

function mount(component, props) {
  const instances = new Map();
  let seen;
  let effects;
  function hooksFor(id) {
    if (!instances.has(id)) instances.set(id, []);
    const slots = instances.get(id);
    let cursor = 0;
    return {
      useState(initial) {
        const index = cursor++;
        if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
        return [
          slots[index],
          (value) => {
            slots[index] = typeof value === 'function' ? value(slots[index]) : value;
          },
        ];
      },
      useRef(initial) {
        const index = cursor++;
        if (!(index in slots)) slots[index] = { current: initial };
        return slots[index];
      },
      useMemo(make, deps) {
        const index = cursor++;
        if (!(index in slots) || !sameDeps(slots[index].deps, deps))
          slots[index] = { deps, value: make() };
        return slots[index].value;
      },
      useEffect(effect, deps) {
        const index = cursor++;
        const old = slots[index];
        if (old && sameDeps(old.deps, deps)) return;
        const slot = { deps, effect: true, cleanup: undefined };
        slots[index] = slot;
        effects.push(() => {
          old?.cleanup?.();
          slot.cleanup = effect();
        });
      },
    };
  }
  function expand(node, path) {
    if (Array.isArray(node))
      return node.map((child, index) => expand(child, `${path}.${child?.key ?? index}`));
    if (node == null || typeof node !== 'object') return node;
    if (typeof node.type === 'function') {
      const id = `${path}/${node.type.name}:${node.key ?? ''}`;
      seen.add(id);
      const outer = current;
      current = hooksFor(id);
      const output = node.type(node.props);
      current = outer;
      return expand(output, id);
    }
    return { ...node, props: { ...node.props, children: expand(node.props?.children, path) } };
  }
  return {
    props,
    render() {
      seen = new Set();
      effects = [];
      const tree = expand({ type: component, props: this.props, key: null }, '');
      for (const [id, slots] of instances) {
        if (seen.has(id)) continue;
        for (const slot of slots) if (slot?.effect) slot.cleanup?.();
        instances.delete(id);
      }
      for (const run of effects) run();
      return elements(tree);
    },
  };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
/** Lets pending requests finish and effects re-run, then renders. */
async function update(screen) {
  for (let round = 0; round < 4; round += 1) {
    await settle();
    screen.render();
  }
  return screen.render();
}
const byText = (nodes, type, text) =>
  nodes.find((node) => node.type === type && content(node).trim() === text);
const byLabel = (nodes, label) => nodes.find((node) => node.props?.['aria-label'] === label);
const primaries = (nodes) =>
  nodes.filter((node) => node.type === 'button' && /\bprimary\b/.test(node.props.className ?? ''));
const detailsNamed = (nodes, name) =>
  nodes.find(
    (node) =>
      node.type === 'details' &&
      name.test(content(elements(node).find((child) => child.type === 'summary'))),
  );
const alertText = (nodes) =>
  nodes
    .filter((node) => node.props?.role === 'alert')
    .map(content)
    .join(' ');

// --- fetch stub: routes by "METHOD /path", records every request -------------------------------
let requests = [];
let routes = {};
globalThis.fetch = async (url, options = {}) => {
  const method = options.method ?? 'GET';
  const path = String(url).replace(/^\/api/, '');
  let body = options.body;
  try {
    body = JSON.parse(body);
  } catch {
    // A raw body (the share pack preview) stays text.
  }
  requests.push({ method, path, body });
  const handler = routes[`${method} ${path.split('?')[0]}`];
  const [status, json] = handler
    ? await handler(body, path)
    : [599, { detail: `no route ${path}` }];
  return { ok: status < 400, status, json: async () => json };
};
const writes = () =>
  requests.filter((item) => item.method !== 'GET' && !/preview$/.test(item.path));

// --- Components under test ----------------------------------------------------------------------
const shared = load('../src/library/custom-fields/shared.ts', {
  '../custom-fields': realFields,
  '../../app/api': realApi,
});
const ruleDiff = load('../src/library/custom-fields/RuleDiff.tsx', {
  '../../app/api': realApi,
  '../custom-fields': realFields,
  '../custom-fields.css': {},
  './shared': shared,
});
const tabDeps = {
  '../custom-fields': realFields,
  '../../app/i18n': { serverText },
  '../../ui': { Badge: 'badge' },
  './RuleDiff': ruleDiff,
  './shared': shared,
};
const { CustomFieldsDialog } = load('../src/library/CustomFieldsDialog.tsx', {
  '../app/api': realApi,
  '../ui': { SegmentedTabs: 'tabs-stub' },
  './custom-fields': realFields,
  './custom-fields/FieldsTab': load('../src/library/custom-fields/FieldsTab.tsx', tabDeps),
  './custom-fields/PackTab': load('../src/library/custom-fields/PackTab.tsx', tabDeps),
  './custom-fields/VenuesTab': load('../src/library/custom-fields/VenuesTab.tsx', tabDeps),
  './custom-fields/shared': shared,
  './LibraryDialog': { LibraryDialog: 'dialog-stub' },
  './custom-fields.css': {},
});

// --- Fixtures -------------------------------------------------------------------------------------
const field = (over) => ({
  key: 'x',
  label: 'X',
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
  ...over,
});
const options = (...labels) =>
  labels.map((label, index) => ({ key: `o${index + 1}`, label, order: index, tone: 'neutral' }));
const lookup = { rule_mode: 'lookup_with_override', group_key: 'g_rank' };
const schema = {
  version: 3,
  groups: [
    { key: 'g_rank', name: '期刊评价', description: '', position: 0, collapsed_default: false },
  ],
  fields: [
    field({
      key: 'tags',
      label: '标签',
      value_type: 'multi_select',
      allow_custom_values: true,
      is_system: true,
      display_mode: 'row_badge',
      position: 0,
    }),
    field({ key: 'cas', label: '中科院分区', options: options('一区', '二区'), ...lookup }),
    field({ key: 'jcr', label: 'JCR', options: options('Q1', 'Q2'), ...lookup }),
    field({ key: 'ccf', label: 'CCF', options: options('A', 'B'), ...lookup }),
    // tags + note fill the two-field row budget.
    field({ key: 'note', label: '备注', value_type: 'text', display_mode: 'row_meta' }),
    field({ key: 'score', label: '评分', value_type: 'number' }),
    field({ key: 'old', label: '旧字段', archived: true }),
  ].map((item, position) => ({ ...item, position })),
  alias_count: 1,
  limits: {
    max_fields: 50,
    max_groups: 15,
    max_row_fields: 2,
    max_rules: 50000,
    max_upload_bytes: 10485760,
    max_batch: 200,
  },
};
const bumped = (version) => ({ ...schema, version });

let log;
window.addEventListener(realFields.CUSTOM_FIELDS_CHANGED, () => (log.reloads += 1));
function openDialog(initialTab = 'fields') {
  requests = [];
  routes = {};
  log = { papersChanged: 0, reloads: 0 };
  const screen = mount(CustomFieldsDialog, {
    schema,
    papers: [],
    initialTab,
    onClose() {},
    onPapersChanged: () => (log.papersChanged += 1),
  });
  return { screen, log };
}
const openEditor = (screen, label) => {
  const item = screen
    .render()
    .find(
      (node) =>
        node.type === 'details' &&
        node.props.className?.includes('custom-field-item') &&
        content(elements(node).find((child) => child.type === 'summary')).startsWith(label),
    );
  item.props.onToggle({ currentTarget: { open: true } });
  return screen.render();
};
const editorOf = (nodes) => nodes.find((node) => node.props?.className === 'custom-field-editor');
const pickFile = (input, name, text) =>
  input.props.onChange({ target: { files: [{ name, text: async () => text }], value: name } });

const failures = [];
async function check(name, run) {
  try {
    await run();
    console.log(`ok   ${name}`);
  } catch (failure) {
    failures.push(name);
    console.log(`FAIL ${name}\n     ${String(failure?.message ?? failure).split('\n')[0]}`);
  }
}

// --- 字段与分组 ---------------------------------------------------------------------------------
await check('A7 a 409 reloads the schema and shows the server message', async () => {
  const { screen, log } = openDialog();
  routes['PUT /field-groups/g_rank'] = () => [409, { detail: '字段设置已在别处修改，请重试' }];
  const input = byLabel(screen.render(), '分组「期刊评价」的名称');
  const typed = { value: '期刊等级' };
  input.props.onBlur({ currentTarget: typed });
  const nodes = await update(screen);
  assert.deepEqual(requests.at(-1).body, {
    base_version: 3,
    name: '期刊等级',
    description: '',
    position: 0,
    collapsed_default: false,
  });
  assert.equal(log.reloads, 1, 'a 409 asks useCustomFieldSchema to reload');
  assert.match(alertText(nodes), /字段设置已在别处修改，请重试/);
  assert.equal(typed.value, '期刊评价', 'the input goes back to the saved name');
});

await check('ACC-9 fields move up and down within their group', async () => {
  const { screen } = openDialog();
  routes['PUT /fields/jcr'] = (body) => [200, bumped(body.base_version + 1)];
  routes['PUT /fields/cas'] = (body) => [200, bumped(body.base_version + 1)];
  const nodes = screen.render();
  assert.equal(byLabel(nodes, '上移字段「中科院分区」').props.disabled, true, 'first in its group');
  assert.equal(byLabel(nodes, '下移字段「CCF」').props.disabled, true, 'last in its group');
  assert.equal(byLabel(nodes, '下移字段「文献标签」').props.disabled, false);
  byLabel(nodes, '下移字段「中科院分区」').props.onClick();
  await update(screen);
  assert.deepEqual(
    writes().map((item) => [item.path, item.body.base_version, item.body.position]),
    [
      ['/fields/jcr', 3, 1],
      ['/fields/cas', 4, 2],
    ],
    'the two fields swap positions, each save on the version the last one returned',
  );
});

await check('UI-6 repeated controls name their group or option', async () => {
  const { screen } = openDialog();
  let nodes = screen.render();
  for (const label of [
    '分组「期刊评价」的名称',
    '默认折叠分组「期刊评价」',
    '删除分组「期刊评价」',
  ])
    assert.ok(byLabel(nodes, label), label);
  nodes = openEditor(screen, '中科院分区');
  for (const label of [
    '选项「一区」的名称',
    '选项「一区」的颜色',
    '上移选项「一区」',
    '下移选项「二区」',
  ])
    assert.ok(byLabel(nodes, label), label);
});

await check('R2E-6 an option without a name is called by its place', async () => {
  const { screen } = openDialog();
  let nodes = screen.render();
  const fresh = nodes.find(
    (node) => node.type === 'details' && node.props.className?.includes('is-new'),
  );
  fresh.props.onToggle({ currentTarget: { open: true } });
  for (let i = 0; i < 2; i += 1) byText(screen.render(), 'button', '＋ 添加选项').props.onClick();
  nodes = screen.render();
  for (const label of [
    '选项 1 的名称',
    '选项 2 的名称',
    '选项 2 的颜色',
    '上移选项 2',
    '下移选项 1',
    '删除选项 1',
    '删除选项 2',
  ])
    assert.ok(byLabel(nodes, label), label);
  assert.ok(!nodes.some((node) => /「」/.test(node.props?.['aria-label'] ?? '')), 'no empty 「」');
});

await check('D4 / R2-FE-3 the display modes explain what hidden means', async () => {
  const { screen } = openDialog();
  let nodes = openEditor(screen, '评分');
  const select = elements(editorOf(nodes)).find(
    (node) => node.type === 'select' && node.props.value === 'detail_only',
  );
  const labels = elements(select)
    .filter((node) => node.type === 'option')
    .map((node) => content(node));
  assert.ok(labels.includes('隐藏'), `a short label that fits the select: ${labels.join(' | ')}`);
  assert.ok(labels.includes('仅在详情中显示'));
  const hint = (list) =>
    elements(editorOf(list)).find((node) => content(node) === '不出现在列表、筛选、分组与排序中');
  assert.equal(hint(nodes), undefined, 'the explanation only shows for hidden');
  select.props.onChange({ target: { value: 'hidden' } });
  nodes = screen.render();
  assert.equal(hint(nodes)?.type, 'small', 'an aux hint under the select');
});

await check('UI-2 the row-budget hint names 「文献标签」', async () => {
  const { screen } = openDialog();
  let nodes = openEditor(screen, '评分');
  elements(editorOf(nodes))
    .find((node) => node.type === 'select' && node.props.value === 'detail_only')
    .props.onChange({ target: { value: 'row_badge' } });
  nodes = screen.render();
  const hint = content(nodes.find((node) => node.props?.className === 'custom-fields-warn'));
  assert.match(hint, /「文献标签」/);
  assert.equal(primaries(elements(editorOf(nodes)))[0].props.disabled, true);
});

await check('round 2: saving the system field names it 「文献标签」', async () => {
  const { screen } = openDialog();
  routes['PUT /fields/tags'] = (body) => [200, bumped(body.base_version + 1)];
  editorOf(openEditor(screen, '文献标签')).props.onSubmit({ preventDefault() {} });
  const status = (await update(screen))
    .filter((node) => node.props?.role === 'status')
    .map(content)
    .join(' ');
  assert.match(status, /已保存字段「文献标签」/);
});

await check('FL-8 an archived field may take a row mode while the budget is full', async () => {
  const { screen } = openDialog();
  let nodes = openEditor(screen, '旧字段');
  elements(editorOf(nodes))
    .find((node) => node.type === 'select' && node.props.value === 'detail_only')
    .props.onChange({ target: { value: 'row_badge' } });
  nodes = screen.render();
  assert.equal(
    nodes.find((node) => node.props?.className === 'custom-fields-warn'),
    undefined,
    'no budget warning',
  );
  assert.equal(primaries(elements(editorOf(nodes)))[0].props.disabled, false);
});

// --- 期刊关联与未匹配归并 ------------------------------------------------------------------------
const currentPreview = {
  total_papers: 9,
  matched: 4,
  changed: 0,
  unchanged: 4,
  manual_skipped: 0,
  unmatched: [
    { venue: 'Remote Sens. Environ.', count: 3, issn: ['0034425X'] },
    { venue: '', count: 2, issn: ['12345679', '0034425X'] },
  ],
  invalid: [],
  rule_count: 2,
};
const rules = [
  { match_kind: 'issn', match_key_norm: '0034425X', pattern: '0034-425x', value: 'o1' },
  { match_kind: 'venue_norm', match_key_norm: 'cvpr', pattern: 'CVPR', value: 'o2' },
];
function venueRoutes() {
  routes['POST /fields/cas/lookup-rules/preview'] = (body) => [
    200,
    body.csv
      ? { ...currentPreview, matched: body.mode === 'replace' ? 1 : 6, changed: 2 }
      : currentPreview,
  ];
  routes['GET /fields/cas/lookup-rules'] = () => [200, { field_key: 'cas', rules, count: 2 }];
  routes['PUT /fields/cas/lookup-rules'] = (body) => [
    200,
    { count: 2, version: body.base_version + 1 },
  ];
  routes['GET /venue-aliases'] = () => [
    200,
    {
      aliases: [
        {
          alias_norm: 'rse',
          canonical_venue: 'Remote Sensing of Environment',
          issn: '0034425X',
          source: 'manual',
          updated_at: 1,
        },
      ],
    },
  ];
}
const unmatchedRows = (nodes) => {
  const heading = nodes.findIndex((node) => node.type === 'h3' && content(node) === '未匹配的期刊');
  const list = nodes.slice(heading).find((node) => node.type === 'ul');
  return list.props.children.map((row) => ({ row, text: content(row), nodes: elements(row) }));
};

await check(
  'A7 b a rule file is previewed, and applying sends the previewed mode and body',
  async () => {
    const { screen } = openDialog('venues');
    venueRoutes();
    let nodes = await update(screen);
    const csv = 'issn,value\n0034-425X,一区\n';
    pickFile(
      nodes.find((node) => node.type === 'input' && node.props.accept?.includes('.json')),
      'rules.csv',
      csv,
    );
    nodes = await update(screen);
    assert.match(content(nodes), /命中 6 篇 · 变化 2 篇/);
    elements(byText(nodes, 'label', '替换规则表'))
      .find((node) => node.type === 'input')
      .props.onChange();
    nodes = await update(screen);
    assert.match(content(nodes), /命中 1 篇/);
    const apply = primaries(nodes);
    assert.equal(apply.length, 1, 'one primary button');
    assert.equal(content(apply[0]), '替换规则表');
    apply[0].props.onClick();
    nodes = await update(screen);
    assert.deepEqual(writes().at(-1), {
      method: 'PUT',
      path: '/fields/cas/lookup-rules',
      body: { base_version: 3, mode: 'replace', csv },
    });
    assert.match(content(nodes), /规则表已更新，共 2 条/);
  },
);

await check('A7 c 归并 sends the unmatched venue as the alias', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  routes['PUT /venue-aliases'] = (body) => [200, { count: 2, version: body.base_version + 1 }];
  let nodes = await update(screen);
  byText(unmatchedRows(nodes)[0].nodes, 'button', '归并…').props.onClick();
  nodes = screen.render();
  unmatchedRows(nodes)[0]
    .nodes.find((node) => node.type === 'form')
    .props.onSubmit({
      preventDefault() {},
      currentTarget: { fields: { canonical: ' Remote Sensing of Environment ', issn: '' } },
    });
  await update(screen);
  assert.deepEqual(writes().at(-1).body, {
    base_version: 3,
    aliases: [{ alias: 'Remote Sens. Environ.', canonical_venue: 'Remote Sensing of Environment' }],
  });
});

await check('A5/FL-5/ACC-6 an unmatched row without a venue offers no 归并', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  const nodes = await update(screen);
  const blank = unmatchedRows(nodes)[1];
  assert.match(blank.text, /（无刊名）/);
  assert.match(blank.text, /ISSN 1234-5679, 0034-425X/);
  assert.equal(byText(blank.nodes, 'button', '归并…'), undefined);
  assert.match(blank.text, /ISSN/);
  assert.match(blank.text, /规则/, 'points at adding an ISSN rule instead');
});

await check('E2E-7 ISSNs show as NNNN-NNNN in the venue tab', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  let nodes = await update(screen);
  assert.match(unmatchedRows(nodes)[0].text, /ISSN 0034-425X/);
  detailsNamed(nodes, /期刊别名/).props.onToggle({ currentTarget: { open: true } });
  nodes = await update(screen);
  const aliasRow = nodes.find(
    (node) =>
      node.type === 'li' &&
      /Remote Sensing of Environment/.test(content(node)) &&
      /rse/.test(content(node)),
  );
  assert.match(content(aliasRow), /0034-425X/);
});

const openRules = async (screen) => {
  detailsNamed(await update(screen), /当前规则表/).props.onToggle({
    currentTarget: { open: true },
  });
  return update(screen);
};
const ruleList = (nodes) =>
  elements(detailsNamed(nodes, /当前规则表/)).filter((node) => node.type === 'li');
const ruleText = (row) =>
  elements(row)
    .filter((node) => node.type === 'span')
    .map(content)
    .join(' ');

await check('ACC-8 a the current rule table lists, filters and deletes one rule', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  let nodes = await openRules(screen);
  assert.ok(
    requests.some((item) => item.method === 'GET' && item.path === '/fields/cas/lookup-rules'),
  );
  assert.deepEqual(ruleList(nodes).map(ruleText), ['ISSN 0034-425X → 一区', 'CVPR → 二区']);
  byLabel(nodes, '筛选规则').props.onChange({ target: { value: 'cvpr' } });
  nodes = screen.render();
  assert.equal(ruleList(nodes).length, 1);
  byLabel(elements(ruleList(nodes)[0]), '删除规则「CVPR」').props.onClick();
  await update(screen);
  assert.deepEqual(writes().at(-1).body, {
    base_version: 3,
    mode: 'delete',
    rules: [{ match_kind: 'venue_norm', pattern: 'CVPR', value: 'o2' }],
  });
  assert.equal(
    requests.filter((item) => item.method === 'GET' && item.path === '/fields/cas/lookup-rules')
      .length,
    2,
    'the table reloads after the change',
  );
});

await check('ACC-8 b one rule is added through upsert', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  const nodes = await openRules(screen);
  const form = elements(detailsNamed(nodes, /当前规则表/)).find((node) => node.type === 'form');
  assert.ok(byText(elements(form), 'option', '一区'), 'single-select rules pick an option');
  let reset = 0;
  form.props.onSubmit({
    preventDefault() {},
    currentTarget: {
      fields: { kind: 'issn', pattern: ' 1234-5679 ', value: 'o2' },
      reset: () => (reset += 1),
    },
  });
  await update(screen);
  assert.deepEqual(writes().at(-1).body, {
    base_version: 3,
    mode: 'upsert',
    rules: [{ match_kind: 'issn', pattern: '1234-5679', value: 'o2' }],
  });
  assert.equal(reset, 1, 'the form clears after a successful add');
});

await check('ACC-8 c the rule list shows the first 200 rows', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  const many = Array.from({ length: 205 }, (_, index) => ({
    match_kind: 'venue_norm',
    match_key_norm: `j${index}`,
    pattern: `J${index}`,
    value: 'o1',
  }));
  routes['GET /fields/cas/lookup-rules'] = () => [
    200,
    { field_key: 'cas', rules: many, count: 205 },
  ];
  const nodes = await openRules(screen);
  assert.equal(ruleList(nodes).length, 200);
  assert.match(content(nodes), /只列出前 200 条/);
});

await check('ACC-8 d 导入别名表… sends the CSV and shows the server 422', async () => {
  const { screen } = openDialog('venues');
  venueRoutes();
  routes['PUT /venue-aliases'] = () => [422, { detail: '别名表中有 1 行无效：第 3 行：别名为空' }];
  let nodes = await update(screen);
  detailsNamed(nodes, /期刊别名/).props.onToggle({ currentTarget: { open: true } });
  nodes = await update(screen);
  assert.ok(byText(nodes, 'button', '导入别名表…'));
  const csv = 'alias,canonical_venue,issn\nRSE,Remote Sensing of Environment,0034-425X\n,x,\n';
  pickFile(
    nodes.find(
      (node) =>
        node.type === 'input' && node.props.type === 'file' && !node.props.accept.includes('json'),
    ),
    'aliases.csv',
    csv,
  );
  nodes = await update(screen);
  assert.deepEqual(writes().at(-1), {
    method: 'PUT',
    path: '/venue-aliases',
    body: { base_version: 3, csv, source: 'import' },
  });
  assert.match(alertText(nodes), /第 3 行：别名为空/);
});

// --- 导出与导入分享包 --------------------------------------------------------------------------
const pack = {
  schema: 'xuntu-field-pack@1',
  meta: { name: '遥感期刊分区', exported_at: 1734567890 },
  groups: [],
  fields: [],
  venue_aliases: [],
  lookup_rules: [],
};
const diff = {
  meta: { name: '遥感期刊分区', author: 'lab', exported_at: 1734567890 },
  groups: [
    { op: '+', key: 'g_new', name: '新分组' },
    { op: '=', key: 'g_rank', name: '期刊评价' },
  ],
  fields: [{ op: '~', key: 'cas', label: '中科院分区', changes: ['新增选项「三区」'] }],
  aliases: {
    add: 1,
    same: 0,
    differ: 0,
    lines: [{ op: '+', alias: 'rse', canonical_venue: 'Remote Sensing of Environment' }],
  },
  rules: [
    {
      field_key: 'cas',
      label: '中科院分区',
      local_count: 2,
      incoming_count: 2,
      conflict: true,
      add: 1,
      change: 1,
      remove: 1,
      lines: [
        { op: '+', match_kind: 'issn', pattern: '0034425X', value: 'o1' },
        { op: '~', match_kind: 'venue_norm', pattern: 'cvpr', value: 'o1', local_value: 'o2' },
        { op: '-', match_kind: 'venue_norm', pattern: 'old journal', value: 'o2' },
      ],
    },
  ],
  estimated_matches: { cas: 7 },
  errors: [],
};
const pastePack = async (screen, text = JSON.stringify(pack)) => {
  const box = byLabel(screen.render(), '粘贴分享包 JSON');
  box.props.onPaste({ clipboardData: { getData: () => text } });
  return update(screen);
};

await check('FL-2 a numeric exported_at renders as a date', async () => {
  const { screen } = openDialog('pack');
  routes['POST /custom-fields/pack/preview'] = () => [200, diff];
  const nodes = await pastePack(screen);
  assert.match(content(nodes), /遥感期刊分区 · lab · 2024-12-19/);
  for (const [exported_at, shown] of [
    [{}, '遥感期刊分区 · lab'],
    [1e300, '遥感期刊分区 · lab'],
    ['2024-12-19T08:00:00Z', '遥感期刊分区 · lab · 2024-12-19'],
  ]) {
    const other = openDialog('pack');
    routes['POST /custom-fields/pack/preview'] = () => [
      200,
      { ...diff, meta: { ...diff.meta, exported_at } },
    ];
    const heading = (await pastePack(other.screen)).find(
      (node) => node.type === 'p' && content(node).startsWith('遥感期刊分区'),
    );
    assert.equal(content(heading), shown, JSON.stringify(exported_at));
  }
});

const diffLine = (nodes, text) =>
  nodes.find((node) => node.type === 'li' && content(node).includes(text));
const spoken = (node) =>
  elements(node).find((child) => child.props?.className === 'visually-hidden');

await check(
  'A7 d / UI-4 / R2E-5 the pack diff marks + ~ - lines for eyes and screen readers',
  async () => {
    const { screen } = openDialog('pack');
    routes['POST /custom-fields/pack/preview'] = () => [200, diff];
    const nodes = await pastePack(screen);
    assert.equal(requests.at(-1).body.schema, 'xuntu-field-pack@1', 'the pasted text goes as is');
    for (const [text, glyph, words] of [
      ['新分组', '+', '新增行'],
      ['新增选项「三区」', '~', '修改行'],
      ['cvpr', '~', '修改行'],
      ['old journal', '−', '删除行'],
    ]) {
      const line = diffLine(nodes, text);
      const mark = elements(line).find((child) => child.props?.['aria-hidden'] === 'true');
      assert.equal(content(mark), glyph, text);
      assert.equal(content(spoken(line)), words, `${text} is read as ${words}`);
    }
    assert.ok(diffLine(nodes, 'ISSN「0034-425X」 → 一区'), 'E2E-7: pack ISSNs are hyphenated too');
    assert.ok(diffLine(nodes, '刊名「cvpr」 → 一区'), 'R2E-5: one template per rule line');
    assert.ok(diffLine(nodes, '本地：二区'));
  },
);

await check('A7 e each conflicting rule table sends its resolution on import', async () => {
  const { screen, log } = openDialog('pack');
  routes['POST /custom-fields/pack/preview'] = () => [200, diff];
  routes['POST /custom-fields/pack/import'] = (body) => [
    200,
    {
      version: body.base_version + 1,
      groups_added: 1,
      fields_added: 0,
      fields_updated: 1,
      aliases_added: 1,
      rules: { cas: 'replaced' },
    },
  ];
  let nodes = await pastePack(screen);
  const radios = elements(byLabel(nodes, '「中科院分区」的规则表')).filter(
    (node) => node.type === 'input',
  );
  assert.deepEqual(
    radios.map((node) => node.props.checked),
    [true, false],
    'keep local by default',
  );
  radios[1].props.onChange();
  nodes = screen.render();
  const run = primaries(nodes);
  assert.equal(run.length, 1);
  run[0].props.onClick();
  nodes = await update(screen);
  assert.deepEqual(writes().at(-1), {
    method: 'POST',
    path: '/custom-fields/pack/import',
    body: { base_version: 3, pack, rule_resolution: { cas: 'use_incoming' } },
  });
  assert.match(content(nodes), /采用传入规则表 1 个，保留本地 0 个/);
  assert.equal(log.papersChanged, 1);
});

// --- 同步后的映射规则表（#23） ------------------------------------------------------------------
const { PeerSyncPanel } = load('../src/app/PeerSyncPanel.tsx', {
  '../ui': { SurfaceCard: 'surface-card' },
  './api': realApi,
  './rule-conflicts': { useRuleConflictsView: () => ruleDiff.RuleConflicts },
});
const ruleConflict = (over) => ({
  field_key: 'cas',
  field_label: '中科院分区',
  local_count: 2,
  incoming_count: 2,
  add: 1,
  change: 1,
  remove: 1,
  lines: [
    { op: '+', match_kind: 'issn', pattern: '0034425X', value: 'o1' },
    { op: '~', match_kind: 'venue_norm', pattern: 'cvpr', value: 'o1', local_value: 'o2' },
    { op: '-', match_kind: 'venue_norm', pattern: 'old journal', value: 'o2' },
  ],
  rules: [
    { match_kind: 'issn', pattern: '0034425X', value: 'o1' },
    { match_kind: 'venue_norm', pattern: 'cvpr', value: 'o1' },
  ],
  ...over,
});
const pulled = (over) => ({
  records_merged: 1,
  files_fetched: 0,
  files_failed: [],
  bytes: 2048,
  conflict_count: 0,
  seconds: 0.4,
  warnings: [],
  custom_fields_updated: 0,
  rule_conflicts: [],
  rules_version: 3,
  ...over,
});
let synced = 0;
async function pullOnce(result) {
  requests = [];
  synced = 0;
  routes = {
    'GET /sync/peers': () => [200, { enabled: true, peers: ['http://home.test'] }],
    'GET /sync/peer-collections': () => [
      200,
      { collections: [{ id: 'c1', name: '出差', parent_id: null }] },
    ],
    'GET /custom-fields/schema': () => [200, schema],
    'POST /sync/pull': () => [200, result],
  };
  const screen = mount(PeerSyncPanel, {
    busy: false,
    formatBytes: (bytes) => `${bytes} B`,
    onBusy() {},
    onSynced: () => (synced += 1),
  });
  const nodes = await update(screen);
  byText(nodes, 'button', '同步').props.onClick();
  return { screen, nodes: await update(screen) };
}
const conflictBlock = (nodes, label) => elements(byLabel(nodes, `「${label}」的规则表`));

await check('#23 AC4 从另一台同步 says how many field rows it changed', async () => {
  const { nodes } = await pullOnce(pulled({ custom_fields_updated: 3 }));
  assert.match(content(nodes), /记录 1 篇 · 字段 3 · PDF 0 份/);
  assert.equal(byLabel(nodes, '「中科院分区」的规则表'), undefined, 'no table to choose');
  assert.deepEqual(
    requests.map((item) => `${item.method} ${item.path.split('?')[0]}`),
    ['GET /sync/peers', 'GET /sync/peer-collections', 'POST /sync/pull'],
    'R1-5: no schema request when there is nothing to choose',
  );
});

await check('#23 AC1 a differing rule table is listed row by row, local kept', async () => {
  const { nodes } = await pullOnce(pulled({ rule_conflicts: [ruleConflict()] }));
  const block = conflictBlock(nodes, '中科院分区');
  assert.match(content(block), /本地 2 条 · 对方 2 条 · 新增 1 · 改动 1 · 删除 1/);
  for (const [text, glyph] of [
    ['ISSN「0034-425X」 → 一区', '+'],
    ['刊名「cvpr」 → 一区本地：二区', '~'],
    ['刊名「old journal」 → 二区', '−'],
  ]) {
    const line = block.find((node) => node.type === 'li' && content(node).includes(text));
    assert.ok(line, text);
    const mark = elements(line).find((child) => child.props?.['aria-hidden'] === 'true');
    assert.equal(content(mark), glyph, text);
  }
  assert.ok(byText(block, 'button', '保留本地') && byText(block, 'button', '换成对方的'));
  assert.equal(writes().length, 1, 'only the pull itself: nothing is replaced unasked');
});

await check(
  '#23 AC1 换成对方的 replaces the whole table from the version the sync left',
  async () => {
    const { screen, nodes } = await pullOnce(
      pulled({
        rules_version: 7,
        rule_conflicts: [ruleConflict(), ruleConflict({ field_key: 'jcr', field_label: 'JCR' })],
      }),
    );
    routes['PUT /fields/cas/lookup-rules'] = () => [200, { count: 2, version: 8 }];
    routes['PUT /fields/jcr/lookup-rules'] = () => [200, { count: 2, version: 9 }];
    byText(conflictBlock(nodes, '中科院分区'), 'button', '换成对方的').props.onClick();
    let after = await update(screen);
    assert.deepEqual(writes().at(-1), {
      method: 'PUT',
      path: '/fields/cas/lookup-rules',
      body: { base_version: 7, mode: 'replace', rules: ruleConflict().rules },
    });
    assert.match(content(conflictBlock(after, '中科院分区')), /已换成对方的规则表/);
    assert.equal(byText(conflictBlock(after, '中科院分区'), 'button', '保留本地'), undefined);
    assert.equal(synced, 2, 'R1-1: the library reloads after the swap, as after the sync');
    byText(conflictBlock(after, 'JCR'), 'button', '换成对方的').props.onClick();
    after = await update(screen);
    assert.equal(writes().at(-1).body.base_version, 8, 'the next one starts from the new version');
    assert.match(content(conflictBlock(after, 'JCR')), /已换成对方的规则表/);
  },
);

await check('#23 AC1 保留本地 sends nothing; a table changed since is not replaced', async () => {
  const { screen, nodes } = await pullOnce(
    pulled({
      rule_conflicts: [ruleConflict(), ruleConflict({ field_key: 'jcr', field_label: 'JCR' })],
    }),
  );
  byText(conflictBlock(nodes, '中科院分区'), 'button', '保留本地').props.onClick();
  let after = await update(screen);
  assert.match(content(conflictBlock(after, '中科院分区')), /已保留本地的规则表/);
  assert.equal(writes().length, 1);

  routes['PUT /fields/jcr/lookup-rules'] = () => [
    409,
    { detail: '字段配置已在其他操作中更新，请刷新后重试' },
  ];
  byText(conflictBlock(after, 'JCR'), 'button', '换成对方的').props.onClick();
  after = await update(screen);
  assert.match(alertText(after), /字段设置在这之后又改过，没有替换。重新导入或同步一次后再选。/);
  assert.ok(byText(conflictBlock(after, 'JCR'), 'button', '换成对方的'), 'still undecided');
});

await check('#23 R1-6 a new result resets the choices without remounting', async () => {
  requests = [];
  routes = { 'GET /custom-fields/schema': () => [200, schema] };
  const screen = mount(ruleDiff.RuleConflicts, {
    conflicts: [ruleConflict()],
    version: 3,
    onTaken() {},
  });
  let nodes = await update(screen);
  byText(conflictBlock(nodes, '中科院分区'), 'button', '保留本地').props.onClick();
  nodes = await update(screen);
  assert.match(content(conflictBlock(nodes, '中科院分区')), /已保留本地的规则表/);
  screen.props = { conflicts: [ruleConflict()], version: 5, onTaken() {} };
  nodes = await update(screen);
  assert.ok(byText(conflictBlock(nodes, '中科院分区'), 'button', '保留本地'), 'undecided again');
  assert.equal(
    requests.filter((item) => item.path === '/custom-fields/schema').length,
    2,
    'R2-3: the new result may name new options: the schema is read again',
  );
  routes['PUT /fields/cas/lookup-rules'] = () => [200, { count: 2, version: 6 }];
  byText(conflictBlock(nodes, '中科院分区'), 'button', '换成对方的').props.onClick();
  await update(screen);
  assert.equal(writes().at(-1).body.base_version, 5, "from the new result's version");
});

await check('#23 R3-1 a late schema answer does not replace a newer one', async () => {
  requests = [];
  const pending = [];
  routes = {
    'GET /custom-fields/schema': () => new Promise((resolve) => pending.push(resolve)),
  };
  const screen = mount(ruleDiff.RuleConflicts, {
    conflicts: [ruleConflict()],
    version: 3,
    onTaken() {},
  });
  await update(screen);
  screen.props = { conflicts: [ruleConflict()], version: 4, onTaken() {} };
  await update(screen);
  assert.equal(pending.length, 2);
  const renamed = {
    ...schema,
    fields: schema.fields.map((item) =>
      item.key === 'cas' ? { ...item, options: options('甲区', '乙区') } : item,
    ),
  };
  pending[1]([200, renamed]);
  let nodes = await update(screen);
  assert.match(content(conflictBlock(nodes, '中科院分区')), /刊名「cvpr」 → 甲区/);
  pending[0]([200, schema]);
  nodes = await update(screen);
  assert.match(
    content(conflictBlock(nodes, '中科院分区')),
    /刊名「cvpr」 → 甲区/,
    'older answer dropped',
  );
});

await check('#36 settings get the rule-table view from main.tsx', async () => {
  const main = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8');
  assert.match(main, /<RuleConflictsView\.Provider value=\{RuleConflicts\}>/);
});

await check('#23 the backup import shows the same choice', async () => {
  const panel = readFileSync(new URL('../src/app/DataMigrationPanel.tsx', import.meta.url), 'utf8');
  assert.match(
    panel,
    /<RuleConflicts\s+conflicts=\{importResult\.rule_conflicts\}\s+version=\{importResult\.rules_version\}\s+onTaken=\{notifyLibraryMigrated\}/,
  );
});

// --- Wiring --------------------------------------------------------------------------------------
await check('the dialog test runs in npm test', async () => {
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
  assert.match(pkg.scripts.test, /node tests\/test-custom-fields-dialog\.mjs/);
});

if (failures.length) {
  console.log(`\n${failures.length} failing: ${failures.join('; ')}`);
  process.exit(1);
}
console.log('Custom fields dialog passed');
