// #73 Phase 2 (S2: ReaderShell, unified shortcuts, SelectionGloss, InkSurface) &
// Phase 3 (S3: flow typography preferences, whole-book progression %, >=2000-block EPUB
// content-visibility + O(log N) scroll/heading sampling + live re-anchoring on zoom/layout/resize).
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { HIGHLIGHT_COLORS } from '../src/reader/highlight-editor-state.ts';
import { readerShortcutAction } from '../src/reader/reader-shortcuts.ts';
import * as selectionGloss from '../src/reader/selection-gloss.ts';
import { elements, load, mount, plain, requests, settle } from './react-stand-in.mjs';

const readSrc = (rel) => readFileSync(new URL(`../src/${rel}`, import.meta.url), 'utf8');
const texts = (node) => {
  if (node == null || typeof node === 'boolean') return [];
  if (typeof node === 'string' || typeof node === 'number') return [String(node)];
  if (Array.isArray(node)) return node.flatMap(texts);
  return texts(node.props?.children);
};

const failures = [];
async function criterion(name, check) {
  try {
    await check();
  } catch (error) {
    failures.push(`${name}: ${error.message.split('\n')[0]}`);
  }
}

// --- S2-1: ReaderShell owns the outer frame, split layout, sidebar aside & nav-block lifecycle ---
await criterion('S2-1 (ReaderShell contract)', () => {
  const shellUrl = new URL('../src/reader/ReaderShell.tsx', import.meta.url);
  assert.ok(existsSync(shellUrl), 'ReaderShell.tsx must exist');
  const paperSrc = readSrc('reader/PaperReader.tsx');
  const webSrc = readSrc('reader/WebArticleReader.tsx');
  for (const [name, src] of [
    ['PaperReader', paperSrc],
    ['WebArticleReader', webSrc],
  ]) {
    assert.ok(src.includes('<ReaderShell'), `${name} must render <ReaderShell`);
    assert.ok(
      !src.includes('<ReaderSplitLayout'),
      `${name} must delegate split layout to ReaderShell`,
    );
    assert.ok(
      !src.includes('id={`paper-notes-${paperId}`}'),
      `${name} must delegate sidebar aside skeleton to ReaderShell`,
    );
    assert.ok(
      !/onNavigationBlockedChange\?\.\(false\)/.test(src),
      `${name} must delegate navigationBlocked unmount cleanup to ReaderShell`,
    );
  }

  const fakeWin = Object.assign(new EventTarget(), {
    innerWidth: 1280,
    getSelection: () => ({ isCollapsed: true, anchorNode: null, removeAllRanges() {} }),
  });
  const { ReaderShell, closeSidebarOnNarrow } = load(
    '../src/reader/ReaderShell.tsx',
    {
      './ReaderSplitLayout': {
        ReaderSplitLayout: function ReaderSplitLayout(props) {
          return { type: 'div', props };
        },
      },
      './reader-shortcuts': { readerShortcutAction },
      './highlight-editor-state': { HIGHLIGHT_COLORS },
    },
    { window: fakeWin, document: { body: {}, documentElement: {}, querySelector: () => null } },
  );

  const navEvents = [];
  let closed = 0;
  const shell = mount(ReaderShell, {
    paperId: 'p-1',
    label: '原文阅读',
    sidebarLabel: '文档研读与笔记侧栏',
    notesOpen: true,
    onCloseNotes: () => (closed += 1),
    navigationBlocked: true,
    onNavigationBlockedChange: (blocked) => navEvents.push(blocked),
    toolbar: { type: 'div', props: { className: 'probe-toolbar' } },
    banners: { type: 'p', props: { className: 'probe-banner' } },
    sidebar: { type: 'div', props: { className: 'probe-sidebar' } },
    children: { type: 'section', props: { className: 'probe-viewport' } },
  });
  const tree = shell.render();
  assert.equal(tree.type, 'section');
  assert.equal(tree.props['data-view-surface'], 'reading');
  assert.equal(tree.props['aria-label'], '原文阅读');
  assert.deepEqual(navEvents, [true], 'reports navigationBlocked on mount');
  const all = elements(tree);
  all.find((n) => n.props?.panelId === 'paper-notes-p-1')?.props.onClose();
  assert.equal(closed, 1);
  assert.ok(all.some((n) => n.props?.className === 'probe-toolbar'));
  assert.ok(all.some((n) => n.props?.className === 'probe-banner'));
  assert.ok(all.some((n) => n.props?.className === 'probe-viewport'));
  const aside = all.find((n) => n.type === 'aside');
  assert.ok(aside, 'ReaderShell renders the sidebar aside');
  assert.equal(aside.props.id, 'paper-notes-p-1');
  assert.equal(aside.props.hidden, false);
  shell.props = { ...shell.props, notesOpen: false, navigationBlocked: false };
  const hiddenAside = elements(shell.render()).find((n) => n.type === 'aside');
  assert.equal(hiddenAside.props.hidden, true);
  assert.equal(navEvents.at(-1), false);
  shell.unmount();
  assert.equal(navEvents.at(-1), false, 'clears navigationBlocked on unmount');

  let narrowClosed = 0;
  closeSidebarOnNarrow(() => (narrowClosed += 1), 1280);
  assert.equal(narrowClosed, 0);
  closeSidebarOnNarrow(() => (narrowClosed += 1), 900);
  assert.equal(narrowClosed, 1);
});

