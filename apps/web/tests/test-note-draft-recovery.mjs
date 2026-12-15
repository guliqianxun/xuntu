import { positionPageLabel } from '../src/reader/pdf-positions.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

// Exercise the real note editor handlers with a minimal DOM and controllable storage.
class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.listeners = new Map();
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.dataset = {};
  }
  append(...children) {
    this.children.push(...children);
  }
  prepend(child) {
    this.children.unshift(child);
  }
  replaceChildren(...children) {
    this.children = children;
  }
  insertBefore(child, before) {
    this.children.splice(this.children.indexOf(before), 0, child);
  }
  setAttribute(name, value) {
    this.attributes[name] = value;
  }
  addEventListener(name, handler) {
    this.listeners.set(name, handler);
  }
  add(option) {
    if (!this.children.length) this.value = option.value;
    this.append(option);
  }
  querySelectorAll(selector) {
    const matches = (item) =>
      selector === '[role=alert]'
        ? item.attributes.role === 'alert'
        : selector
            .split(',')
            .map((part) => part.trim())
            .includes(item.tag);
    return this.children.flatMap((child) => [
      ...(matches(child) ? [child] : []),
      ...child.querySelectorAll(selector),
    ]);
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
  }
  click() {
    return this.onclick?.();
  }
}

let storageFailed = false;
const stored = new Map();
const statuses = [];
const windowListeners = new Map();
let responseGraph = {
  version: 1,
  notes: {},
  links: {},
  merges: {},
  revisions: {},
  anchors: {},
  outline: { roots: [], children: {} },
};
const requests = [];
const source = readFileSync(new URL('../src/knowledge/note-graph.js', import.meta.url), 'utf8');
const mountNoteGraph = runInNewContext(
  source
    .replace(/^import .*pdf-positions\.mjs';\n/m, '')
    .replace(/^import .*knowledge-client\.mjs';\n/m, '')
    .replace('export function mountNoteGraph', 'function mountNoteGraph') + '\nmountNoteGraph;',
  {
    positionPageLabel,
    document: { createElement: (tag) => new Element(tag) },
    Option: function (text, value) {
      const option = new Element('option');
      option.textContent = text;
      option.value = value;
      return option;
    },
    window: {
      addEventListener: (name, handler) => windowListeners.set(name, handler),
      removeEventListener: (name) => windowListeners.delete(name),
    },
    sessionStorage: {
      getItem: (key) => stored.get(key) || null,
      setItem: (key, value) => {
        if (storageFailed) throw new Error('quota exceeded');
        stored.set(key, value);
      },
      removeItem: (key) => stored.delete(key),
    },
    crypto: { randomUUID: () => 'note-draft-one' },
    AbortController,
    Blob,
    URL: { createObjectURL: () => 'blob:fixture', revokeObjectURL: () => {} },
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return { ok: true, json: async () => structuredClone(responseGraph) };
    },
  },
);
const root = new Element('root');
const graph = mountNoteGraph(root, {
  api: '/api/papers/fixture',
  project: 'fixture',
  actor: () => ({ id: 'local', kind: 'human' }),
  anchor: () => null,
  annotationRevision: () => 'pdf-r1',
  beforeAnchor: async () => {},
  onStatus: (status) => statuses.push(status),
});
await new Promise(setImmediate);
const button = (container, text) => {
  const found = container.querySelectorAll('button').find((item) => item.textContent === text);
  assert.ok(found, `Missing button: ${text}`);
  return found;
};
await button(root, '新建笔记').click();
const dialog = root.querySelector('dialog');
const form = dialog.querySelector('form');
const text = form.querySelector('textarea');
function edit(body) {
  text.value = body;
  form.listeners.get('input')({});
}
edit('Recoverable personal note');
assert.equal(statuses.at(-1).navigationBlocked, false);
assert.ok([...stored.values()].some((value) => value.includes('Recoverable personal note')));

storageFailed = true;
edit('Changes that cannot be recovered');
assert.equal(statuses.at(-1).busy, false);
assert.equal(statuses.at(-1).navigationBlocked, true);
let prevented = false;
dialog.listeners.get('cancel')({
  preventDefault: () => {
    prevented = true;
  },
});
assert.equal(prevented, true, 'Escape cannot discard the only copy of the changed note');
await button(dialog, '取消').click();
assert.equal(dialog.open, true, 'Cancel cannot discard an unexported failed-storage draft');
assert.equal(statuses.at(-1).navigationBlocked, true);
prevented = false;
windowListeners.get('beforeunload')({
  preventDefault: () => {
    prevented = true;
  },
});
assert.equal(prevented, true);

await button(dialog, '下载笔记草稿').click();
assert.equal(statuses.at(-1).navigationBlocked, false);
edit('Edited again after exporting');
assert.equal(statuses.at(-1).navigationBlocked, true);
storageFailed = false;
edit('Browser storage recovered');
assert.equal(statuses.at(-1).navigationBlocked, false);
await button(dialog, '取消').click();
assert.equal(dialog.open, false);
graph.destroy();
assert.equal(windowListeners.has('beforeunload'), false);
console.log(
  'Note draft recovery checks passed: storage failure, navigation/Escape/cancel protection, exact export, subsequent edits and recovered storage.',
);

const machineRoot = new Element('root');
let currentSnapshot = {
  type: 'highlight',
  text: 'Identical text',
  position: { pageIndex: 0, rects: [[10, 10, 50, 30]] },
  source_sha256: 'a'.repeat(64),
  xuntu_text_source: { kind: 'mineru_layout', layout_sha256: 'b'.repeat(64) },
};
let anchorSaves = 0;
const machineGraph = mountNoteGraph(machineRoot, {
  api: '/api/papers/machine-fixture',
  project: 'machine-fixture',
  actor: () => ({ id: 'local', kind: 'human' }),
  anchor: () => 'native',
  anchorSnapshot: () => structuredClone(currentSnapshot),
  annotationRevision: () => 'r1',
  beforeAnchor: async () => {
    anchorSaves++;
  },
});
await new Promise(setImmediate);
await button(machineRoot, '新建笔记').click();
const machineDialog = machineRoot.querySelector('dialog');
const machineForm = machineDialog.querySelector('form');
machineForm.querySelector('textarea').value = 'Keep this note draft';
currentSnapshot = {
  ...currentSnapshot,
  xuntu_text_source: { ...currentSnapshot.xuntu_text_source, layout_sha256: 'c'.repeat(64) },
};
machineForm.onsubmit({ preventDefault() {} });
await new Promise(setImmediate);
assert.equal(anchorSaves, 0, 'Changed machine source must block before linking current annotation');
assert.equal(machineDialog.open, true);
assert.equal(machineForm.querySelector('textarea').value, 'Keep this note draft');
assert.ok(
  machineRoot.querySelectorAll('[role=alert]').some((el) => el.textContent.includes('出处已变化')),
);
machineGraph.destroy();
console.log('PASS: note form preserves draft and blocks changed machine provenance');

const ordinaryNote = (id) => ({
  id,
  revision_id: `${id}-r1`,
  document_id: 'samples-fixture',
  body: `Synthetic note ${id}`,
  kind: 'context',
  status: 'draft',
  anchor_ids: [],
  citations: [],
  qualifiers: [],
});
responseGraph = {
  ...responseGraph,
  notes: {
    ordinary: ordinaryNote('ordinary'),
    second: ordinaryNote('second'),
    term: {
      ...ordinaryNote('term'),
      sample: { kind: 'term' },
      anchor_ids: ['fixed-anchor'],
    },
    fact: { ...ordinaryNote('fact'), sample: { kind: 'fact' } },
  },
  anchors: {
    'fixed-anchor': {
      text: 'A fixed synthetic excerpt',
      position: { pageIndex: 0, rects: [[10, 10, 50, 30]] },
    },
  },
  revisions: {
    'term-r1': {
      record_type: 'note',
      record_id: 'term',
      created_at: '2026-01-01T00:00:00Z',
      actor: { id: 'test-human' },
      payload: { body: 'Synthetic sample history' },
    },
  },
  // Repeated references must not restore the generic edit button either.
  outline: {
    roots: ['ordinary', 'second', 'term', 'fact'],
    children: { ordinary: [{ note_id: 'term', link_id: 'synthetic-link' }] },
  },
};
const sampleRoot = new Element('root');
const navigations = [];
const samplesGraph = mountNoteGraph(sampleRoot, {
  api: '/api/papers/samples-fixture',
  project: 'samples-fixture',
  actor: () => ({ id: 'local', kind: 'human' }),
  anchor: () => null,
  annotationRevision: () => 'pdf-r1',
  beforeAnchor: async () => {},
  navigate: (id, anchor) => {
    navigations.push({ id, anchor });
    return '';
  },
});
await new Promise(setImmediate);
const sampleDialog = sampleRoot.querySelector('dialog');
const cards = (id) =>
  sampleRoot.querySelectorAll('details').filter((item) => item.dataset.noteId === id);
for (const [id, label] of [
  ['term', '人工名词样例'],
  ['fact', '人工事实样例'],
]) {
  for (const card of cards(id)) {
    assert.ok(card.querySelectorAll('small').some((item) => item.textContent === label));
    assert.ok(card.querySelectorAll('p').some((item) => item.textContent.includes('「打样」')));
    assert.equal(card.querySelectorAll('input').length, 0, 'Samples cannot enter ordinary merging');
    assert.equal(
      card
        .querySelectorAll('button')
        .some((item) => ['编辑', '查看笔记'].includes(item.textContent)),
      false,
      'Neither primary nor repeated sample cards open the ordinary editor',
    );
  }
}
await button(cards('term')[0], '历史').click();
assert.ok(
  sampleDialog
    .querySelectorAll('p')
    .some((item) => item.textContent === 'Synthetic sample history'),
);
await button(sampleDialog, '关闭').click();
await button(cards('term')[0], '查看 PDF 出处').click();
assert.equal(navigations[0].id, 'fixed-anchor');
assert.equal(navigations[0].anchor.text, 'A fixed synthetic excerpt');

// Ordinary notes retain editing, saving and merge preview.
await button(cards('ordinary')[0], '编辑').click();
const ordinaryForm = sampleDialog.querySelector('form');
ordinaryForm.querySelector('textarea').value = 'Edited ordinary note';
ordinaryForm.onsubmit({ preventDefault() {} });
await new Promise(setImmediate);
assert.equal(sampleDialog.open, false);
const savedRequest = JSON.parse(requests.findLast((item) => item.method === 'PUT').body);
assert.equal(savedRequest.notes[0].id, 'ordinary');
assert.equal(savedRequest.notes[0].body, 'Edited ordinary note');
for (const id of ['ordinary', 'second']) {
  const check = cards(id)[0].querySelector('input');
  check.checked = true;
  check.onchange();
}
await button(sampleRoot, '合并所选').click();
assert.equal(sampleDialog.open, true);
assert.ok(button(sampleDialog, '保存合并预览'));
await button(sampleDialog, '取消').click();

// A refresh can reveal a selected record is a sample; keep the stale selection from posting.
responseGraph.notes.ordinary.sample = { kind: 'term' };
await button(sampleRoot, '刷新').click();
const writesBeforeMerge = requests.filter((item) => item.method !== 'GET').length;
await button(sampleRoot, '合并所选').click();
assert.equal(sampleDialog.open, false, 'A stale sample selection cannot open a merge preview');
assert.ok(
  sampleRoot
    .querySelectorAll('[role=alert]')
    .some((item) => item.textContent.includes('不能使用普通笔记合并')),
);
assert.equal(requests.filter((item) => item.method !== 'GET').length, writesBeforeMerge);

// Recovery of an old generic draft must also respect the newly loaded sample boundary.
stored.set(
  'xuntu:note-draft:/api/papers/samples-fixture:new',
  JSON.stringify({ recordId: 'term', body: 'A recovered ordinary draft', kind: 'context' }),
);
await button(sampleRoot, '新建笔记').click();
assert.equal(sampleDialog.open, false);
assert.ok(
  sampleRoot
    .querySelectorAll('[role=alert]')
    .some((item) => item.textContent.includes('「打样」标签中编辑')),
);
assert.equal(requests.filter((item) => item.method !== 'GET').length, writesBeforeMerge);
samplesGraph.destroy();
console.log(
  'PASS: manual samples keep history and PDF evidence without ordinary edit or merge actions',
);
