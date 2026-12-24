import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

// custom-fields.ts announces schema changes on `window`.
globalThis.window = new EventTarget();
const realFields = await import('../src/library/custom-fields.ts');

// --- A tiny React stand-in: components are called as functions, hooks keep slots per mount ---
let hooks = null;
const react = {
  useState: (initial) => hooks.useState(initial),
  useRef: (initial) => hooks.useRef(initial),
  useEffect: (effect) => hooks.useEffect(effect),
};
const jsx = (type, props, key) => ({ type, props, key });

function load(file, deps) {
  const source = ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
    fileName: file,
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
  const slots = [];
  const cleanups = [];
  let cursor = 0;
  const impl = {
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
    // Effects here all have `[]` deps: run on the first render, clean up on unmount.
    useEffect(effect) {
      const index = cursor++;
      if (index in slots) return;
      slots[index] = true;
      const cleanup = effect();
      if (cleanup) cleanups.push(cleanup);
    },
  };
  return {
    props,
    render() {
      hooks = impl;
      cursor = 0;
      return elements(component(this.props));
    },
    unmount() {
      for (const cleanup of cleanups.splice(0)) cleanup();
    },
  };
}
// Objects built inside the vm have its own prototypes: compare them as plain JSON.
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = () => new Promise((resolve) => setImmediate(resolve));
const byText = (nodes, type, text) =>
  nodes.find((node) => node.type === type && content(node).trim() === text);
const group = (nodes, label) =>
  nodes.find((node) => node.props?.role === 'group' && node.props['aria-label'] === label);

// Review fixes run one by one so a red run lists every failing finding, not just the first.
const failures = [];
async function finding(id, check) {
  try {
    await check();
  } catch (error) {
    failures.push(id);
    console.error(`FAIL ${id}: ${error.message.split('\n')[0]}`);
  }
}

// --- Fixtures ----------------------------------------------------------------------------------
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
    }),
    field({ key: 'cas', label: '中科院分区', options: options('一区', '二区'), ...lookup }),
    field({ key: 'jcr', label: 'JCR', options: options('Q1', 'Q2'), ...lookup }),
    field({ key: 'ccf', label: 'CCF', options: options('A', 'B'), ...lookup }),
    field({
      key: 'topics',
      label: '主题',
      value_type: 'multi_select',
      options: options('雾', '雷达'),
    }),
    field({ key: 'note', label: '备注', value_type: 'text', filterable: false }),
    field({ key: 'score', label: '评分', value_type: 'number' }),
    field({ key: 'old', label: '旧字段', archived: true }),
  ],
  alias_count: 0,
  limits: {
    max_fields: 50,
    max_groups: 15,
    max_row_fields: 2,
    max_rules: 50000,
    max_upload_bytes: 10485760,
    max_batch: 200,
  },
};
const paper = {
  id: 'p1',
  title: 'Sea fog from space',
  created_at: 1,
  custom_fields: {
    tags: { value: ['fog'], source: 'manual' },
    cas: { value: 'o1', source: 'rule', matched_by: 'issn' },
    jcr: { value: 'o2', source: 'manual' },
    ccf: { value: null, source: 'manual_clear' },
    note: { value: 'read twice', source: 'manual' },
  },
};

// --- PaperFieldsDialog / BatchFieldsDialog ----------------------------------------------------
const calls = { save: [], batch: [] };
let saveResult = () => Promise.resolve({ paper_id: 'p1', custom_fields: {}, tags: [] });
const dialogs = load('../src/library/PaperFieldsDialog.tsx', {
  './custom-fields': {
    ...realFields,
    savePaperFields: (id, change) => {
      calls.save.push([id, plain(change)]);
      return saveResult();
    },
    batchSetFields: (request) => {
      calls.batch.push(plain(request));
      return Promise.resolve({ updated: request.paper_ids.length });
    },
    useCustomFieldSchema: () => schema,
  },
  './LibraryDialog': { LibraryDialog: 'dialog-stub' },
  './paper-fields-dialog.css': {},
});

function openPaperDialog(target = paper) {
  const log = { saved: 0, closed: 0 };
  const screen = mount(dialogs.PaperFieldsDialog, {
    paper: target,
    schema,
    onSaved: () => (log.saved += 1),
    onClose: () => (log.closed += 1),
  });
  return { screen, log };
}
const submit = (nodes) =>
  nodes.find((node) => node.type === 'form').props.onSubmit({ preventDefault() {} });