// --- S2-2: Unified shortcuts across PDF & Flow + code-line 1-5 non-conflict ----------------------
await criterion('S2-2 (Unified shortcuts & code-line 1-5)', () => {
  const webSelSrc = readSrc('reader/useWebSelection.ts');
  const webReaderSrc = readSrc('reader/WebArticleReader.tsx');
  assert.ok(
    !webSelSrc.includes("addEventListener('keydown'"),
    'useWebSelection.ts must not keep a duplicate window keydown shortcut handler',
  );
  assert.ok(
    !webReaderSrc.includes('onKeyDown='),
    'WebArticleReader.tsx must not keep a separate root onKeyDown shortcut branch',
  );

  const body = { tagName: 'BODY', closest: () => null };
  let openModal = null;
  const fakeWin = new EventTarget();
  fakeWin.innerWidth = 1280;
  fakeWin.getSelection = () => ({ isCollapsed: true, anchorNode: null, removeAllRanges() {} });
  const fakeDoc = {
    body,
    documentElement: { tagName: 'HTML', closest: () => null },
    querySelector: (sel) => (sel.includes('dialog[open]') ? openModal : null),
  };

  class FakeElement {
    constructor(kind = 'pane') {
      this.kind = kind;
    }
    closest(selector) {
      if (this.kind === 'input' && selector.startsWith('input')) return this;
      if (this.kind === 'code-lineno') {
        if (selector.includes('web-code-lineno') || selector.includes('data-web-selection-ignore'))
          return this;
        if (selector.startsWith('button')) return this;
      }
      if (this.kind === 'toolbar-btn' && selector.startsWith('button')) return this;
      if (this.kind !== 'toolbar-btn' && selector.includes('.web-reader-scroll')) return this;
      return null;
    }
  }

  const { ReaderShell } = load(
    '../src/reader/ReaderShell.tsx',
    {
      './ReaderSplitLayout': {
        ReaderSplitLayout: function ReaderSplitLayout(props) {
          return { type: 'div', props };
        },
      },
      './reader-shortcuts': { readerShortcutAction },
      './highlight-editor-state': { HIGHLIGHT_COLORS },
    },
    { window: fakeWin, document: fakeDoc, HTMLElement: FakeElement },
  );

  const calls = [];
  const shortcuts = {
    active: true,
    hasSelection: true,
    canSave: true,
    canHighlight: true,
    canEdit: true,
    canDelete: true,
    canTranslate: true,
    canKeepGloss: true,
    canCancel: true,
    onSave: () => calls.push('save'),
    onHighlight: (color) => calls.push(`hl:${color}`),
    onToggleNotes: () => calls.push('toggle-notes'),
    onTranslate: () => calls.push('translate'),
    onLookup: () => calls.push('lookup'),
    onKeepGloss: () => calls.push('keep-gloss'),
    onComment: () => calls.push('comment'),
    onEdit: () => calls.push('edit'),
    onDelete: () => calls.push('delete'),
    onCancel: () => calls.push('cancel'),
  };
  const shell = mount(ReaderShell, {
    paperId: 'p-1',
    label: '文档与网页阅读器',
    sidebarLabel: '网页研读与笔记侧栏',
    notesOpen: false,
    onCloseNotes: () => {},
    shortcuts,
    toolbar: null,
    sidebar: null,
    children: null,
  });
  const fire = (tree, key, target = new FakeElement('pane'), extra = {}) => {
    let prevented = false;
    tree.props.onKeyDown({
      key,
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      repeat: false,
      defaultPrevented: false,
      nativeEvent: {},
      target,
      currentTarget: { contains: () => true },
      preventDefault: () => {
        prevented = true;
      },
      ...extra,
    });
    return prevented;
  };

  let tree = shell.render();
  // Code-line selection button holds focus right after clicking a line number: 1-5, H, Enter, T, F, L, Esc all work!
  const codeLineBtn = new FakeElement('code-lineno');
  assert.equal(fire(tree, '2', codeLineBtn), true, '1-5 works on code-line selection');
  assert.equal(calls.at(-1), `hl:${HIGHLIGHT_COLORS[1].color}`);
  assert.equal(fire(tree, '5', codeLineBtn), true);
  assert.equal(calls.at(-1), `hl:${HIGHLIGHT_COLORS[4].color}`);
  assert.equal(fire(tree, 'Enter', codeLineBtn), true, 'Enter comments code-line selection');
  assert.equal(calls.at(-1), 'comment');
  // While awaiting the second line of a two-step keyboard range (`yieldEnterToSelectionTrigger`),
  // Enter yields to the second line button while 1-5 still highlights immediately!
  shell.props = {
    ...shell.props,
    shortcuts: { ...shortcuts, yieldEnterToSelectionTrigger: true },
  };
  tree = shell.render();
  assert.equal(
    fire(tree, 'Enter', codeLineBtn),
    false,
    'Enter yields to second line button while codeLineAnchor is open',
  );
  assert.equal(fire(tree, '2', codeLineBtn), true, '1-5 still works while codeLineAnchor is open');
  shell.props = { ...shell.props, shortcuts };
  tree = shell.render();
  assert.equal(fire(tree, 't', codeLineBtn), true);
  assert.equal(calls.at(-1), 'translate');
  assert.equal(fire(tree, 'f', codeLineBtn), true);
  assert.equal(calls.at(-1), 'lookup');
  assert.equal(fire(tree, 'l', codeLineBtn), true);
  assert.equal(calls.at(-1), 'keep-gloss');
  assert.equal(fire(tree, 'Escape', codeLineBtn), true);
  assert.equal(calls.at(-1), 'cancel');

  // Ordinary toolbar/sidebar buttons keep their own Enter/keys (interactive: true).
  const beforeLen = calls.length;
  assert.equal(fire(tree, 'Enter', new FakeElement('toolbar-btn')), false);
  assert.equal(calls.length, beforeLen, 'ordinary buttons are not hijacked');

  // Sidebar toggle [ / ], edit & delete when no selection is active (works identically for PDF & EPUB).
  shell.props = {
    ...shell.props,
    shortcuts: { ...shortcuts, hasSelection: false, canHighlight: false },
  };
  tree = shell.render();
  // Focus still resting on `.web-code-lineno` right after `2` saved the highlight: Delete & [ still work,
  // while Enter yields to the line-number button so keyboard Tab -> Enter can select another line!
  assert.equal(
    fire(tree, 'Delete', codeLineBtn),
    true,
    'Delete works while code-line button retains focus',
  );
  assert.equal(calls.at(-1), 'delete');
  assert.equal(fire(tree, '[', codeLineBtn), true);
  assert.equal(calls.at(-1), 'toggle-notes');
  assert.equal(
    fire(tree, 'Enter', codeLineBtn),
    false,
    'Enter without selection lets button click',
  );
  fire(tree, 'Enter');
  assert.equal(calls.at(-1), 'edit');
  fire(tree, 'Backspace');
  assert.equal(calls.at(-1), 'delete');

  // Window body-focus fallback works when no dialog/popover is open, and yields when one is open.
  const bodyKey = Object.assign(new Event('keydown', { cancelable: true }), {
    key: ']',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    repeat: false,
    isComposing: false,
    keyCode: 221,
  });
  Object.defineProperty(bodyKey, 'target', { value: body });
  fakeWin.dispatchEvent(bodyKey);
  assert.equal(calls.at(-1), 'toggle-notes', 'body focus dispatches reader shortcut');

  openModal = {};
  const blockedCount = calls.length;
  const modalKey = Object.assign(new Event('keydown', { cancelable: true }), {
    key: ']',
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    repeat: false,
  });
  Object.defineProperty(modalKey, 'target', { value: body });
  fakeWin.dispatchEvent(modalKey);
  assert.equal(calls.length, blockedCount, 'open modal/popover suppresses body shortcut');
  shell.unmount();
});

