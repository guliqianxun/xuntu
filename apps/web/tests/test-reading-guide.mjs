import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as guideModule from '../src/guide/reading-guide.ts';
import * as exampleModule from '../src/guide/reading-guide-example.ts';
import * as graphModule from '../src/guide/reading-graph.ts';
import { resolveAnchorNavigation } from '../src/reader/pdf-anchor-policy.mjs';
import {
  activeOutlineId,
  buildTreeFromFlatHeadings,
  classifyHeadingLine,
  readPdfOutline,
  sectionAnnotationCounts,
  sectionMarks,
} from '../src/reader/pdf-outline.ts';
import { emptyGuide, blankClaim, readGuide, guideMarkdown } from '../src/guide/reading-guide.ts';
import { initialGuide } from '../src/guide/reading-guide-example.ts';

const sha = 'bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697';
const example = initialGuide(sha, 15);
assert.equal(example.example, true);
assert.equal(initialGuide('another-pdf', 15).example, false, 'Examples never leak to other PDFs');
assert.equal(initialGuide(sha, 14).example, false, 'Page links require the matching PDF');
const restored = readGuide(JSON.stringify(example), sha, 15);
assert.deepEqual(restored, example);
assert.throws(() => readGuide(JSON.stringify(example), 'another-pdf', 15));
assert.throws(() => readGuide(JSON.stringify(example), sha, 3));
assert.throws(() => readGuide('{broken', sha, 15));

const guide = emptyGuide('my-pdf');
const claim = blankClaim(2);
claim.title = 'My scoped claim';
claim.statement = 'The effect holds under condition A.';
claim.reflection = 'Check the baseline.';
claim.relations.push({
  id: 'evidence',
  title: 'Table 2',
  kind: 'limits',
  explanation: 'Only condition A was evaluated.',
  origin: 'reader',
  source: { page: 3, quote: 'Original passage', position: { pageIndex: 2, rects: [[1, 2, 3, 4]] } },
});
guide.claims.push(claim);
const saved = readGuide(JSON.stringify(guide), 'my-pdf', 4);
assert.deepEqual(saved.claims[0].relations[0].source.position, claim.relations[0].source.position);
const exported = guideMarkdown('My paper', saved);
assert.match(exported, /限定结论.*PDF 第 3 页/);
assert.match(exported, /Original passage/);
assert.match(exported, /Check the baseline/);
assert.match(exported, /PDF SHA-256: my-pdf/);
assert.doesNotMatch(exported, /预先编写/);
const invalid = structuredClone(guide);
invalid.claims[0].relations[0].source.position.pageIndex = 0;
assert.throws(
  () => readGuide(JSON.stringify(invalid), 'my-pdf', 4),
  'A source cannot point to a different page than its annotation',
);
invalid.claims[0].relations[0].source.position.pageIndex = 2;
invalid.claims[0].relations[0].kind = 'proves';
assert.throws(
  () => readGuide(JSON.stringify(invalid), 'my-pdf', 4),
  'Unknown semantic relations are rejected',
);
console.log(
  'Reading guide: source isolation, annotation anchors, recovery validation, and structured export passed.',
);

const { sourceFromAnnotation, appendSources, organizeFramework } =
  await import('../src/guide/reading-guide.ts');
const { enrichExampleSources } = await import('../src/guide/reading-guide-example.ts');
const parts = [
  {
    id: 'part-1',
    type: 'highlight',
    text: 'First page',
    position: { pageIndex: 0, rects: [[1, 2, 30, 40]] },
  },
  {
    id: 'part-2',
    type: 'highlight',
    text: 'Second page',
    position: { pageIndex: 1, rects: [[1, 2, 30, 40]] },
  },
];
const selected = parts.map(sourceFromAnnotation);
parts[0].position.rects[0][0] = 999;
assert.equal(selected[0].position.rects[0][0], 1);
const annotated = sourceFromAnnotation({
  id: 'saved-highlight',
  type: 'highlight',
  text: 'Saved annotation',
  position: { pageIndex: 2, rects: [[1, 2, 30, 40]] },
});
assert.equal(annotated.annotationId, 'saved-highlight');
const linked = {
  ...guide,
  sources: {
    'framework:problem': appendSources(selected, selected),
    'claim:test:formula': [annotated],
  },
};
assert.equal(
  linked.sources['framework:problem'].length,
  2,
  'Repeated linking deduplicates sources',
);
assert.deepEqual(readGuide(JSON.stringify(linked), 'my-pdf', 4).sources, linked.sources);
assert.match(guideMarkdown('Paper', linked), /Second page/);
linked.sources['framework:problem'][0].position.rects.push([1, 2, NaN, 4]);
assert.throws(
  () => readGuide(JSON.stringify(linked), 'my-pdf', 4),
  'Reject partial corrupt geometry instead of dropping rectangles',
);
const legacy = initialGuide(sha, 15);
delete legacy.sources;
for (const c of legacy.claims) {
  c.source = { page: c.source.page };
  for (const r of c.relations) r.source = { page: r.source.page };
}
legacy.framework.gap = 'My custom reading';
const enriched = enrichExampleSources(legacy, 15);
assert.equal(
  enriched.sources['framework:gap'],
  undefined,
  'Do not attach example evidence to user edits',
);
assert.ok(enriched.claims[0].relations[0].source.position);
enriched.sources['framework:problem'] = [];
assert.deepEqual(
  enrichExampleSources(enriched, 15).sources['framework:problem'],
  [],
  'Do not restore links a reader removed',
);
console.log(
  'Reading sources: multi-part selection, annotation identity, field links, legacy enrichment and corrupt geometry checks passed.',
);