{
  const { screen, log } = openPaperDialog();
  let nodes = screen.render();
  const dialog = nodes.find((node) => node.type === 'dialog-stub');
  assert.equal(dialog.props.title, '编辑字段');
  const sections = nodes.filter((node) => node.type === 'details');
  assert.equal(sections.length, 2, 'ungrouped fields, then one section per group');
  assert.match(content(sections[1]), /期刊评价/);
  assert.doesNotMatch(content(dialog), /旧字段/, 'archived fields are not edited');
  assert.equal(
    nodes.filter((node) => node.type === 'button' && /\bprimary\b/.test(node.props.className))
      .length,
    1,
    'one primary button',
  );

  // Where each value came from, and the way back to the rules.
  assert.match(content(group(nodes, '中科院分区')), /来自 ISSN 匹配/);
  assert.doesNotMatch(content(group(nodes, '中科院分区')), /恢复自动匹配/);
  assert.match(content(group(nodes, 'JCR')), /已手动覆写/);
  assert.ok(byText(elements(group(nodes, 'JCR')), 'button', '恢复自动匹配'));
  assert.match(content(group(nodes, 'CCF')), /已手动清空/);
  assert.ok(byText(elements(group(nodes, 'CCF')), 'button', '恢复自动匹配'));
  assert.doesNotMatch(
    content(group(nodes, '备注')),
    /已手动覆写/,
    'a manual-only field has no provenance to show',
  );
  for (const [label, matched_by, text] of [
    ['中科院分区', 'venue_exact', '来自刊名匹配'],
    ['中科院分区', 'venue_alias', '来自期刊别名'],
  ]) {
    const other = openPaperDialog({
      ...paper,
      custom_fields: { cas: { value: 'o1', source: 'rule', matched_by } },
    });
    assert.match(content(group(other.screen.render(), label)), new RegExp(text));
  }

  // Edit every kind of input.
  elements(group(nodes, '中科院分区'))
    .find((node) => node.type === 'select')
    .props.onChange({ target: { value: 'o2' } });
  nodes = screen.render();
  byText(elements(group(nodes, '备注')), 'button', '清空').props.onClick();
  nodes = screen.render();
  byText(elements(group(nodes, 'JCR')), 'button', '恢复自动匹配').props.onClick();
  nodes = screen.render();
  assert.match(content(group(nodes, 'JCR')), /保存后恢复自动匹配/);
  const fogBox = elements(group(nodes, '主题')).find(
    (node) => node.type === 'label' && content(node).includes('雾'),
  );
  elements(fogBox)
    .find((node) => node.type === 'input')
    .props.onChange();
  nodes = screen.render();
  elements(group(nodes, '评分'))
    .find((node) => node.type === 'input')
    .props.onChange({ target: { value: '4.5' } });
  nodes = screen.render();
  const tagInput = elements(group(nodes, '文献标签')).find((node) => node.type === 'input');
  const typed = { value: '卫星' };
  tagInput.props.onKeyDown({
    key: 'Enter',
    nativeEvent: { isComposing: true },
    preventDefault() {},
    currentTarget: typed,
  });
  assert.equal(typed.value, '卫星', 'Enter that confirms an IME composition adds nothing');
  typed.value = 'radar, 卫星';
  tagInput.props.onKeyDown({
    key: 'Enter',
    nativeEvent: { isComposing: false },
    preventDefault() {},
    currentTarget: typed,
  });
  assert.equal(typed.value, '');
  nodes = screen.render();
  assert.match(content(group(nodes, '文献标签')), /fog[\s\S]*radar[\s\S]*卫星/);

  submit(nodes);
  await settle();
  assert.deepEqual(calls.save, [
    [
      'p1',
      {
        values: {
          cas: 'o2',
          note: null,
          topics: ['o1'],
          score: 4.5,
          tags: ['fog', 'radar', '卫星'],
        },
        reset: ['jcr'],
      },
    ],
  ]);
  assert.deepEqual(log, { saved: 1, closed: 1 });
}

{
  // Changing a value and changing it back sends nothing.
  calls.save.length = 0;
  const { screen, log } = openPaperDialog();
  const select = () =>
    elements(group(screen.render(), '中科院分区')).find((node) => node.type === 'select');
  select().props.onChange({ target: { value: 'o2' } });
  select().props.onChange({ target: { value: 'o1' } });
  submit(screen.render());
  await settle();
  assert.equal(calls.save.length, 0);
  assert.deepEqual(log, { saved: 0, closed: 1 });
}