// --- S2-3: Unified useSelectionGloss hook for 译 / 查 / 留 ----------------------------------------
await criterion('S2-3 (useSelectionGloss)', async () => {
  const glossHookUrl = new URL('../src/reader/useSelectionGloss.ts', import.meta.url);
  assert.ok(existsSync(glossHookUrl), 'useSelectionGloss.ts must exist');
  for (const name of ['PaperReader.tsx', 'WebArticleReader.tsx']) {
    const src = readSrc(`reader/${name}`);
    assert.ok(src.includes('useSelectionGloss('), `${name} must use useSelectionGloss`);
    assert.ok(!src.includes('startGloss('), `${name} must not duplicate startGloss wiring`);
    assert.ok(!src.includes('startLookup('), `${name} must not duplicate startLookup wiring`);
  }

  const net = requests();
  const tracked = [];
  const glossWin = Object.assign(new EventTarget(), { innerWidth: 1280 });
  const { useSelectionGloss } = load(
    '../src/reader/useSelectionGloss.ts',
    {
      './selection-gloss': selectionGloss,
      '../app/usage': { track: (e) => tracked.push(e) },
    },
    { window: glossWin },
  );

  const kept = [];
  const jumped = [];
  const opened = [];
  const fetcher = async (url, init) => {
    const body = await net.ask(url, JSON.parse(init.body));
    return { ok: true, status: 200, json: async () => body };
  };
  const hook = mount(useSelectionGloss, {
    paperId: 'p1',
    selection: { quote: 'verifier', context: 'ctx', anchor: { id: 'a1' } },
    notesOpen: true,
    readingTab: 'annotations',
    keepDisabled: false,
    keepEvent: 'web.gloss.keep',
    jumpEvent: 'web.gloss.jump',
    fetcher,
    onKeep: (anchor, comment) => kept.push({ anchor, comment }),
    onJumpHere: (hit) => jumped.push(hit),
    onOpenPaper: (id, place) => opened.push({ id, place }),
  });

  let g = hook.render();
  assert.equal(g.inSidebar, true);
  g.translate();
  await settle();
  net.pending[0].resolve({ translation: '验证器', terms: [] });
  await settle();
  // Live selection goes away, but the translation stays keepable and term-lookup still knows its anchor!
  hook.props = { ...hook.props, selection: null };
  g = hook.render();
  assert.equal(g.canKeep, true);
  g.lookup('verifier');
  await settle();
  net.pending[1].resolve({
    term: 'verifier',
    here_indexed: true,
    here_count: 1,
    here: [{ page: null, block_id: 'b-9', snippet: 's' }],
    library: [],
    kept: [],
  });
  await settle();
  g = hook.render();
  assert.equal(g.gloss?.lookup?.status, 'done');
  g.jumpToHit({ page: null, block_id: 'b-9' }, 'p1');
  g.jumpToHit({ page: 4, block_id: null }, 'p2');
  assert.deepEqual(jumped, [{ page: null, block_id: 'b-9' }]);
  assert.deepEqual(opened, [{ id: 'p2', place: { page: 4, fraction: 0 } }]);

  g.keep();
  assert.deepEqual(kept, [{ anchor: { id: 'a1' }, comment: 'verifier：验证器' }]);
  assert.ok(tracked.includes('web.gloss.keep'));
  assert.equal(hook.render().gloss, null);

  // Selecting the identical word at a NEW block/page anchor clears the previous block's gloss
  // instead of keeping onto the old anchor; resizing across 900px updates `inSidebar`;
  // changing `paperId` resets `gloss`.
  const anchorA = { id: 'b-10' };
  const anchorB = { id: 'b-95' };
  hook.props = {
    ...hook.props,
    selection: { quote: 'attention', context: 'c1', anchor: anchorA },
  };
  g = hook.render();
  g.translate();
  await settle();
  net.pending.at(-1).resolve({ translation: '注意力', terms: [] });
  await settle();
  assert.equal(hook.render().canKeep, true);
  hook.props = {
    ...hook.props,
    selection: { quote: 'attention', context: 'c2', anchor: anchorB },
  };
  assert.equal(
    hook.render().gloss,
    null,
    'same quote at a different anchor must not reuse old anchor',
  );
  glossWin.innerWidth = 720;
  glossWin.dispatchEvent(new Event('resize'));
  assert.equal(hook.render().inSidebar, false, 'window resize updates inSidebar');
  hook.props = { ...hook.props, paperId: 'p2' };
  assert.equal(hook.render().gloss, null);
  hook.unmount();
});