// Legacy paper-wide records remain readable before assignment to arguments.
const oldGuide = structuredClone(example);
delete oldGuide.argumentNotes;
delete oldGuide.frameworkChecks;
delete oldGuide.frameworkComparisons;
for (const key of Object.keys(oldGuide.sources)) {
  if (key.startsWith('framework-check:') || key.startsWith('framework-compare:'))
    delete oldGuide.sources[key];
}
oldGuide.framework.problem = 'My existing problem statement';
oldGuide.recall = 'My existing synthesis';
const upgraded = enrichExampleSources(readGuide(JSON.stringify(oldGuide), sha, 15), 15);
assert.equal(upgraded.framework.problem, oldGuide.framework.problem);
assert.equal(upgraded.recall, oldGuide.recall);
assert.equal(upgraded.frameworkComparisons.length, 3);
assert.equal(upgraded.frameworkChecks.alternatives.attribution, 'question');
assert.ok(upgraded.sources['framework-check:alternatives'][0].position);
assert.deepEqual(readGuide(JSON.stringify(upgraded), sha, 15), upgraded);
upgraded.frameworkChecks.premises.text = '';
upgraded.frameworkChecks.tests.text = 'My proposed falsification test';
upgraded.frameworkComparisons = [];
const again = enrichExampleSources(upgraded, 15);
assert.equal(again.frameworkChecks.premises.text, '');
assert.equal(again.frameworkChecks.tests.text, 'My proposed falsification test');
assert.deepEqual(again.frameworkComparisons, [], 'Do not restore comparisons a reader removed');
const custom = emptyGuide('different-paper');
assert.equal(custom.frameworkChecks.premises.text, '');
assert.deepEqual(custom.frameworkComparisons, []);
const plainLegacy = structuredClone(custom);
delete plainLegacy.frameworkChecks;
delete plainLegacy.frameworkComparisons;
assert.deepEqual(readGuide(JSON.stringify(plainLegacy), 'different-paper', 5), plainLegacy);
const badReview = structuredClone(example);
badReview.frameworkChecks.tests.attribution = 'verified';
assert.throws(() => readGuide(JSON.stringify(badReview), sha, 15));
const duplicateCompare = structuredClone(example);
duplicateCompare.frameworkComparisons.push(duplicateCompare.frameworkComparisons[0]);
assert.throws(() => readGuide(JSON.stringify(duplicateCompare), sha, 15));
const output = guideMarkdown('Attention', example);
assert.doesNotMatch(output, /### (顺向梳理|反向检验|横向对比)/);
const parallelStart = output.indexOf('### 论点：减少位置间的顺序计算');
const translationStart = output.indexOf('### 论点：在翻译任务中检验结果');
const parallelArgument = output.slice(parallelStart, translationStart);
assert.match(parallelArgument, /比较 · 每层顺序操作/);
assert.match(parallelArgument, /成立前提/);
assert.match(parallelArgument, /适用边界/);
assert.match(parallelArgument, /待做检验/);
assert.match(parallelArgument, /原文区域坐标/);
assert.doesNotMatch(parallelArgument, /25.16 BLEU/);
const translationArgument = output.slice(translationStart, output.indexOf('## 2. Relations'));
assert.match(translationArgument, /25.16 BLEU/);
assert.match(translationArgument, /替代解释/);
assert.match(translationArgument, /性质：待检验问题/);
assert.match(translationArgument, /比较能说明什么（读者推断）/);
assert.match(translationArgument, /可比条件与差异/);

const legacyIntegrated = structuredClone(example);
delete legacyIntegrated.argumentNotes;
for (const row of legacyIntegrated.frameworkComparisons) delete row.claimId;
legacyIntegrated.frameworkChecks.premises.text = 'My own premise about a different claim';
legacyIntegrated.frameworkComparisons[0].judgement = 'My own comparison';
legacyIntegrated.sources['framework-check:premises'] = [annotated];
const organized = enrichExampleSources(legacyIntegrated, 15);
const moved = organized.argumentNotes.find((note) => note.kind === 'premises');
assert.equal(moved.text, 'My own premise about a different claim');
assert.equal(moved.claimId, undefined, 'Do not guess ownership of edited legacy notes');
assert.deepEqual(organized.sources[`argument-note:${moved.id}`], [annotated]);
assert.equal(organized.frameworkComparisons[0].claimId, undefined);
assert.equal(organized.frameworkComparisons[1].claimId, 'parallelism');
assert.equal(
  organized.argumentNotes.find((note) => note.kind === 'alternatives').claimId,
  'translation',
);
assert.deepEqual(readGuide(JSON.stringify(organized), sha, 15), organized);
assert.deepEqual(enrichExampleSources(organized, 15), organized, 'Organization is idempotent');
// Assignment moves the narrative, while preserving the same source identity.
moved.claimId = 'architecture';
const assigned = readGuide(JSON.stringify(organized), sha, 15);
const assignedText = guideMarkdown('Attention', assigned);
assert.ok(assignedText.indexOf(moved.text) < assignedText.indexOf('### 论点：减少位置间'));
assert.match(assignedText, /Saved annotation/);
organized.argumentNotes = [];
assert.deepEqual(
  enrichExampleSources(organized, 15).argumentNotes,
  [],
  'Removed notes never return',
);
const ordinary = emptyGuide('different-paper');
ordinary.frameworkChecks.boundaries.text = 'Only within the observed setting';
assert.equal(organizeFramework(ordinary).argumentNotes[0].claimId, undefined);
const invalidOwnership = structuredClone(example);
invalidOwnership.argumentNotes[0].claimId = 'missing-claim';
assert.throws(() => readGuide(JSON.stringify(invalidOwnership), sha, 15));
invalidOwnership.argumentNotes = structuredClone(example.argumentNotes);
invalidOwnership.argumentNotes.push(invalidOwnership.argumentNotes[0]);
assert.throws(() => readGuide(JSON.stringify(invalidOwnership), sha, 15));
const invalidComparisonOwner = structuredClone(example);
invalidComparisonOwner.frameworkComparisons[0].claimId = 'missing-claim';
assert.throws(() => readGuide(JSON.stringify(invalidComparisonOwner), sha, 15));
console.log(
  'Argument framework: conservative migration, source preservation, claim ownership, deletion recovery, and integrated export passed.',
);

// Exercise the production sidebar, including controlled tab navigation and the
// persisted manual draft. Hidden panels must remain mounted for their graph refs.
const componentSource = ts.transpileModule(
  readFileSync(new URL('../src/guide/ReadingGuide.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
function componentElements(node, visibleOnly = false) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap((item) => componentElements(item, visibleOnly));
  if (visibleOnly && node.props?.hidden) return [];
  return [node, ...componentElements(node.props?.children, visibleOnly)];
}
function nodeText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (Array.isArray(node)) return node.map(nodeText).join('');
  if (typeof node !== 'object') return String(node);
  return nodeText(node.props?.children);
}
function mountGuide() {
  const manual = emptyGuide('component-pdf');
  manual.claims.push(blankClaim(1));
  const slots = [];
  const protections = [];
  const focused = [];
  let cursor = 0;
  let effects = [];
  let tab = 'details';
  let failStorage = false;
  let stored = JSON.stringify(manual);
  const useEffect = (effect, dependencies) => {
    const index = cursor++;
    if (slots[index]?.dependencies.every((value, i) => Object.is(value, dependencies[i]))) return;
    effects.push(() => {
      slots[index]?.cleanup?.();
      slots[index] = { dependencies, cleanup: effect() };
    });
  };
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  runInNewContext(componentSource, {
    exports,
    structuredClone,
    document: { addEventListener() {}, removeEventListener() {} },
    window: { addEventListener() {}, removeEventListener() {} },
    localStorage: {
      getItem: () => stored,
      setItem: (_key, value) => {
        if (failStorage) throw new Error('storage full');
        stored = value;
      },
    },
    require: (name) => {
      if (name === 'react')
        return {
          useState(initial) {
            const index = cursor++;
            if (!(index in slots))
              slots[index] = typeof initial === 'function' ? initial() : initial;
            return [
              slots[index],
              (value) => (slots[index] = typeof value === 'function' ? value(slots[index]) : value),
            ];
          },
          useRef: (initial) => (slots[cursor++] ??= { current: initial }),
          useMemo: (factory) => factory(),
          useEffect,
          useLayoutEffect: useEffect,
        };
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name === './reading-guide') return guideModule;
      if (name === './reading-guide-example') return exampleModule;
      if (name === './reading-graph') return graphModule;
      if (name === './ReadingSourcePreview') return { ReadingSourcePreview: 'source-preview-stub' };
      if (name === './ArrangeMenu') return { ArrangeMenu: 'arrange-menu-stub' };
      if (name === './FrameworkReview') return { FrameworkReview: 'framework-stub' };
      if (name === './ReadingRelationGraph') return { ReadingRelationGraph: 'relation-graph-stub' };
      if (name === '../reader/ReaderIcon') return { ReaderIcon: 'icon-stub' };
      if (name === '../app/usage') return { track: () => {} };
      if (name === '../app/SendToCanvas') return { askSendToCanvas: () => {} };
      throw new Error(`Unexpected reading sidebar dependency ${name}`);
    },
  });
  return {
    protections,
    focused,
    failSaving: () => (failStorage = true),
    render(nextTab = tab) {
      tab = nextTab;
      cursor = 0;
      effects = [];
      const tree = exports.ReadingGuide({
        paperId: 'component-paper',
        sourceSha256: 'component-pdf',
        title: 'Component paper',
        pageCount: 4,
        page: 1,
        tab,
        onTabChange: (next) => (tab = next),
        onClose() {},
        onOpenSource() {},
        onProtectionChange: (blocked) => protections.push(blocked),
        pdf: null,
      });
      effects.forEach((effect) => effect());
      const nodes = componentElements(tree);
      for (const node of nodes.filter((item) => item.props.role === 'tab'))
        node.props.ref({ focus: () => focused.push(node.props.id) });
      return { nodes, visible: componentElements(tree, true) };
    },
  };
}
const tabsIn = (view) => view.visible.filter((node) => node.props.role === 'tab');
const activeTabIn = (view) => tabsIn(view).find((node) => node.props['aria-selected']).props.id;
function pressTab(view, id, key) {
  let prevented = false;
  tabsIn(view)
    .find((node) => node.props.id === `reading-tab-${id}`)
    .props.onKeyDown({ key, preventDefault: () => (prevented = true) });
  assert.equal(prevented, true);
}
const ordinarySidebar = mountGuide();
let view = ordinarySidebar.render();
assert.deepEqual(tabsIn(view).map(nodeText), ['框架', '关系', '细节']);
pressTab(view, 'details', 'ArrowRight');
assert.equal(activeTabIn(ordinarySidebar.render()), 'reading-tab-framework');
pressTab(ordinarySidebar.render(), 'framework', 'ArrowLeft');
assert.equal(activeTabIn(ordinarySidebar.render()), 'reading-tab-details');
pressTab(ordinarySidebar.render('framework'), 'framework', 'End');
assert.equal(activeTabIn(ordinarySidebar.render()), 'reading-tab-details');
assert.equal(activeTabIn(ordinarySidebar.render('unknown')), 'reading-tab-framework');
assert.equal(tabsIn(mountGuide().render()).length, 3);

const statementField = (current) =>
  current.nodes.find((node) => node.type === 'textarea' && node.props['aria-label'] === '完整陈述');
view = ordinarySidebar.render('details');
statementField(view).props.onChange({ target: { value: 'My retained manual claim' } });
view = ordinarySidebar.render('framework');
assert.ok(view.nodes.some((node) => node.type === 'relation-graph-stub'));
assert.deepEqual(
  view.visible.filter((node) => node.props.role === 'tabpanel').map((node) => node.props.id),
  ['reading-panel-framework'],
);
pressTab(view, 'framework', 'Home');
assert.equal(activeTabIn(ordinarySidebar.render()), 'reading-tab-framework');
pressTab(ordinarySidebar.render(), 'framework', 'End');
assert.equal(activeTabIn(ordinarySidebar.render()), 'reading-tab-details');
view = ordinarySidebar.render('details');
assert.equal(statementField(view).props.value, 'My retained manual claim');
ordinarySidebar.failSaving();
statementField(view).props.onChange({ target: { value: 'Unsaved manual draft' } });
view = ordinarySidebar.render('framework');
assert.equal(
  ordinarySidebar.protections.at(-1),
  true,
  'changing tabs does not release draft protection',
);
assert.ok(
  view.visible.some((node) => node.props.role === 'alert' && /无法保存/.test(nodeText(node))),
);
assert.equal(statementField(ordinarySidebar.render('details')).props.value, 'Unsaved manual draft');
console.log(
  'Reading synthesis tabs: keyboard navigation, mounted panels and draft protection passed',
);

// Remote SQLite persistence & automatic localStorage migration tests
const { collectLegacyLocalGuides, LEGACY_GUIDE_PREFIX, GUIDE_DRAFT_PREFIX } = guideModule;
const legacyManual = emptyGuide('remote-sha');
legacyManual.recall = 'Migrated from browser localStorage';
legacyManual.claims.push(blankClaim(1));
const demoEntry = initialGuide(sha, 15);
const fakeMap = new Map([
  [`${LEGACY_GUIDE_PREFIX}paper-a:remote-sha`, JSON.stringify(legacyManual)],
  [`${LEGACY_GUIDE_PREFIX}demo-paper:${sha}`, JSON.stringify(demoEntry)],
  ['unrelated-key', 'ignore'],
]);
const fakeStorage = {
  get length() {
    return fakeMap.size;
  },
  key: (index) => Array.from(fakeMap.keys())[index] ?? null,
  getItem: (key) => fakeMap.get(key) ?? null,
  setItem: (key, value) => fakeMap.set(key, String(value)),
  removeItem: (key) => fakeMap.delete(key),
};
const collected = collectLegacyLocalGuides(fakeStorage);
assert.equal(collected.length, 1, 'Only non-example valid legacy guides are collected');
assert.equal(collected[0].paperId, 'paper-a');

let serverState = { exists: false, version: 0, updated_at: null, guide: null };
const fetchCalls = [];
let rejectPut = false;
async function mockFetch(url, init = {}) {
  const method = init.method || 'GET';
  fetchCalls.push({ url, method, body: init.body ? JSON.parse(init.body) : null });
  if (url === '/api/reading-guides/migrate' && method === 'POST') {
    return {
      ok: true,
      status: 200,
      json: async () => ({ migrated: [], already_exists: [], skipped: [] }),
    };
  }
  if (url === '/api/papers/paper-a/reading-guide' && method === 'GET') {
    return { ok: true, status: 200, json: async () => structuredClone(serverState) };
  }
  if (url === '/api/papers/paper-a/reading-guide' && method === 'PUT') {
    if (rejectPut) {
      return {
        ok: false,
        status: 409,
        statusText: 'Conflict',
        json: async () => ({ detail: '研读框架已在其他窗口更新' }),
      };
    }
    const payload = JSON.parse(init.body);
    assert.equal(payload.base_version, serverState.version);
    serverState = {
      exists: true,
      version: serverState.version + 1,
      updated_at: 1700000000,
      guide: payload.guide,
    };
    return { ok: true, status: 200, json: async () => structuredClone(serverState) };
  }
  throw new Error(`Unexpected fetch ${method} ${url}`);
}

{
  const remoteSlots = [];
  const remoteProtections = [];
  let rCursor = 0;
  let rEffects = [];
  const rExports = {};
  const rUseEffect = (effect, dependencies) => {
    const index = rCursor++;
    if (remoteSlots[index]?.dependencies.every((value, i) => Object.is(value, dependencies[i])))
      return;
    rEffects.push(() => {
      remoteSlots[index]?.cleanup?.();
      remoteSlots[index] = { dependencies, cleanup: effect() };
    });
  };
  const rJsx = (type, props) => ({ type, props });
  runInNewContext(componentSource, {
    exports: rExports,
    structuredClone,
    AbortController,
    document: { addEventListener() {}, removeEventListener() {} },
    window: { addEventListener() {}, removeEventListener() {}, fetch: mockFetch },
    localStorage: fakeStorage,
    require: (name) => {
      if (name === 'react')
        return {
          useState(initial) {
            const index = rCursor++;
            if (!(index in remoteSlots))
              remoteSlots[index] = typeof initial === 'function' ? initial() : initial;
            return [
              remoteSlots[index],
              (value) =>
                (remoteSlots[index] =
                  typeof value === 'function' ? value(remoteSlots[index]) : value),
            ];
          },
          useRef: (initial) => (remoteSlots[rCursor++] ??= { current: initial }),
          useMemo: (factory) => factory(),
          useEffect: rUseEffect,
          useLayoutEffect: rUseEffect,
        };
      if (name === 'react/jsx-runtime') return { jsx: rJsx, jsxs: rJsx, Fragment: 'fragment' };
      if (name === './reading-guide') return guideModule;
      if (name === './reading-guide-example') return exampleModule;
      if (name === './reading-graph') return graphModule;
      if (name === './ReadingSourcePreview') return { ReadingSourcePreview: 'source-preview-stub' };
      if (name === './ArrangeMenu') return { ArrangeMenu: 'arrange-menu-stub' };
      if (name === './FrameworkReview') return { FrameworkReview: 'framework-stub' };
      if (name === './ReadingRelationGraph') return { ReadingRelationGraph: 'relation-graph-stub' };
      if (name === '../reader/ReaderIcon') return { ReaderIcon: 'icon-stub' };
      if (name === '../app/usage') return { track: () => {} };
      if (name === '../app/SendToCanvas') return { askSendToCanvas: () => {} };
      throw new Error(`Unexpected dependency ${name}`);
    },
  });
  const renderRemote = (tabName = 'details') => {
    rCursor = 0;
    rEffects = [];
    const tree = rExports.ReadingGuide({
      paperId: 'paper-a',
      sourceSha256: 'remote-sha',
      title: 'Remote paper',
      pageCount: 4,
      page: 1,
      tab: tabName,
      onTabChange() {},
      onClose() {},
      onOpenSource() {},
      onProtectionChange: (blocked) => remoteProtections.push(blocked),
      pdf: null,
    });
    rEffects.forEach((fn) => fn());
    return { nodes: componentElements(tree), visible: componentElements(tree, true) };
  };

  renderRemote();
  await new Promise((resolve) => setTimeout(resolve, 20));
  let remoteView = renderRemote();
  assert.equal(serverState.version, 1, 'Legacy localStorage guide auto-migrated to SQLite');
  assert.equal(serverState.guide.recall, 'Migrated from browser localStorage');
  assert.equal(
    fakeStorage.getItem(`${LEGACY_GUIDE_PREFIX}paper-a:remote-sha`),
    null,
    'Migrated legacy key is cleaned up after SQLite commit',
  );
  assert.equal(fakeStorage.getItem(`${GUIDE_DRAFT_PREFIX}paper-a:remote-sha`), null);

  // Subsequent edit increments CAS base_version cleanly
  statementField(remoteView).props.onChange({ target: { value: 'Saved directly to SQLite v2' } });
  await new Promise((resolve) => setTimeout(resolve, 20));
  remoteView = renderRemote();
  assert.equal(serverState.version, 2);
  assert.equal(serverState.guide.claims[0].statement, 'Saved directly to SQLite v2');

  // Simulated 409 conflict retains recovery draft and enables unload protection
  rejectPut = true;
  statementField(remoteView).props.onChange({ target: { value: 'Protected on conflict' } });
  await new Promise((resolve) => setTimeout(resolve, 20));
  renderRemote();
  assert.equal(remoteProtections.at(-1), true);
  assert.ok(fakeStorage.getItem(`${GUIDE_DRAFT_PREFIX}paper-a:remote-sha`));

  // Reloading writes the draft over the copy that moved on, but not over the notes it gained
  const reopen = async () => {
    remoteSlots.length = 0;
    renderRemote();
    await new Promise((resolve) => setTimeout(resolve, 20));
    renderRemote();
  };
  const note = { kind: 'observation', title: '', attribution: 'inference', createdAt: 1 };
  const carried = { ...note, id: 'carried', body: 'Carried over by the upgrade' };
  serverState.version += 1;
  serverState.guide = { ...serverState.guide, inbox: [carried] };
  rejectPut = false;
  await reopen();
  assert.equal(serverState.guide.claims[0].statement, 'Protected on conflict');
  assert.deepEqual(serverState.guide.inbox, [carried]);

  // A draft made from the copy that is still the saved one is right about everything it left out
  const draftKey = `${GUIDE_DRAFT_PREFIX}paper-a:remote-sha`;
  assert.equal(fakeStorage.getItem(`${draftKey}:base`), null, 'Saved: nothing left to recover');
  fakeStorage.setItem(draftKey, JSON.stringify({ ...serverState.guide, inbox: [] }));
  fakeStorage.setItem(`${draftKey}:base`, String(serverState.version));
  await reopen();
  assert.deepEqual(serverState.guide.inbox, [], 'A note deleted while offline stays deleted');
}
console.log(
  'Reading guide SQLite persistence: legacy localStorage auto-migration, CAS single-flight saves, and conflict recovery passed.',
);

// Three-State Excerpt Lifecycle: Mutable Highlight -> Draft Evidence Ref -> Confirmed Anchor
const { syncDraftSourcesWithAnnotations, pinSourceAtField } = guideModule;
const liveHighlight = {
  id: 'hl-mutable',
  type: 'highlight',
  text: 'Half sentence',
  color: '#ffd400',
  sortIndex: '00000|1',
  position: { pageIndex: 0, rects: [[10, 20, 90, 34]] },
};
let lifecycleGuide = emptyGuide('remote-sha');
const lifecycleClaim = blankClaim(1);
const draftRef = sourceFromAnnotation(liveHighlight);
lifecycleClaim.source = draftRef;
lifecycleGuide.claims.push(lifecycleClaim);
lifecycleGuide.sources = {
  [`claim:${lifecycleClaim.id}:statement`]: [draftRef],
  'framework:problem': [structuredClone(draftRef)],
};

// State 2: Draft Ref tracks live highlight boundary adjustments automatically
const expandedHighlight = {
  ...liveHighlight,
  text: 'Half sentence expanded to full sentence.',
  position: { pageIndex: 0, rects: [[10, 20, 210, 34]] },
};
assert.equal(
  syncDraftSourcesWithAnnotations(lifecycleGuide, [liveHighlight]),
  lifecycleGuide,
  'Unchanged live highlights return the exact same guide reference',
);
lifecycleGuide = syncDraftSourcesWithAnnotations(lifecycleGuide, [expandedHighlight]);
assert.equal(lifecycleGuide.claims[0].source.quote, 'Half sentence expanded to full sentence.');
assert.equal(
  lifecycleGuide.sources['framework:problem'][0].quote,
  'Half sentence expanded to full sentence.',
);

// State 3: Confirm/Pin freezes ONLY the confirmed field into an immutable Confirmed Anchor
const pinnedId = 'anchor:' + 'c'.repeat(64);
lifecycleGuide = pinSourceAtField(
  lifecycleGuide,
  `claim:${lifecycleClaim.id}:statement`,
  0,
  [lifecycleGuide.claims[0].source],
  {
    anchor_id: pinnedId,
    pinned_at: 1700000123,
  },
);
assert.equal(lifecycleGuide.claims[0].source.evidenceState, 'confirmed');
assert.equal(lifecycleGuide.claims[0].source.anchorId, pinnedId);
assert.equal(
  lifecycleGuide.sources['framework:problem'][0].evidenceState,
  undefined,
  'Unpinned draft references on other fields remain mutable',
);

// Further edits or deletion of live highlight update ONLY draft refs, never Confirmed Anchors
const rewrittenHighlight = {
  ...expandedHighlight,
  text: 'Completely rewritten third version.',
  position: { pageIndex: 1, rects: [[30, 50, 160, 65]] },
};
const afterRewrite = syncDraftSourcesWithAnnotations(lifecycleGuide, [rewrittenHighlight]);
assert.equal(
  afterRewrite.claims[0].source.quote,
  'Half sentence expanded to full sentence.',
  'Confirmed Anchor quote never mutates when original highlight changes',
);
assert.equal(afterRewrite.claims[0].source.page, 1);
assert.equal(
  afterRewrite.sources['framework:problem'][0].quote,
  'Completely rewritten third version.',
  'Draft ref continues following mutable highlight',
);
assert.equal(afterRewrite.sources['framework:problem'][0].page, 2);

// Navigation against deleted or modified highlight renders frozen Confirmed Anchor as historical overlay
const confirmedSrc = afterRewrite.claims[0].source;
const navAfterModify = resolveAnchorNavigation(
  {
    type: 'highlight',
    native_annotation_id: confirmedSrc.annotationId,
    position: confirmedSrc.position,
    text: confirmedSrc.quote,
    source_sha256: 'remote-sha',
  },
  [rewrittenHighlight],
  'remote-sha',
);
assert.equal(navAfterModify.kind, 'historical');
const navAfterDelete = resolveAnchorNavigation(
  {
    type: 'highlight',
    native_annotation_id: confirmedSrc.annotationId,
    position: confirmedSrc.position,
    text: confirmedSrc.quote,
    source_sha256: 'remote-sha',
  },
  [],
  'remote-sha',
);
assert.equal(navAfterDelete.kind, 'historical');
assert.match(guideMarkdown('Paper', afterRewrite), /出处已锁定/);
console.log(
  'Three-state excerpt lifecycle: mutable highlight resize, draft live-sync, confirmed anchor immutability, and post-delete historical navigation passed.',
);

// PDF Outline extraction (embedded XYZ + heuristic fallback) and Reading-First progressive sidebar
assert.equal(classifyHeadingLine('Abstract', 11, 10), 0);
assert.equal(classifyHeadingLine('1 Introduction', 12, 10), 0);
assert.equal(classifyHeadingLine('2.1 Multi-modal Velocity Field', 10.5, 10), 1);
assert.equal(classifyHeadingLine('Figure 2: Architecture overview', 11, 10), null);
assert.equal(
  classifyHeadingLine(
    'This is an ordinary body sentence ending with a period that should never be a heading.',
    10,
    10,
  ),
  null,
);

const outlineTree = buildTreeFromFlatHeadings([
  { title: '1 Introduction', page: 1, fraction: 0.2, level: 0 },
  { title: '2 Methodology', page: 3, fraction: 0.1, level: 0 },
  { title: '2.1 Velocity Field', page: 3, fraction: 0.55, level: 1 },
  { title: '3 Experiments', page: 6, fraction: 0.15, level: 0 },
]);
assert.equal(outlineTree.length, 3);
assert.equal(outlineTree[1].children.length, 1);
assert.equal(activeOutlineId(outlineTree, 4), 'sec-3');
const secCounts = sectionAnnotationCounts(
  outlineTree,
  [
    {
      id: 'a1',
      type: 'highlight',
      color: '#ffd400',
      sortIndex: '0',
      position: { pageIndex: 3, rects: [[1, 2, 10, 20]] },
    },
  ],
  10,
);
assert.equal(secCounts.get('sec-2'), 1);
assert.equal(secCounts.get('sec-3'), 1);
// Every mark sits under the deepest section it falls in, in reading order.
const mark = (id, pageIndex, sortIndex) => ({
  id,
  type: 'highlight',
  color: '#ffd400',
  sortIndex,
  position: { pageIndex, rects: [[1, 2, 10, 20]] },
});
const secMarks = sectionMarks(outlineTree, [
  mark('late', 6, '2'),
  mark('b', 3, '1'),
  mark('a', 3, '0'),
  mark('cover', 0, '0'),
]);
assert.deepEqual(
  [...secMarks].map(([id, list]) => [id, list.map((item) => item.id)]),
  [
    ['sec-1', ['cover']],
    ['sec-3', ['a', 'b']],
    ['sec-4', ['late']],
  ],
);

const embeddedPdf = {
  numPages: 10,
  getOutline: async () => [
    {
      title: '1 Introduction',
      dest: [{ ref: 1 }, { name: 'XYZ' }, 50, 600, null],
      items: [],
    },
  ],
  getPageIndex: async () => 0,
  getPage: async () => ({ getViewport: () => ({ height: 800 }) }),
};
const embeddedOutline = await readPdfOutline(embeddedPdf);
assert.equal(embeddedOutline.source, 'embedded');
assert.equal(embeddedOutline.nodes[0].page, 1);
assert.ok(embeddedOutline.nodes[0].fraction > 0.2 && embeddedOutline.nodes[0].fraction < 0.3);

// Verify progressive Reading-First sidebar hides synthesis chrome until expanded
{
  const pSlots = [];
  let pCursor = 0;
  let pEffects = [];
  let currentTab = 'outline';
  const pExports = {};
  const pUseEffect = (effect, deps) => {
    const idx = pCursor++;
    if (pSlots[idx]?.deps.every((v, i) => Object.is(v, deps[i]))) return;
    pEffects.push(() => {
      pSlots[idx]?.cleanup?.();
      pSlots[idx] = { deps, cleanup: effect() };
    });
  };
  const pJsx = (type, props) => ({ type, props });
  runInNewContext(componentSource, {
    exports: pExports,
    structuredClone,
    document: { addEventListener() {}, removeEventListener() {} },
    window: { addEventListener() {}, removeEventListener() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    require: (name) => {
      if (name === 'react')
        return {
          useState(init) {
            const idx = pCursor++;
            if (!(idx in pSlots)) pSlots[idx] = typeof init === 'function' ? init() : init;
            return [
              pSlots[idx],
              (val) => (pSlots[idx] = typeof val === 'function' ? val(pSlots[idx]) : val),
            ];
          },
          useRef: (init) => (pSlots[pCursor++] ??= { current: init }),
          useMemo: (fn) => fn(),
          useEffect: pUseEffect,
          useLayoutEffect: pUseEffect,
        };
      if (name === 'react/jsx-runtime') return { jsx: pJsx, jsxs: pJsx, Fragment: 'fragment' };
      if (name === './reading-guide') return guideModule;
      if (name === './reading-guide-example') return exampleModule;
      if (name === './reading-graph') return graphModule;
      if (name === './ReadingSourcePreview') return { ReadingSourcePreview: 'source-preview-stub' };
      if (name === './ArrangeMenu') return { ArrangeMenu: 'arrange-menu-stub' };
      if (name === './FrameworkReview') return { FrameworkReview: 'framework-stub' };
      if (name === './ReadingRelationGraph') return { ReadingRelationGraph: 'relation-graph-stub' };
      if (name === '../reader/ReaderIcon') return { ReaderIcon: 'icon-stub' };
      if (name === '../app/usage') return { track: () => {} };
      if (name === '../app/SendToCanvas') return { askSendToCanvas: () => {} };
      throw new Error(`Unexpected dependency ${name}`);
    },
  });
  const outlineStub = { type: 'outline-stub', props: { children: 'Chapters' } };
  const marksStub = { type: 'marks-stub', props: { children: 'All marks' } };
  const renderProgressive = () => {
    pCursor = 0;
    pEffects = [];
    const tree = pExports.ReadingGuide({
      paperId: 'prog-paper',
      sourceSha256: 'prog-sha',
      title: 'Progressive paper',
      pageCount: 10,
      page: 1,
      tab: currentTab,
      onTabChange: (next) => (currentTab = next),
      onClose() {},
      onOpenSource() {},
      onProtectionChange() {},
      pdf: null,
      outline: outlineStub,
      annotationsPanel: marksStub,
      annotationCount: 3,
    });
    pEffects.forEach((fn) => fn());
    return { nodes: componentElements(tree), visible: componentElements(tree, true) };
  };

  // In pure reading mode ('outline'), synthesis bar, PASS intro, source tray, and footer are hidden!
  let progView = renderProgressive();
  assert.deepEqual(tabsIn(progView).map(nodeText), ['章节', '所有标注3', '笔记']);
  assert.ok(progView.visible.includes(outlineStub));
  assert.equal(
    progView.visible.some((n) => n.props?.className === 'reading-synthesis-bar'),
    false,
  );
  assert.equal(
    progView.visible.some((n) => n.props?.className === 'reading-intro'),
    false,
  );
  assert.equal(
    progView.visible.some((n) => n.props?.className === 'reading-guide-footer'),
    false,
  );

  // 「笔记」 is one more tab. Here no notes list is mounted, so it opens on the claim framework.
  const notesTab = () => tabsIn(progView).find((n) => n.props.id === 'reading-tab-notes');
  notesTab().props.onClick();
  progView = renderProgressive();
  assert.equal(currentTab, 'framework');
  assert.equal(notesTab().props['aria-selected'], true);
  assert.ok(progView.visible.some((n) => n.props?.className === 'reading-synthesis-bar'));
  assert.ok(progView.visible.some((n) => n.props?.className === 'reading-intro'));

  // The other tabs lead back to pure reading, and 「笔记」 to the tab of the framework left open.
  currentTab = 'details';
  progView = renderProgressive();
  tabsIn(progView)
    .find((n) => n.props.id === 'reading-tab-annotations')
    .props.onClick();
  progView = renderProgressive();
  assert.ok(progView.visible.includes(marksStub));
  assert.equal(
    progView.visible.some((n) => n.props?.className === 'reading-synthesis-bar'),
    false,
  );
  notesTab().props.onClick();
  assert.equal(currentTab, 'details');
}

// What each view holds: the prepared example is nobody's work until it is edited.
{
  const { guideContents } = guideModule;
  const blank = emptyGuide('sha');
  assert.deepEqual(
    { ...guideContents(blank) },
    { notes: 0, board: 0, claims: 0, framework: false },
  );
  const example = { ...blank, example: true, claims: [blankClaim(1)], recall: 'prepared' };
  assert.equal(guideContents(example).framework, false);
  assert.equal(guideContents({ ...blank, recall: 'mine' }).framework, true);
  assert.equal(guideContents({ ...blank, claims: [blankClaim(1)] }).claims, 1);
  const board = {
    version: 1,
    edges: [],
    nodes: [
      { id: 'n1', kind: 'note', x: 0, y: 0, title: 'only on the board', markdown: '' },
      { id: 'm1', kind: 'material', x: 0, y: 0, title: 'Fig. 1', markdown: '' },
    ],
  };
  const held = guideContents({ ...blank, objectCanvas: board });
  assert.deepEqual([held.notes, held.board], [1, 2]);
}
console.log(
  'Reading-first progressive sidebar: PDF outline extraction, clean reading mode, and on-demand synthesis drawer passed.',
);

// Notes: draft sources follow their highlight, locked ones do not, the board shows the note itself, and a
// note becomes a claim or part of one.
{
  const {
    createInboxItem,
    addInboxItem,
    boardNoteId,
    isBoardNote,
    keepGainedNotes,
    withObjectCanvas,
    promoteInboxItemToClaim,
    attachInboxItemToClaim,
  } = guideModule;
  const hl = {
    id: 'hl-inbox-1',
    type: 'highlight',
    text: 'Initial term excerpt',
    color: '#ffd400',
    sortIndex: '00000|1',
    position: { pageIndex: 0, rects: [[10, 20, 120, 35]] },
  };
  let inboxGuide = emptyGuide('remote-sha');
  const termItem = createInboxItem({
    kind: 'term',
    title: 'Advection prior',
    body: 'Enforces continuity equation.',
    attribution: 'paper',
    source: sourceFromAnnotation(hl),
  });
  const questionItem = createInboxItem({
    kind: 'question',
    title: 'Missing IR frame',
    body: 'What happens under sensor dropout?',
    attribution: 'question',
    source: sourceFromAnnotation(hl),
  });
  inboxGuide = addInboxItem(addInboxItem(inboxGuide, termItem), questionItem);
  assert.equal(inboxGuide.inbox.length, 2);
  assert.doesNotThrow(() => readGuide(JSON.stringify(inboxGuide), 'remote-sha', 5));
  assert.match(guideMarkdown('Paper', inboxGuide), /### 笔记/);

  // Draft sources inside inbox follow live highlight edits
  const editedHl = {
    ...hl,
    text: 'Expanded term excerpt',
    position: { pageIndex: 1, rects: [[15, 25, 180, 40]] },
  };
  inboxGuide = syncDraftSourcesWithAnnotations(inboxGuide, [editedHl]);
  assert.equal(inboxGuide.inbox[0].source.quote, 'Expanded term excerpt');
  assert.equal(inboxGuide.inbox[0].source.page, 2);

  // A source locked when notes could still be locked stays as it was; the others remain draft
  const anchorHash = 'anchor:' + 'e'.repeat(64);
  inboxGuide = {
    ...inboxGuide,
    inbox: inboxGuide.inbox.map((item) =>
      item.id === termItem.id
        ? { ...item, source: { ...item.source, evidenceState: 'confirmed', anchorId: anchorHash } }
        : item,
    ),
  };
  const furtherEdited = { ...editedHl, text: 'Third edit after pin' };
  inboxGuide = syncDraftSourcesWithAnnotations(inboxGuide, [furtherEdited]);
  assert.equal(
    inboxGuide.inbox.find((i) => i.id === termItem.id).source.quote,
    'Expanded term excerpt',
    'Confirmed inbox anchor remains immutable after highlight edit',
  );
  assert.equal(
    inboxGuide.inbox.find((i) => i.id === questionItem.id).source.quote,
    'Third edit after pin',
    'Unpinned inbox item stays live-synced',
  );

  // Promote L0 term item into L1 Claim preserving confirmed source
  const promoted = promoteInboxItemToClaim(inboxGuide, termItem.id, 1);
  assert.equal(promoted.guide.inbox.length, 1);
  assert.equal(promoted.guide.claims.length, 1);
  assert.equal(promoted.guide.claims[0].title, 'Advection prior');
  assert.equal(promoted.guide.claims[0].source.anchorId, anchorHash);

  // Attach remaining L0 question item to the promoted L1 Claim as an L2 ArgumentNote
  const attached = attachInboxItemToClaim(promoted.guide, questionItem.id, promoted.claimId);
  assert.equal(attached.guide.inbox.length, 0);
  assert.equal(attached.guide.argumentNotes.length, 1);
  assert.equal(attached.guide.argumentNotes[0].claimId, promoted.claimId);
  assert.equal(attached.guide.argumentNotes[0].kind, 'tests');
  assert.equal(
    attached.guide.sources[`argument-note:${attached.noteId}`][0].quote,
    'Third edit after pin',
  );

  // Written on the board, the note itself changes; the rest of the board is left alone.
  const node = { kind: 'note', x: 0, y: 0, title: 'Renamed', markdown: 'Rewritten on the board' };
  const board = {
    version: 1,
    nodes: [
      { ...node, id: boardNoteId(questionItem) },
      { ...node, id: 'board-only', title: 'Drawn there' },
    ],
    edges: [],
  };
  const drawn = withObjectCanvas(inboxGuide, board);
  assert.deepEqual(
    drawn.inbox.map((item) => [item.title, item.body]),
    [
      ['Renamed', 'Rewritten on the board'],
      ['Advection prior', 'Enforces continuity equation.'],
    ],
  );
  assert.equal(drawn.objectCanvas, board);
  assert.equal(drawn.inbox.length, 2, 'A note that exists only on the board stays there');
  assert.deepEqual(board.nodes.map(isBoardNote), [true, false]);

  // A draft from before an upgrade, an import or 寻之 added a note does not write that note away
  const draft = { ...inboxGuide, recall: 'Mine', inbox: inboxGuide.inbox.slice(0, 1) };
  const merged = keepGainedNotes(draft, inboxGuide);
  assert.equal(merged.recall, 'Mine');
  assert.deepEqual(
    new Set(merged.inbox.map((item) => item.id)),
    new Set([termItem.id, questionItem.id]),
  );
  assert.equal(keepGainedNotes(inboxGuide, draft), inboxGuide, 'Nothing gained, nothing changed');
}
console.log(
  'Notes: draft sync, locked sources, promotion to a claim, attachment and the board passed.',
);