{
  // A failed save stays open with the server's reason.
  saveResult = () => Promise.reject(new Error('还有字段未通过校验'));
  const { screen, log } = openPaperDialog();
  let nodes = screen.render();
  byText(elements(group(nodes, '备注')), 'button', '清空').props.onClick();
  submit(screen.render());
  await settle();
  nodes = screen.render();
  assert.ok(nodes.some((node) => node.props?.role === 'alert' && /未通过校验/.test(content(node))));
  assert.deepEqual(log, { saved: 0, closed: 0 });
  saveResult = () => Promise.resolve({});
}

{
  const papers = Array.from({ length: 450 }, (_, index) => ({
    id: `p${index}`,
    title: `P${index}`,
  }));
  let updated = null;
  let closed = 0;
  const screen = mount(dialogs.BatchFieldsDialog, {
    papers,
    schema,
    onSaved: (count) => (updated = count),
    onClose: () => (closed += 1),
  });
  let nodes = screen.render();
  assert.equal(nodes.find((node) => node.type === 'dialog-stub').props.title, '批量设置字段');
  const selects = () => screen.render().filter((node) => node.type === 'select');
  const optionTexts = (select) =>
    elements(select)
      .filter((node) => node.type === 'option')
      .map((node) => content(node).trim());
  assert.deepEqual(
    optionTexts(selects()[0]),
    ['文献标签', '中科院分区', 'JCR', 'CCF', '主题', '备注', '评分'],
    'every live field, archived ones left out',
  );
  selects()[0].props.onChange({ target: { value: 'cas' } });
  assert.deepEqual(optionTexts(selects()[1]), ['设为', '清空', '恢复自动匹配']);
  selects()[0].props.onChange({ target: { value: 'topics' } });
  assert.deepEqual(optionTexts(selects()[1]), ['设为', '添加', '移除', '清空']);
  const primary = () =>
    screen
      .render()
      .find((node) => node.type === 'button' && /\bprimary\b/.test(node.props.className));
  assert.equal(primary().props.disabled, true, 'setting needs a value');
  selects()[1].props.onChange({ target: { value: 'add' } });
  nodes = screen.render();
  elements(nodes.find((node) => node.type === 'label' && content(node).includes('雷达')))
    .find((node) => node.type === 'input')
    .props.onChange();
  assert.equal(primary().props.disabled, false);
  submit(screen.render());
  await settle();
  await settle();
  await settle();
  assert.deepEqual(
    calls.batch.map((request) => request.paper_ids.length),
    [200, 200, 50],
    'the selection goes out in batches the server accepts',
  );
  assert.deepEqual(
    { ...calls.batch[2], paper_ids: undefined },
    { paper_ids: undefined, field_key: 'topics', mode: 'add', value: ['o2'] },
  );
  assert.equal(updated, 450);
  assert.equal(closed, 1);

  calls.batch.length = 0;
  const clear = mount(dialogs.BatchFieldsDialog, {
    papers: papers.slice(0, 3),
    schema,
    onSaved() {},
    onClose() {},
  });
  const clearSelects = () => clear.render().filter((node) => node.type === 'select');
  clearSelects()[0].props.onChange({ target: { value: 'jcr' } });
  clearSelects()[1].props.onChange({ target: { value: 'reset' } });
  submit(clear.render());
  await settle();
  assert.deepEqual(calls.batch, [
    { paper_ids: ['p0', 'p1', 'p2'], field_key: 'jcr', mode: 'reset' },
  ]);
}

{
  // The reader's 「字段」 button opens the same dialog and reports saves to the caller.
  const screen = mount(dialogs.PaperFieldsButton, { paper, onSaved() {} });
  let nodes = screen.render();
  byText(nodes, 'button', '字段').props.onClick();
  nodes = screen.render();
  const opened = nodes.find((node) => node.type === dialogs.PaperFieldsDialog);
  assert.ok(opened, 'clicking 字段 mounts PaperFieldsDialog');
  assert.equal(opened.props.paper, paper);
  assert.equal(opened.props.schema, schema);
}

// --- Review round 1: PaperFieldsDialog --------------------------------------------------------
const groupOf = (key, name, collapsed_default = false) => ({
  key,
  name,
  description: '',
  position: 0,
  collapsed_default,
});
const schemaWith = (over) => ({ ...schema, ...over });
const openWith = (testSchema, target = paper) =>
  mount(dialogs.PaperFieldsDialog, {
    paper: target,
    schema: testSchema,
    onSaved() {},
    onClose() {},
  });
const sectionsOf = (nodes) =>
  nodes
    .filter((node) => node.type === 'details')
    .map((node) => [
      content(elements(node).find((child) => child.type === 'summary')).trim(),
      Boolean(node.props.open),
    ]);