// --- S2-4: Explicit InkSurface & useReaderInk replacing magic webInkPage -------------------------
await criterion('S2-4 (InkSurface & useReaderInk)', async () => {
  const webSrc = readSrc('reader/WebArticleReader.tsx');
  const paperSrc = readSrc('reader/PaperReader.tsx');
  assert.ok(
    !/hasCompanionPdf\s*\?\s*0\s*:\s*1/.test(webSrc),
    'WebArticleReader must not use magic number hasCompanionPdf ? 0 : 1',
  );
  assert.ok(webSrc.includes('useReaderInk('), 'WebArticleReader must use useReaderInk');
  assert.ok(paperSrc.includes('useReaderInk('), 'PaperReader must use useReaderInk');
  assert.match(
    webSrc,
    /const deferred =\s*!inkSurfaceActive &&/,
    'WebArticleReader must disable content-visibility deferral while ink surface is active',
  );

  const apiCalls = requests();
  const inkMod = load(
    '../src/reader/PdfInkLayer.tsx',
    { '../app/api': { api: apiCalls.ask }, './pdf-ink.css': {} },
    { window: { setTimeout, clearTimeout } },
  );
  assert.equal(typeof inkMod.inkSurfacePage, 'function', 'PdfInkLayer must export inkSurfacePage');
  assert.equal(typeof inkMod.useReaderInk, 'function', 'PdfInkLayer must export useReaderInk');
  assert.equal(inkMod.inkSurfacePage({ kind: 'pdf_page', page: 3 }), 3);
  assert.equal(inkMod.inkSurfacePage({ kind: 'companion_web' }), 0);
  assert.equal(inkMod.inkSurfacePage({ kind: 'web_document' }), 1);

  let clearedSelection = 0;
  const inkHook = mount(inkMod.useReaderInk, {
    paperId: 'p-ink',
    onOpen: () => (clearedSelection += 1),
  });
  inkHook.render();
  apiCalls.pending[0].resolve({
    strokes: [
      {
        id: 's0',
        page: 0,
        tool: 'pen',
        color: '#dc2626',
        width: 2.8,
        opacity: 1,
        points: [[0, 0]],
      },
      {
        id: 's1',
        page: 1,
        tool: 'pen',
        color: '#dc2626',
        width: 2.8,
        opacity: 1,
        points: [[0, 0]],
      },
    ],
  });
  await settle();
  let state = inkHook.render();
  state.setTool('select');
  state = inkHook.render();
  state.toggle();
  state = inkHook.render();
  assert.equal(state.open, true);
  assert.equal(state.tool, 'pen', 'reopening ink resets select tool to pen');
  assert.equal(clearedSelection, 1);
  assert.equal(state.toolbarProps({ kind: 'companion_web' }).currentPage, 0);
  assert.equal(state.toolbarProps({ kind: 'companion_web' }).pageStrokeCount, 1);
  assert.equal(state.toolbarProps({ kind: 'web_document' }).currentPage, 1);
  assert.match(
    inkMod.inkSurfaceClearTitle({ kind: 'web_document' }),
    /当前文档/,
    'standalone web document clear button says 当前文档, not 第 1 页',
  );
  inkHook.unmount();
});