await finding('UI-3 / ACC-2', () => {
  const grouped = schemaWith({
    groups: [groupOf('ga', 'A组', true), groupOf('gb', 'B组')],
    fields: [
      field({ key: 'fa', label: 'FA', group_key: 'ga' }),
      field({ key: 'fb', label: 'FB', group_key: 'gb' }),
    ],
  });
  assert.deepEqual(
    sectionsOf(openWith(grouped).render()),
    [
      ['A组', false],
      ['B组', true],
    ],
    'every group not marked 默认折叠 opens',
  );
  const withUngrouped = schemaWith({
    groups: [...grouped.groups, groupOf('gc', 'C组')],
    fields: [
      ...grouped.fields,
      field({ key: 'fc', label: 'FC', group_key: 'gc' }),
      field({ key: 'fu', label: 'FU' }),
      field({ key: 'fh', label: 'FH', display_mode: 'hidden' }),
    ],
  });
  const nodes = openWith(withUngrouped).render();
  assert.deepEqual(
    sectionsOf(nodes),
    [
      ['未分组', true],
      ['A组', false],
      ['B组', true],
      ['C组', true],
      ['已隐藏的字段', false],
    ],
    'the ungrouped section does not keep the other groups shut',
  );
  assert.ok(
    nodes.filter((node) => node.type === 'details').every((node) => !node.props.name),
    'not an exclusive accordion: several sections stay open',
  );
  const onlyCollapsed = schemaWith({
    groups: [groupOf('ga', 'A组', true)],
    fields: [grouped.fields[0]],
  });
  assert.deepEqual(sectionsOf(openWith(onlyCollapsed).render()), [['A组', false]]);
});

await finding('D4 (dialog)', () => {
  const secret = field({
    key: 'secret',
    label: '内部编号',
    value_type: 'text',
    display_mode: 'hidden',
    group_key: 'g_rank',
  });
  const nodes = openWith(schemaWith({ fields: [...schema.fields, secret] })).render();
  assert.deepEqual(
    sectionsOf(nodes).at(-1),
    ['已隐藏的字段', false],
    'hidden fields wait in a trailing, collapsed section',
  );
  const details = nodes.filter((node) => node.type === 'details');
  assert.ok(group(elements(details.at(-1)), '内部编号'));
  assert.ok(
    !details.slice(0, -1).some((node) => group(elements(node), '内部编号')),
    'and nowhere else',
  );
});

await finding('E2E-5', () => {
  const screen = openWith(schema);
  byText(elements(group(screen.render(), '中科院分区')), 'button', '清空').props.onClick();
  const text = content(group(screen.render(), '中科院分区'));
  assert.match(text, /保存后清空/);
  assert.doesNotMatch(text, /来自 ISSN 匹配/, 'the old provenance no longer describes the value');
});

await finding('R2E-3', () => {
  const pick = (target, label, value) => {
    const screen = openWith(schema, target);
    elements(group(screen.render(), label))
      .find((node) => node.type === 'select')
      .props.onChange({ target: { value } });
    return content(group(screen.render(), label));
  };
  const changed = pick(paper, '中科院分区', 'o2');
  assert.match(changed, /保存后改为手动填写/);
  assert.doesNotMatch(changed, /来自 ISSN 匹配/, 'the rule no longer describes the value');
  const refilled = pick(paper, 'CCF', 'o2');
  assert.match(refilled, /保存后改为手动填写/);
  assert.doesNotMatch(refilled, /已手动清空/);
  assert.match(pick(paper, '中科院分区', 'o1'), /来自 ISSN 匹配/, 'the saved value: its source');
});

await finding('FL-4 / D6', async () => {
  const topic = field({
    key: 'topic',
    label: '主题词',
    value_type: 'multi_select',
    allow_custom_values: true,
    options: [
      { key: 'sea_fog', label: '海雾', order: 0, tone: 'accent' },
      { key: 'o_r', label: 'Radar', order: 1, tone: 'neutral' },
    ],
  });
  const target = {
    ...paper,
    custom_fields: { topic: { value: ['sea_fog', 'lidar'], source: 'manual' } },
  };
  const screen = openWith(schemaWith({ groups: [], fields: [topic] }), target);
  const inside = () => elements(group(screen.render(), '主题词'));
  const boxes = () =>
    inside()
      .filter((node) => node.type === 'label')
      .map((node) => [
        content(node),
        elements(node).find((child) => child.type === 'input').props.checked,
      ]);
  const chips = () =>
    inside()
      .filter((node) => node.props?.className === 'active-filter-chip')
      .map((node) => content(node).replace('×', '').trim());
  assert.deepEqual(
    boxes(),
    [
      ['海雾', true],
      ['Radar', false],
    ],
    'the defined options are offered as checkboxes',
  );
  assert.deepEqual(chips(), ['lidar'], 'other values are chips');
  const typed = { value: '海雾, o_R, 卫星' };
  inside()
    .find((node) => node.type === 'input' && node.props.type !== 'checkbox')
    .props.onKeyDown({
      key: 'Enter',
      nativeEvent: { isComposing: false },
      preventDefault() {},
      currentTarget: typed,
    });
  assert.deepEqual(chips(), ['lidar', '卫星'], 'a typed option label or key is the option');
  assert.deepEqual(
    boxes().map(([, checked]) => checked),
    [true, true],
  );
  calls.save.length = 0;
  submit(screen.render());
  await settle();
  assert.deepEqual(calls.save, [
    ['p1', { values: { topic: ['sea_fog', 'lidar', 'o_r', '卫星'] }, reset: [] }],
  ]);
});

// --- Review round 1: useCustomFieldSchema -----------------------------------------------------
const libraryState = await import('../src/library/library-state.ts');
function loadSchemaHook() {
  const counter = { loads: 0 };
  const hookModule = load('../src/library/custom-fields.ts', {
    '../app/api.ts': {
      apiRaw: (path) => {
        assert.equal(path, '/custom-fields/schema');
        counter.loads += 1;
        return Promise.resolve(schema);
      },
    },
    './bootstrap.ts': { firstRead: (_part, own) => own() }, // every load is the schema's own
    './library-state.ts': libraryState,
  });
  const Probe = () => ({ type: 'probe', props: { schema: hookModule.useCustomFieldSchema() } });
  return { counter, hookModule, Probe };
}
const schemaOf = (nodes) => nodes[0].props.schema;

await finding('A4', async () => {
  const { counter, hookModule, Probe } = loadSchemaHook();
  const probe = mount(Probe, {});
  probe.render();
  await settle();
  assert.equal(schemaOf(probe.render()), schema);
  assert.equal(counter.loads, 1);
  window.dispatchEvent(new Event(libraryState.DATA_MIGRATION_EVENT));
  assert.equal(counter.loads, 2, 'a backup import or peer sync reloads the schema');
  probe.unmount();
  window.dispatchEvent(new Event(libraryState.DATA_MIGRATION_EVENT));
  window.dispatchEvent(new Event(hookModule.CUSTOM_FIELDS_CHANGED));
  assert.equal(counter.loads, 2, 'an unmounted hook stops listening');
});

await finding('FL-1 / FL-6 (retry)', async () => {
  const { counter, Probe } = loadSchemaHook();
  const first = mount(Probe, {});
  assert.equal(schemaOf(first.render()), null, 'nothing to show before the first load');
  await settle();
  first.unmount();
  const second = mount(Probe, {});
  assert.equal(
    schemaOf(second.render()),
    schema,
    'a remount (back from the reader) starts with the last schema',
  );
  assert.equal(counter.loads, 2, 'and every mount loads it again');
  second.unmount();
});