// --- S3-1: Flow typography preferences (localStorage, decoupled from PDF canvas zoom) ------------
await criterion('S3-1 (Flow typography preferences)', () => {
  const typoUrl = new URL('../src/reader/flow-typography.ts', import.meta.url);
  assert.ok(existsSync(typoUrl), 'flow-typography.ts must exist');
  const css = readSrc('reader/web-article-reader.css');
  assert.doesNotMatch(
    css,
    /max-width:\s*calc\(780px\s*\*\s*var\(--web-zoom/,
    '.web-article-canvas max-width must be decoupled from --web-zoom',
  );
  assert.match(css, /max-width:\s*var\(--web-page-width,\s*780px\)/);
  assert.match(css, /line-height:\s*var\(--web-line-height,\s*1\.8\)/);

  const store = new Map();
  const win = Object.assign(new EventTarget(), {
    localStorage: {
      getItem: (k) => store.get(k) ?? null,
      setItem: (k, v) => store.set(k, v),
    },
  });
  const typo = load(
    '../src/reader/flow-typography.ts',
    {},
    { window: win, localStorage: win.localStorage },
  );
  assert.deepEqual(plain(typo.loadFlowTypography()), { lineHeight: 'normal', pageWidth: 'normal' });
  assert.deepEqual(plain(typo.flowTypographyVars({ lineHeight: 'relaxed', pageWidth: 'wide' })), {
    '--web-line-height': '2.05',
    '--web-page-width': '960px',
  });
  const h = mount(typo.useFlowTypography, {});
  assert.deepEqual(plain(h.render()[0]), { lineHeight: 'normal', pageWidth: 'normal' });
  h.render()[1]({ lineHeight: 'compact', pageWidth: 'narrow' });
  assert.deepEqual(plain(h.render()[0]), { lineHeight: 'compact', pageWidth: 'narrow' });
  assert.deepEqual(plain(typo.loadFlowTypography()), {
    lineHeight: 'compact',
    pageWidth: 'narrow',
  });
  store.clear();
  assert.deepEqual(
    plain(typo.loadFlowTypography()),
    { lineHeight: 'normal', pageWidth: 'normal' },
    'clearing storage falls back to defaults rather than stale memory',
  );
  h.unmount();

  // Site storage denied (window.localStorage getter itself throws SecurityError):
  const deniedWin = new EventTarget();
  Object.defineProperty(deniedWin, 'localStorage', {
    get() {
      throw new Error('SecurityError: storage denied');
    },
  });
  const deniedGlobals = { window: deniedWin };
  Object.defineProperty(deniedGlobals, 'localStorage', {
    get() {
      throw new Error('SecurityError: storage denied');
    },
  });
  const deniedTypo = load('../src/reader/flow-typography.ts', {}, deniedGlobals);
  assert.deepEqual(plain(deniedTypo.loadFlowTypography()), {
    lineHeight: 'normal',
    pageWidth: 'normal',
  });
  assert.deepEqual(
    plain(deniedTypo.saveFlowTypography({ lineHeight: 'relaxed', pageWidth: 'wide' })),
    { lineHeight: 'relaxed', pageWidth: 'wide' },
  );
});

// --- S3-2: Whole-book reading progress percentage (0%-100%, invariant & compact on mobile) -------
await criterion('S3-2 (Whole-book progression %)', () => {
  const stateMod = load('../src/reader/web-article-state.ts', {});
  assert.equal(typeof stateMod.createFlowProgressionIndex, 'function');
  const blocks = [
    { block_id: 'b0', kind: 'heading', level: 1, text: '第一章' },
    { block_id: 'b1', kind: 'paragraph', text: 'a'.repeat(400) },
    { block_id: 'b2', kind: 'paragraph', text: 'b'.repeat(600) },
  ];
  const idx = stateMod.createFlowProgressionIndex(blocks);
  assert.equal(idx.at('b0', 0, false), 0, 'start of first block is 0%');
  const mid = idx.at('b1', 0.5, false);
  assert.ok(mid > 0.15 && mid < 0.3, `expected weighted mid ~0.21, got ${mid}`);
  assert.equal(idx.at('b1', 0.5, true), 1, 'reaching bottom of pane is 100%');

  const fakeWin = (narrow) => ({
    matchMedia: (q) => ({
      matches: narrow && /\(max-width:\s*540px\)/.test(q),
      addEventListener() {},
      removeEventListener() {},
    }),
    addEventListener() {},
    removeEventListener() {},
  });
  const renderCounter = (narrow, progression) => {
    const toolbar = load(
      '../src/reader/PaperReaderToolbar.tsx',
      {
        './ReaderIcon': { ReaderIcon: function ReaderIcon() {} },
        './reading-progress': { READER_ZOOM_LEVELS: [1] },
        '../library/copy-bibtex': { copyPaperBibtex: async () => {} },
        '../app/usage': { track: () => {} },
        '../ui/popover.css': {},
      },
      { window: fakeWin(narrow) },
    );
    const { WebArticleToolbar } = load(
      '../src/reader/WebArticleToolbar.tsx',
      {
        './PaperReaderToolbar': toolbar,
        './ReaderIcon': { ReaderIcon: function ReaderIcon() {} },
        './reading-progress': { WEB_ZOOM_LEVELS: [1, 1.3] },
        './flow-typography': {
          FLOW_LINE_HEIGHTS: [{ value: 'normal', label: '适中（1.8）' }],
          FLOW_PAGE_WIDTHS: [{ value: 'normal', label: '标准（780px）' }],
        },
        './WebTextSearch': { WebTextSearch: function WebTextSearch() {} },
        '../app/usage': { track: () => {} },
      },
      { window: fakeWin(narrow) },
    );
    const bar = mount(WebArticleToolbar, {
      paperId: 'web-1',
      snapshot: {
        schema: 'web-snapshot@1',
        title: 'Book',
        origin_url: '',
        source_sha256: 'a',
        blocks,
      },
      outlineCount: 48,
      currentSectionIdx: 11,
      currentSectionTitle: '第 12 章',
      progression,
      typography: { lineHeight: 'normal', pageWidth: 'normal' },
      onTypographyChange: () => {},
      backTo: null,
      zoom: 1,
      formatBadge: { className: 'is-web is-format-epub', label: 'EPUB' },
      busy: false,
      saving: false,
      syncError: '',
      showInlineNotes: false,
      inkOpen: false,
      notesOpen: false,
      searchActive: true,
      onNavigateSection: () => {},
      onZoomChange: () => {},
      onToggleInlineNotes: () => {},
      onToggleInk: () => {},
      onToggleNotes: () => {},
      onSearchNavigate: () => {},
      onReload: () => {},
    }).render();
    const counter = elements(bar.props.position).find((n) =>
      n.props?.className?.split(' ').includes('web-section-counter'),
    );
    const menuNodes = elements(bar.props.menu(() => {}));
    return { text: texts(counter).join(''), menuNodes };
  };

  const wide = renderCounter(false, 0.37);
  assert.equal(wide.text, '12 / 48 节 · 37%');
  assert.ok(
    wide.menuNodes.some((n) => n.type === 'select' && n.props['aria-label'] === '行距'),
    'WebArticleToolbar ⋯ menu exposes 行距 select',
  );
  assert.ok(
    wide.menuNodes.some((n) => n.type === 'select' && n.props['aria-label'] === '页宽'),
    'WebArticleToolbar ⋯ menu exposes 页宽 select',
  );
  assert.equal(renderCounter(true, 0.37).text, '12/48 · 37%');
  assert.equal(renderCounter(false, null).text, '12 / 48 节');
});

// --- S3-3 & S3-4: >=2000-block EPUB performance, O(log H) heading index & live re-anchoring ------
await criterion('S3-3 & S3-4 (2400-block EPUB perf & live re-anchoring)', () => {
  const css = readSrc('reader/web-article-reader.css');
  assert.match(css, /\.web-block\.is-deferred-block\s*\{[^}]*content-visibility:\s*auto/);
  assert.match(css, /\.web-block\.is-deferred-block\s*\{[^}]*contain-intrinsic-size:/);
  const webSrc = readSrc('reader/WebArticleReader.tsx');
  assert.doesNotMatch(
    webSrc,
    /outlineEntries\.forEach\(\(entry,\s*idx\)\s*=>\s*\{[\s\S]*?getBoundingClientRect/,
    'WebArticleReader must not run O(H) getBoundingClientRect scan on scroll',
  );

  const stateMod = load('../src/reader/web-article-state.ts', {});
  assert.equal(typeof stateMod.activeHeadingIndex, 'function');
  // 120 chapters across 2,400 blocks (1 heading + 19 paragraphs per chapter).
  const ids = Array.from({ length: 2400 }, (_, i) => `b-${i}`);
  const headingIndices = Array.from({ length: 120 }, (_, c) => c * 20);
  assert.equal(stateMod.activeHeadingIndex(headingIndices, 0, false), 0);
  assert.equal(stateMod.activeHeadingIndex(headingIndices, 1505, false), 75);
  assert.equal(
    stateMod.activeHeadingIndex(headingIndices, 1499, true),
    75,
    'next chapter heading already within 88px lookahead activates that chapter',
  );

  // Live re-anchoring across 2,400 blocks on zoom, typography (lineHeight/pageWidth) & pane width resize!
  let fontScale = 1;
  let lineScale = 1;
  let widthReflow = 1; // narrower pane makes paragraphs taller
  const baseHeights = ids.map((_, i) => (i % 20 === 0 ? 52 : 80 + (i % 5) * 20));
  const blockH = (i) => Math.round(baseHeights[i] * fontScale * lineScale * widthReflow);
  const prefixTop = () => {
    const out = new Array(ids.length);
    let y = 96; // header height
    for (let i = 0; i < ids.length; i += 1) {
      out[i] = y;
      y += blockH(i);
    }
    return { tops: out, total: y };
  };

  let resizeCb = null;
  class FakeResizeObserver {
    constructor(cb) {
      resizeCb = cb;
    }
    observe() {}
    disconnect() {
      resizeCb = null;
    }
  }
  const frames = [];
  const { useFlowPlace } = load(
    '../src/reader/useFlowPlace.ts',
    { './web-article-state': { blockAtTop: stateMod.blockAtTop } },
    {
      ResizeObserver: FakeResizeObserver,
      Node: class FakeNode {},
      requestAnimationFrame: (fn) => {
        frames.push(fn);
        return frames.length;
      },
      cancelAnimationFrame: () => {},
    },
  );

  const pane = {
    scrollTop: 0,
    clientWidth: 1280,
    clientHeight: 800,
    get scrollHeight() {
      return prefixTop().total;
    },
    listeners: new Map(),
    getBoundingClientRect: () => ({ top: 100 }),
    addEventListener(type, fn) {
      this.listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (this.listeners.get(type) === fn) this.listeners.delete(type);
    },
  };
  let rectReads = 0;
  const blocksMap = new Map(
    ids.map((id, idx) => [
      id,
      {
        style: {},
        getBoundingClientRect: () => {
          rectReads += 1;
          const { tops } = prefixTop();
          return {
            top: 100 + tops[idx] - pane.scrollTop,
            height: blockH(idx),
          };
        },
      },
    ]),
  );

  const reported = [];
  const topChanges = [];
  let began = 0;
  const flow = mount(useFlowPlace, {
    pane: { current: pane },
    blocks: { current: blocksMap },
    ids,
    zoom: 1,
    layoutKey: 'normal:normal',
    navigation: { block: 'b-1500', fraction: 0.4, request: 0 },
    onReadingPosition: (pos) => reported.push(pos),
    onTopPlaceChange: (at) => topChanges.push(at),
    beginReading: () => (began += 1),
    showBlock: () => {},
  });

  flow.render();
  // Verify initial restore at b-1500, fraction 0.4 across 2,400 blocks:
  assert.equal(reported.at(-1)?.block, 'b-1500');
  assert.equal(topChanges.at(-1)?.block, 'b-1500');
  assert.ok(Math.abs(reported.at(-1).anchor.fraction - 0.4) < 0.02);

  // One scroll frame across 2,400 blocks performs O(log N) layout reads (<= 16, never 2,400).
  rectReads = 0;
  pane.listeners.get('scroll')();
  frames.shift()();
  assert.ok(rectReads <= 16, `expected <= 16 rect reads on 2,400-block scroll, got ${rectReads}`);

  // 1. Live font-size zoom change (1 -> 1.3): stays pinned at b-1500, fraction ~0.4!
  fontScale = 1.3;
  flow.props = { ...flow.props, zoom: 1.3 };
  flow.render();
  const afterZoom = stateMod.blockAtTop(
    ids,
    (id) => blocksMap.get(id).getBoundingClientRect(),
    100,
  );
  assert.equal(afterZoom?.block, 'b-1500', 'live zoom change keeps the exact block');
  assert.ok(Math.abs(afterZoom.fraction - 0.4) < 0.02, `expected ~0.4, got ${afterZoom.fraction}`);

  // 2. Live typography line-height / page-width change: stays pinned at b-1500, fraction ~0.4!
  lineScale = 1.25;
  flow.props = { ...flow.props, layoutKey: 'relaxed:narrow' };
  flow.render();
  const afterTypo = stateMod.blockAtTop(
    ids,
    (id) => blocksMap.get(id).getBoundingClientRect(),
    100,
  );
  assert.equal(afterTypo?.block, 'b-1500', 'live typography change keeps the exact block');
  assert.ok(Math.abs(afterTypo.fraction - 0.4) < 0.02);

  // 3. Live screen/pane width resize (1280px -> 390px): re-anchors without marking user input!
  pane.clientWidth = 390;
  widthReflow = 1.85;
  assert.ok(resizeCb, 'useFlowPlace observes pane width changes');
  const beganBeforeResize = began;
  resizeCb();
  const afterResize = stateMod.blockAtTop(
    ids,
    (id) => blocksMap.get(id).getBoundingClientRect(),
    100,
  );
  assert.equal(afterResize?.block, 'b-1500', 'pane width resize keeps the exact block');
  assert.ok(Math.abs(afterResize.fraction - 0.4) < 0.02);
  assert.equal(began, beganBeforeResize, 'unprompted resize does not trigger beginReading');

  // 4. Smooth-scroll jump (`offset === undefined`, before scrollTop moves) immediately updates
  // `anchorRef` so a sidebar toggle / resize mid-flight lands on the destination block, not old block!
  const api = flow.render();
  assert.equal(api.go({ block: 'b-200' }), true);
  pane.clientWidth = 960;
  resizeCb();
  const afterJumpResize = stateMod.blockAtTop(
    ids,
    (id) => blocksMap.get(id).getBoundingClientRect(),
    100,
  );
  assert.equal(
    afterJumpResize?.block,
    'b-200',
    'mid-smooth-scroll resize anchors to jump destination rather than snapping back',
  );
  flow.unmount();
});

assert.deepEqual(failures, [], `#73 Phase 2 & 3 criteria failed:\n${failures.join('\n')}`);
console.log(
  'Reader shell & flow book (#73 S2 & S3): unified shell, shortcuts, gloss, ink surfaces, flow typography, whole-book progression %, 2400-block perf and live re-anchoring passed.',
);