// --- LibraryFilterMenu / LibraryGroupMenu -----------------------------------------------------
const menus = load('../src/library/LibraryFieldMenus.tsx', {
  './custom-fields': realFields,
  './popover-position': { syncInboxPopoverPosition() {} },
  '../ui/popover.css': {},
  './library-field-menus.css': {},
});
{
  const changes = [];
  let managed = 0;
  const papers = [
    { ...paper, id: 'a' },
    { id: 'b', title: 'B', custom_fields: { cas: { value: 'o2', source: 'rule' } } },
  ];
  const screen = mount(menus.LibraryFilterMenu, {
    fields: schema.fields,
    groups: schema.groups,
    papers,
    filters: {},
    onChange: (next) => changes.push(plain(next)),
    onManage: () => (managed += 1),
  });
  let nodes = screen.render();
  const popovers = nodes.filter((node) => node.props?.popover === 'auto');
  assert.equal(popovers.length, 1, 'one shared popover node');
  assert.equal(popovers[0].props.id, 'library-filter-popover');
  const trigger = nodes.find((node) => node.props?.popoverTarget === 'library-filter-popover');
  assert.equal(content(trigger).trim(), '筛选 ▾');
  assert.equal(group(nodes, '备注'), undefined, 'unfilterable fields are not offered');
  assert.equal(group(nodes, '旧字段'), undefined, 'archived fields are not offered');
  const casChoices = elements(group(nodes, '中科院分区')).filter((node) => node.type === 'label');
  assert.deepEqual(
    casChoices.map((node) => content(node)),
    ['一区1', '二区1', '未设置 / 未匹配0'],
    'choices with their counts',
  );
  elements(casChoices[0])
    .find((node) => node.type === 'input')
    .props.onChange();
  assert.deepEqual(changes.at(-1), { cas: ['o1'] });

  screen.props = { ...screen.props, filters: { cas: ['o1'], note: ['__has__'] } };
  nodes = screen.render();
  assert.equal(
    content(nodes.find((node) => node.props?.popoverTarget === 'library-filter-popover')).trim(),
    '筛选 · 1 ▾',
    'only filters the list applies are counted',
  );
  const checked = elements(group(nodes, '中科院分区')).find(
    (node) => node.type === 'input' && node.props.checked,
  );
  checked.props.onChange();
  assert.deepEqual(changes.at(-1), { note: ['__has__'] }, 'unticking the last choice drops it');
  byText(nodes, 'button', '管理字段…').props.onClick();
  assert.equal(managed, 1);
}
{
  const changes = [];
  const screen = mount(menus.LibraryGroupMenu, {
    fields: schema.fields,
    value: null,
    onChange: (next) => changes.push(next),
  });
  let nodes = screen.render();
  assert.equal(nodes.filter((node) => node.props?.popover === 'auto').length, 1);
  const items = () =>
    screen.render().filter((node) => node.type === 'button' && node.props.role === 'menuitemradio');
  assert.deepEqual(
    items().map((node) => content(node).trim()),
    ['不分组', '年份', '期刊', '判定', '中科院分区', 'JCR', 'CCF'],
  );
  byText(items(), 'button', 'JCR').props.onClick();
  assert.deepEqual(changes, ['field:jcr']);
  screen.props = { ...screen.props, value: 'field:jcr' };
  nodes = screen.render();
  assert.equal(
    content(nodes.find((node) => node.props?.popoverTarget === 'library-group-popover')).trim(),
    '分组：JCR ▾',
  );
  assert.deepEqual(
    items()
      .filter((node) => node.props['aria-checked'])
      .map((node) => content(node).trim()),
    ['JCR'],
  );
}

// --- Review round 1: menus --------------------------------------------------------------------
const menuProps = (over) => ({
  fields: schema.fields,
  groups: schema.groups,
  papers: [],
  filters: {},
  onChange() {},
  onManage() {},
  ...over,
});
await finding('ACC-4', () => {
  const nodes = mount(
    menus.LibraryFilterMenu,
    menuProps({
      fields: [
        field({ key: 'ds', label: '数据集', group_key: 'g_exp', value_type: 'text' }),
        ...schema.fields,
        field({ key: 'orphan', label: '孤儿', group_key: 'g_gone', value_type: 'text' }),
      ],
      groups: [...schema.groups, groupOf('g_exp', '实验信息')],
    }),
  ).render();
  assert.deepEqual(
    nodes
      .filter((node) => node.type === 'h3' || node.props?.className === 'library-facet')
      .map((node) => (node.type === 'h3' ? `## ${content(node)}` : node.props['aria-label'])),
    [
      '文献标签',
      '主题',
      '评分',
      '孤儿',
      '## 期刊评价',
      '中科院分区',
      'JCR',
      'CCF',
      '## 实验信息',
      '数据集',
    ],
    'ungrouped fields first, then one headed section per group in group order',
  );
});
await finding('D4 (menus)', () => {
  const secret = field({
    key: 'secret',
    label: '内部等级',
    display_mode: 'hidden',
    options: options('甲'),
  });
  const filterNodes = mount(
    menus.LibraryFilterMenu,
    menuProps({ fields: [...schema.fields, secret] }),
  ).render();
  assert.equal(group(filterNodes, '内部等级'), undefined, 'hidden fields are not filters');
  const groupNodes = mount(menus.LibraryGroupMenu, {
    fields: [...schema.fields, secret],
    value: null,
    onChange() {},
  }).render();
  assert.ok(
    !groupNodes.some(
      (node) => node.props?.role === 'menuitemradio' && content(node).includes('内部等级'),
    ),
    'nor group-by choices',
  );
});
await finding('UI-5', () => {
  const nodes = mount(
    menus.LibraryFilterMenu,
    menuProps({ fields: [], groups: [], onManage: undefined }),
  ).render();
  assert.equal(
    byText(nodes, 'button', '管理字段…').props.disabled,
    true,
    'without a schema 管理字段… is disabled',
  );
});

// --- PaperLibrary / reader wiring (source level: the component is too large to mount here) ----
const read = (file) => readFileSync(new URL(file, import.meta.url), 'utf8');
// PaperLibrary and the modules it was split into (#36), read as one.
const library = [
  'PaperLibrary.tsx',
  'useLibraryView.ts',
  'LibraryFilterBar.tsx',
  'PaperList.tsx',
  'PaperRowMenu.tsx',
  'LibraryBatchBar.tsx',
]
  .map((file) => read(`../src/library/${file}`))
  .join('\n');
// The library stylesheets (paper-library.css and those split out of it in #38), read as one.
const css = readdirSync(new URL('../src/library/', import.meta.url))
  .filter((file) => file.endsWith('.css'))
  .map((file) => read(`../src/library/${file}`))
  .join('\n');
const mainTsx = read('../src/main.tsx');

assert.match(library, /<LibraryFilterMenu[\s\S]*?<LibraryGroupMenu/, '筛选 ▾ and 分组 ▾ menus');
assert.ok(
  library.indexOf('library-sort-select') < library.indexOf('<LibraryFilterMenu') &&
    library.indexOf('<LibraryGroupMenu') < library.indexOf('library-search-box'),
  'the menus sit between the sort select and the search box',
);
assert.match(library, /value=\{`field:\$\{field\.key\}`\}[\s\S]*?排序：\{fieldLabel\(field\)\}/);
assert.match(library, /raw\.startsWith\('field:'\)/, 'a stored field sort survives a reload');
assert.match(library, /matchesFieldFilters\(paper, /);
assert.match(library, /paperFieldSearchText\(item, fields\)/);
assert.match(library, /sortLibraryPapers\([\s\S]*?childrenByParent,\s*fields,?\s*\)/);
assert.match(library, /groupPapers\(filtered, groupBy, fields, verdictGrades\)/);
assert.match(library, /className="inbox-feed-group-head library-group-head"/);
assert.match(library, /aria-expanded=\{!collapsed\}/);
assert.match(library, /rowFieldDisplays\(paper, fields, groupFieldKey\)/);
assert.match(library, /const fieldMeta = fieldDisplays\.meta\.join\(' · '\);/);
assert.match(library, /\.\.\.fieldDisplays\.badges\.map/);
assert.match(library, /rowChips\.slice\(0, 2\)/, 'the two-chip row budget stays');
assert.doesNotMatch(
  library,
  /ROW_PSEUDO_TAG_PATTERNS|function isCleanPaperTag/,
  'tag cleaning lives in custom-fields.ts',
);
assert.match(
  library,
  /\(healthFilter \|\| query \|\| activeFieldFilters\.length > 0\) && \(\s*<div className="active-filter-strip">/,
);
const rowMenu = library.slice(library.indexOf('id="paper-row-popover"'));
assert.ok(
  rowMenu.indexOf('整理分类…') < rowMenu.indexOf('编辑字段…') &&
    rowMenu.indexOf('编辑字段…') < rowMenu.indexOf('合并为其他文献的子附件…'),
  '编辑字段… follows 整理分类… in the row menu',
);
const batchBar = library.slice(
  library.indexOf('className="library-batch-actions"'),
  library.indexOf('id="batch-bibtex-popover"'),
);
assert.ok(
  batchBar.includes('batch-secondary-btn') &&
    batchBar.indexOf('批量设置字段') > 0 &&
    batchBar.indexOf('批量设置字段') < batchBar.indexOf('批量删除'),
  '批量设置字段 comes before 批量删除',
);
assert.match(library, /<PaperFieldsDialog\s+paper=\{editingFieldsPaper\}/);
assert.match(library, /<BatchFieldsDialog\s+papers=\{selectedTopPapers\}/);
assert.match(library, /<CustomFieldsDialog\s+schema=\{fieldSchema\}/);
assert.match(
  css,
  /\.library-filter-popover\[popover\]\s*\{\s*--target-anchor: --library-filter-trigger;/,
);
assert.match(
  css,
  /\.library-group-popover\[popover\]\s*\{\s*--target-anchor: --library-group-trigger;/,
);
assert.match(
  mainTsx,
  /<ReaderOrganizationControl[\s\S]*?\/>\s*<PaperFieldsButton paper=\{activePaper\} onSaved=\{\(\) => void refresh\(\)\} \/>/,
  'the reader top bar has a 字段 button that refreshes the paper list after saving',
);

// --- Review round 1: PaperLibrary wiring and CSS (source level) -------------------------------
await finding('FL-9 / ACC-5 / A9', () => {
  assert.match(
    library,
    /<LibraryFilterMenu[\s\S]*?papers=\{scopedPapers\}/,
    'facet counts cover the collection, health and query scope',
  );
  assert.match(
    library,
    /const matched = scopedPapers\.filter\(\(paper\) =>\s*matchesFieldFilters\(paper, fieldsView\.filters, fields\)/,
    'field filters apply after the scope',
  );
});
await finding('FL-6 (wiring)', () => {
  assert.match(library, /const fields = fieldSchema\?\.fields \?\? FALLBACK_FIELDS;/);
});
await finding('ACC-4 (wiring)', () => {
  assert.match(library, /<LibraryFilterMenu[\s\S]*?groups=\{fieldSchema\?\.groups \?\? \[\]\}/);
});
await finding('UI-5 (wiring)', () => {
  assert.match(
    library,
    /onManage=\{fieldSchema \? \(\) => setShowFieldManager\(true\) : undefined\}/,
  );
});
await finding('D4 (sort select)', () => {
  assert.match(
    library,
    /const sortableFields = fields\.filter\(\s*\(field\) => field\.sortable && !field\.archived && field\.display_mode !== 'hidden',?\s*\)/,
  );
  assert.match(
    library,
    /const activeFieldFilters = fields\.filter\(\s*\(field\) => isFilterable\(field\)/,
  );
});
await finding('FL-3 (wiring)', () => {
  assert.match(
    library,
    /onToggleCheck=\{\(shiftKey\) =>\s*toggleRowSelection\(\s*lastCheckedIdRef,\s*setSelectedPaperIds,\s*visiblePapers\.map\(\(row\) => row\.id\),/,
    'Shift ranges follow the rows on screen and read the anchor before React runs the update',
  );
  assert.match(library, /flattenGroups\(paperGroups, /);
});
await finding('E2E-3', () => {
  assert.match(library, /<small className="ui-entity-subline paper-subline">/);
  assert.match(library, /className="paper-subline-fields"/);
  assert.doesNotMatch(library, /\.\.\.fieldDisplays\.meta/, 'field values are not ellipsised away');
  assert.match(
    css,
    /\.paper-subline-text,\s*\.paper-subline-fields\s*\{[^}]*text-overflow: ellipsis;/,
  );
  // Round-4 browser check: two max-content grid tracks share the line, so a short value (or a
  // short bibliography) always shows whole and a row without a value keeps the whole line.
  assert.match(
    css,
    /\.ui-entity-subline\.paper-subline\s*\{[^}]*display: grid;[^}]*grid-template-columns: minmax\(0, max-content\) minmax\(0, max-content\);/,
  );
});
await finding('R2-FE-1', () => {
  const rule = css.match(/\.paper-subline-text,\s*\.paper-subline-fields\s*\{[^}]*\}/)?.[0] ?? '';
  for (const part of ['min-width: 0;', 'overflow: hidden;', 'text-overflow: ellipsis;'])
    assert.ok(rule.includes(part), `both parts end in an ellipsis when the line is short: ${part}`);
  assert.doesNotMatch(rule, /max-width|white-space: pre/, 'no fixed cap; a newline keeps one line');
  assert.match(library, /\{bibMeta && '\\u00a0· '\}/, 'the separator keeps its leading space');
});
await finding('ACC-2 (wiring)', () => {
  assert.doesNotMatch(library, /collapsedGroups/, 'collapse state is not component-only');
  assert.match(
    library,
    /const collapsedKeys = \(groupBy && fieldsView\.collapsed\[groupBy\]\) \|\| \[\];/,
  );
  assert.match(library, /collapsed: \{ \.\.\.view\.collapsed, \[groupBy\]: next \}/);
});
await finding('E2E-1', () => {
  assert.doesNotMatch(
    css,
    /\.organized-papers \.library-filter input\s*\{/,
    'the search box width rule does not reach the facet checkboxes',
  );
  assert.match(css, /\.library-facet input\[type='checkbox'\]\s*\{[^}]*width: auto;/);
});
await finding('round 3: hidden tags stay out of the search box', () => {
  assert.doesNotMatch(
    library,
    /item\.tags \|\| \[\]\)\.join/,
    'tags reach the search text only through paperFieldSearchText, which skips hidden fields',
  );
  assert.match(library, /\$\{paperFieldSearchText\(item, fields\)\}/);
});
await finding('#23 item 7: a row shows the venue without HTML entities', () => {
  assert.match(library, /paper\.year,\s*paper\.venue_text \?\? paper\.venue,/);
  assert.match(
    library,
    /\$\{item\.venue_text \?\? item\.venue \?\? ''\}/,
    'R1-8: searched as shown',
  );
});
assert.deepEqual(failures, [], 'review round 1 checks');

console.log('Library field menus, dialogs and wiring passed');
