import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { elements, load, mount } from './react-stand-in.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(__dirname, '..');

function readWebFile(relPath) {
  return fs.readFileSync(path.join(webRoot, relPath), 'utf8');
}

// 1. Viewport safe-area & zero positioning library dependencies
const pkg = JSON.parse(readWebFile('package.json'));
const allDeps = { ...(pkg.dependencies || {}), ...(pkg.devDependencies || {}) };
assert.equal(
  Object.keys(allDeps).some((dep) => dep.includes('floating-ui') || dep.includes('popperjs')),
  false,
  'Must rely on native popover + CSS anchor/fallback positioning without floating-ui/popper',
);

const indexHtml = readWebFile('index.html');
assert.match(indexHtml, /viewport-fit=cover/, 'index.html must enable viewport-fit=cover');

const tokensCss = readWebFile('src/tokens.css');
for (const token of ['--safe-top', '--safe-right', '--safe-bottom', '--safe-left']) {
  assert.ok(tokensCss.includes(token), `tokens.css must define ${token}`);
}

const styleCss = readWebFile('src/style.css');
assert.match(styleCss, /\.app-shell\.is-reading[\s\S]*?height:\s*100dvh/);
assert.match(
  styleCss,
  /@media\s*\(max-width:\s*600px\)\s*and\s*\(pointer:\s*coarse\)[\s\S]*?font-size:\s*16px/,
  'Coarse-pointer mobile inputs must use 16px font-size to prevent iOS Safari focus zoom',
);

// 2. Library & Subscription Inbox collapsible mobile navigation & row layout
// PaperLibrary and the sidebar split out of it (#36).
const paperLibraryTsx = ['PaperLibrary.tsx', 'LibrarySidebar.tsx']
  .map((file) => readWebFile(`src/library/${file}`))
  .join('\n');
const rssFeedViewTsx = readWebFile('src/library/RssFeedView.tsx');
const rssHeaderActionsTsx = readWebFile('src/library/RssHeaderActions.tsx');
// The library stylesheets (paper-library.css and those split out of it in #38), read as one.
const paperLibraryCss = fs
  .readdirSync(path.join(webRoot, 'src/library'))
  .filter((file) => file.endsWith('.css'))
  .map((file) => readWebFile(`src/library/${file}`))
  .join('\n');

assert.ok(
  paperLibraryTsx.includes('library-workspace-bar') &&
    paperLibraryTsx.includes('<RssHeaderActions') &&
    !paperLibraryTsx.includes('library-intro'),
  'PaperLibrary must merge domain switcher and view actions into a single .library-workspace-bar without .library-intro',
);
assert.ok(
  !rssFeedViewTsx.includes('library-intro') &&
    !rssFeedViewTsx.includes('inbox-timer-due-pill') &&
    !rssHeaderActionsTsx.includes('inbox-timer-due-pill') &&
    rssHeaderActionsTsx.includes('id="rss-timer-popover"'),
  'RSS header actions must live in RssHeaderActions with native #rss-timer-popover and without duplicate due pill',
);
assert.match(
  paperLibraryCss,
  /\.library-workspace-bar\s*\{[^}]*flex-wrap:\s*wrap[^}]*border-bottom:\s*1px solid var\(--line\)/,
  '.library-workspace-bar must wrap on narrow screens and use a lightweight bottom divider',
);
// The list's header: title and controls wrap as wholes. When they could not, both shrank: the count
// beside the title was cut (its first digit left) and the controls took two rows with room to spare.
assert.match(
  paperLibraryCss,
  /\.organized-papers \.library-filter\s*\{[^}]*flex-wrap:\s*wrap/,
  'the controls take a line of their own when they do not fit beside the title',
);
assert.match(
  paperLibraryCss,
  /\.library-filter-title-row \.ui-badge\s*\{[^}]*flex:\s*none/,
  'the count beside the title is never squeezed',
);
assert.doesNotMatch(
  paperLibraryCss,
  /\.organized-library[^{}]*\{[^}]*grid-template-columns:\s*1fr/,
  'a long category name must not make the page wider than the phone: minmax(0, 1fr)',
);
assert.ok(
  paperLibraryTsx.includes('mobile-sidebar-toggle') && paperLibraryTsx.includes('is-mobile-open'),
  'PaperLibrary must provide collapsible mobile sidebar toggle',
);
assert.match(
  readWebFile('src/library/PaperLibrary.tsx'),
  /const \[mobileNavOpen, setMobileNavOpen\] = useState\(false\);/,
  'the collection drawer state lives in PaperLibrary, so it survives a trip to the inbox (#36)',
);
assert.ok(
  rssFeedViewTsx.includes('mobile-sidebar-toggle') && rssFeedViewTsx.includes('is-mobile-open'),
  'RssFeedView must provide collapsible mobile sidebar toggle',
);
assert.equal(
  paperLibraryCss.includes('calc(100% - 34px)'),
  false,
  'paper-library.css must not orphan checkbox onto its own line above .paper-open',
);
assert.match(
  paperLibraryCss,
  /@media\s*\(hover:\s*none\),\s*\(pointer:\s*coarse\)[\s\S]*?\.paper-compare-checkbox/,
  'Coarse-pointer devices must keep multi-select checkboxes visible without hover',
);

// 3. Readers: default closed sidebar on <=900px, backdrop dismiss, bottom sheet & touch selection
const webReaderTsx = readWebFile('src/reader/WebArticleReader.tsx');
const paperReaderTsx = readWebFile('src/reader/PaperReader.tsx');
const splitLayoutTsx = readWebFile('src/reader/ReaderSplitLayout.tsx');
const paperReaderCss = readWebFile('src/reader/paper-reader.css');
const parsedDocCss = readWebFile('src/reader/parsed-document-view.css');
const readingGuideCss = readWebFile('src/guide/reading-guide.css');

// Both readers take the sidebar from one hook, which starts it closed where it would cover the page.
assert.match(
  readWebFile('src/reader/useReaderSidebar.ts'),
  /window\.innerWidth\s*>\s*900/,
  'The reader sidebar must start closed on <=900px screens',
);
for (const [name, source] of [
  ['WebArticleReader', webReaderTsx],
  ['PaperReader', paperReaderTsx],
]) {
  assert.ok(
    source.includes('useReaderSidebar()'),
    `${name} must take its sidebar state from useReaderSidebar`,
  );
}
assert.ok(
  webReaderTsx.includes('onTouchEnd={handleTextMouseUp}'),
  'WebArticleReader must capture touch text selections via onTouchEnd',
);
assert.ok(
  splitLayoutTsx.includes('reader-mobile-backdrop'),
  'ReaderSplitLayout must render tap-to-dismiss mobile backdrop when notes drawer is open',
);
assert.match(
  paperReaderTsx,
  /rawWidth\s*<=\s*540\s*\?\s*4\s*:\s*24/,
  'PaperReader must reduce canvas horizontal gutter on narrow mobile screens',
);
assert.equal(
  /\.reader-zoom,\s*\.reader-toolbar-divider\s*\{\s*display:\s*none/.test(paperReaderCss),
  false,
  'paper-reader.css must keep .reader-zoom accessible on mobile screens',
);
assert.match(
  paperReaderCss,
  /@media\s*\(max-width:\s*900px\)[\s\S]*?\.paper-reader-notes[\s\S]*?z-index:\s*35/,
  'Mobile .paper-reader-notes must stack above PDF focus pills and area handles',
);
assert.match(
  parsedDocCss,
  /@media\s*\(max-width:\s*760px\)[\s\S]*?grid-template-rows:\s*minmax\(0,\s*1fr\)\s+minmax\(0,\s*1fr\)/,
  'Split comparison view must stack top/bottom on narrow screens',
);
assert.match(
  readingGuideCss,
  /@media\s*\(max-width:\s*600px\)[\s\S]*?\.paper-reader-notes\.reading-guide[\s\S]*?width:\s*100%/,
  'ReadingGuide bottom sheet must span full width at <=600px',
);
assert.match(
  readingGuideCss,
  /\.reading-tabs\s*\{[^}]*grid-auto-columns:\s*minmax\(max-content,\s*1fr\)[^}]*overflow-x:\s*auto[^}]*container-type:\s*inline-size/,
  'Sidebar tabs must never shrink below their label (min 0 made labels overlap at the 320px sidebar minimum)',
);

// 4. Companion HTML guide identity, ink page isolation, navigationBlocked cleanup & popover specificity
const mainTsx = readWebFile('src/main.tsx');
assert.match(
  mainTsx,
  /guideSourceSha256=\{activePaper\.sha256\}[\s\S]*?guidePageCount=\{activePaper\.page_count\}/,
  'Companion HTML reader must share PDF ReadingGuide sourceSha256 and pageCount',
);
assert.match(
  mainTsx,
  /disabled=\{navigationBlocked\}[\s\S]*?PDF 原文[\s\S]*?disabled=\{navigationBlocked\}[\s\S]*?同目录 HTML/,
  'Companion view switcher buttons must respect navigationBlocked',
);
assert.match(
  webReaderTsx,
  /hasCompanionPdf\s*\?\s*\{\s*kind:\s*'companion_web'\s*\}\s*:\s*\{\s*kind:\s*'web_document'\s*\}/,
  'Companion HTML ink strokes must isolate on companion_web surface without colliding with PDF page 1',
);
assert.match(
  readWebFile('src/reader/ReaderShell.tsx'),
  /return\s*\(\)\s*=>\s*onNavigationBlockedChange\(false\)/,
  'ReaderShell must clear navigationBlocked on unmount for both readers',
);
assert.ok(
  paperReaderCss.includes('.paper-reader-selection:not(.web-selection-popover)'),
  'Mobile PDF selection bottom placement must not override .web-selection-popover top placement',
);

// 5. One-click fullscreen reading & mobile banner/chrome reduction
const paperToolbarTsx = readWebFile('src/reader/PaperReaderToolbar.tsx');
const webToolbarTsx = readWebFile('src/reader/WebArticleToolbar.tsx');
// Both readers' fullscreen toggle now comes from the shared toolbar: see B4 in section 6.
assert.match(
  styleCss,
  /@media\s*\(max-width:\s*720px\)[\s\S]*?\.app-shell\.is-reading\s*>\s*\.app-toolbar\s*\{\s*display:\s*none;/,
  'Mobile reading mode must hide global .app-toolbar to prevent stacked banner clutter',
);
assert.match(
  styleCss,
  /@media\s*\(max-width:\s*720px\)[\s\S]*?\.reader-head\s*\{[\s\S]*?flex-wrap:\s*nowrap/,
  'Mobile .reader-head must stay single-row without wrapping metadata buttons',
);
assert.match(
  styleCss,
  /\.app-shell\.is-reading\.is-immersive\s*>\s*\.reader-workspace\s*\{\s*height:\s*100dvh;/,
  'Immersive fullscreen mode must expand .reader-workspace to full 100dvh',
);
assert.match(
  styleCss,
  /\.app-shell\.is-reading\.is-immersive\s+\.paper-reader-toolbar:not\(:has\(\.pdf-text-search-panel\)\)/,
  'Immersive fullscreen mode must still reveal the toolbar when Ctrl/Cmd+F text search opens',
);
assert.match(
  styleCss,
  /\.app-shell\.is-reading\.is-chrome-hidden:not\(\s*:has\(\.paper-reader-notes:not\(\[hidden\]\),\s*\.pdf-text-search-panel\)\s*\)\s*>\s*\.reader-head:not\(:focus-within\)/,
  'Mobile scroll-hidden chrome must remain visible when notes, text search, or header focus is active',
);
assert.ok(
  mainTsx.includes('reader-immersive-exit') && mainTsx.includes('useReadingFullscreen'),
  'App shell must wire one-click fullscreen reading and floating exit control',
);

// 6. One reader toolbar for PDFs and flowing documents, with a budget for narrow screens (#74).
const webArticleCss = readWebFile('src/reader/web-article-reader.css');
/** The declarations of the first rule whose selector is exactly `selector`, outside @media. */
function ruleBody(css, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `no rule for ${selector}`);
  return match[1];
}
/** Every piece of text in a rendered tree, in order. */
function texts(node) {
  if (node == null || typeof node === 'boolean') return [];
  if (typeof node === 'string' || typeof node === 'number') return [String(node)];
  if (Array.isArray(node)) return node.flatMap(texts);
  return texts(node.props?.children);
}
const fakeWindow = (narrow) => ({
  matchMedia: (query) => ({
    matches: narrow && /\(max-width:\s*540px\)/.test(query),
    addEventListener() {},
    removeEventListener() {},
  }),
  addEventListener() {},
  removeEventListener() {},
});
const toolbarWith = (window) =>
  load(
    '../src/reader/PaperReaderToolbar.tsx',
    {
      './ReaderIcon': { ReaderIcon: function ReaderIcon() {} },
      './reading-progress': { READER_ZOOM_LEVELS: [0.75, 1, 1.25] },
      '../library/copy-bibtex': { copyPaperBibtex: async () => {} },
      '../app/usage': { track: () => {} },
      '../ui/popover.css': {},
    },
    { window },
  );
const toolbarAt = (narrow) => toolbarWith(fakeWindow(narrow));
const failures = [];
/** One acceptance check of #74; a red run lists every criterion that fails, not just the first. */
function criterion(name, check) {
  try {
    check();
  } catch (error) {
    failures.push(`${name}: ${error.message.split('\n')[0]}`);
  }
}

// B1: the section counter keeps its width; a cramped flex row must not squeeze it to a sliver.
criterion('B1', () =>
  assert.match(
    ruleBody(webArticleCss, '.web-section-counter'),
    /flex-shrink:\s*0/,
    '.web-section-counter must not shrink',
  ),
);

// B2: 「回到…」 draws an icon, not the ↩ character iOS turns into a colour emoji, and never folds up.
criterion('B2', () => {
  assert.ok(!paperToolbarTsx.includes('↩'), 'ReaderBackButton must not print a bare ↩');
  const backPlace = ruleBody(paperReaderCss, '.reader-back-place');
  assert.match(backPlace, /flex:\s*0 0 auto/, '.reader-back-place must not shrink');
  assert.match(backPlace, /overflow:\s*hidden/, '.reader-back-place must clip its content');
  assert.doesNotMatch(backPlace, /min-width:\s*0/, '.reader-back-place must keep its width');

  const { ReaderBackButton } = toolbarAt(false);
  const full = mount(ReaderBackButton, { to: '第 1 页' }).render();
  assert.ok(
    elements(full).some((node) => node.type?.name === 'ReaderIcon'),
    'ReaderBackButton must draw a ReaderIcon',
  );
  assert.equal(texts(full).join('').trim(), '回到第 1 页');
  assert.equal(full.props.title, '回到第 1 页（Alt + ←）');
  // Narrow: the name is what it shows (返回), and where it goes back to stays in the title.
  const compact = mount(ReaderBackButton, { to: '刚才读到的地方', compact: true }).render();
  assert.equal(texts(compact).join('').trim(), '返回', 'compact shows 返回 only');
  assert.equal(compact.props['aria-label'], undefined, 'the visible text stays the name');
  assert.equal(
    compact.props.title,
    '回到刚才读到的地方（Alt + ←）',
    'the place stays in the title',
  );
});

// B3: the format badge is as tall as the bar's controls, not the library row's 11px-padded tile.
criterion('B3', () => {
  const badge = ruleBody(paperReaderCss, '.paper-icon.reader-format-badge');
  const height = Number(badge.match(/(?:^|\s|;)height:\s*(\d+)px/)?.[1]);
  assert.ok(height > 0 && height <= 24, `the toolbar badge must be at most 24px tall: ${height}`);
  assert.match(badge, /padding:\s*0\s/, 'the toolbar badge has no vertical padding');
  assert.ok(!webToolbarTsx.includes('paper-icon'), 'WebArticleToolbar must not render .paper-icon');
});

// B4: one toolbar, one ⋯ menu and one set of export links for both readers.
criterion('B4', () => {
  const readerSources = fs
    .readdirSync(path.join(webRoot, 'src/reader'))
    .filter((file) => file.endsWith('.tsx'))
    .map((file) => readWebFile(`src/reader/${file}`))
    .join('\n');
  for (const format of [
    'reading-export?format=markdown',
    'canvas-export?format=obsidian_zip',
    'canvas-export?format=docx',
    'canvas-export?format=html',
    'reading-export?format=json',
  ]) {
    assert.equal(
      readerSources.split(format).length - 1,
      1,
      `${format} must be written once for both readers`,
    );
  }
  assert.equal(
    readerSources.split('popoverTarget=').length - 1,
    1,
    'one ⋯ trigger with its positioning code for both readers',
  );
  for (const [name, source] of [
    ['PaperReader', paperReaderTsx],
    ['WebArticleToolbar', webToolbarTsx],
  ]) {
    assert.ok(source.includes('<ReaderToolbar'), `${name} must use the shared ReaderToolbar`);
    assert.ok(
      !source.includes('className="paper-reader-toolbar"'),
      `${name} must not assemble its own toolbar`,
    );
    // One-click fullscreen reading stays in both readers, drawn by the shared toolbar.
    assert.match(
      source,
      /<ReaderToolbar\b[^]*?onToggleImmersive=/,
      `${name} must hand its fullscreen switch to ReaderToolbar`,
    );
  }

  const clicks = [];
  const probe = (className) => ({ type: 'span', props: { className } });
  const props = {
    label: 'PDF 阅读工具',
    paperId: 'p/1',
    position: probe('probe-position'),
    backTo: '第 1 页',
    zoom: { value: 1, options: null, onChange: () => {} },
    view: probe('probe-view'),
    badge: { className: 'is-web is-format-epub', label: 'EPUB' },
    status: probe('probe-status'),
    tools: [
      { label: '画笔标注', title: '画笔', icon: null, onClick: () => clicks.push('ink') },
      { label: '框选区域', title: '框选', icon: null, onClick: () => clicks.push('area') },
    ],
    actions: probe('probe-actions'),
    immersive: false,
    onToggleImmersive: () => clicks.push('fullscreen'),
    menu: () => probe('probe-menu'),
    exportNote: '含页码',
  };
  const parts = (narrow) => {
    const tree = mount(toolbarAt(narrow).ReaderToolbar, props).render();
    const all = elements(tree);
    const byClass = (name) => all.find((node) => node.props?.className?.split(' ').includes(name));
    const popover = all.find((node) => node.props?.popover === 'auto');
    const inMenu = new Set(elements(popover));
    const pages = elements(byClass('paper-reader-pages'));
    const row = elements(byClass('paper-reader-actions')).filter((node) => !inMenu.has(node));
    return { tree, pages, row, menu: [...inMenu] };
  };
  const has = (nodes, className) =>
    nodes.some((node) => node.props?.className?.split(' ').includes(className));
  const buttonNamed = (nodes, name) =>
    nodes.find(
      (node) =>
        node.type === 'button' &&
        (node.props['aria-label'] === name || texts(node).join('').trim() === name),
    );
  const zoomSelect = (nodes) =>
    nodes.find((node) => node.type === 'select' && node.props['aria-label'] === '缩放比例');

  // Wide: everything in the bar, the ⋯ menu holds only the reader's own items and the exports.
  const wide = parts(false);
  assert.equal(wide.tree.props.role, 'toolbar');
  assert.ok(has(wide.pages, 'probe-position') && has(wide.pages, 'probe-view'));
  assert.ok(zoomSelect(wide.pages), 'zoom sits in the bar on wide screens');
  assert.ok(texts(wide.pages).includes('EPUB'), 'the format badge shows on wide screens');
  for (const name of ['画笔标注', '框选区域', '全屏阅读']) {
    assert.ok(buttonNamed(wide.row, name), `${name} sits in the bar on wide screens`);
    assert.ok(!buttonNamed(wide.menu, name), `${name} is not repeated in ⋯ on wide screens`);
  }
  assert.ok(has(wide.row, 'probe-actions') && has(wide.row, 'probe-status'));
  assert.ok(has(wide.menu, 'probe-menu'), 'the reader adds its own ⋯ items');
  const exportLinks = wide.menu.filter((node) => node.type === 'a');
  assert.deepEqual(
    exportLinks.map((node) => node.props.href),
    [
      '/api/papers/p%2F1/reading-export?format=markdown',
      '/api/papers/p%2F1/canvas-export?format=obsidian_zip',
      '/api/papers/p%2F1/canvas-export?format=docx',
      '/api/papers/p%2F1/canvas-export?format=html',
      '/api/papers/p%2F1/reading-export?format=json',
    ],
    'the shared ⋯ menu carries the five exports',
  );
  assert.ok(texts(wide.menu).includes('含页码'), 'each reader says what its export contains');

  // Narrow (≤ 540px): place, the way back, sidebar, search and ⋯ stay; the rest is one tap away.
  const narrow = parts(true);
  assert.ok(has(narrow.pages, 'probe-position'), 'the place stays in the bar');
  assert.ok(
    narrow.pages.some((node) => node.type?.name === 'ReaderBackButton' && node.props.compact),
    'the way back stays in the bar, compact',
  );
  assert.ok(!zoomSelect(narrow.pages) && !has(narrow.pages, 'probe-view'));
  assert.ok(!texts(narrow.pages).includes('EPUB'), 'no format badge on narrow screens (B3)');
  assert.ok(has(narrow.row, 'probe-actions') && buttonNamed(narrow.row, '更多工具'));
  assert.ok(zoomSelect(narrow.menu), 'zoom is reachable in ⋯ on narrow screens');
  assert.ok(has(narrow.menu, 'probe-view'), 'the view switch is reachable in ⋯');
  for (const [name, click] of [
    ['画笔标注', 'ink'],
    ['框选区域', 'area'],
    ['全屏阅读', 'fullscreen'],
  ]) {
    assert.ok(!buttonNamed(narrow.row, name), `${name} leaves the bar on narrow screens`);
    const item = buttonNamed(narrow.menu, name);
    assert.ok(item, `${name} is reachable in ⋯ on narrow screens`);
    item.props.onClick();
    assert.equal(clicks.at(-1), click, `${name} in ⋯ does what the bar button did`);
  }
  assert.equal(narrow.menu.filter((node) => node.type === 'a').length, 5);

  // Without matchMedia the bar keeps everything, as on a wide screen.
  const bare = toolbarWith({ addEventListener() {}, removeEventListener() {} });
  assert.ok(
    buttonNamed(elements(mount(bare.ReaderToolbar, props).render()), '画笔标注')?.props[
      'aria-label'
    ],
    'no matchMedia: the toggles stay in the bar',
  );
  // Without anchor positioning (older iOS Safari) ⋯ is placed for a menu min(280, width − 24) px
  // wide; at ≤ 600px the menu is exactly that wide, so it never runs off the right edge.
  assert.match(paperToolbarTsx, /const popW = Math\.min\(280, window\.innerWidth - 24\);/);
  assert.match(
    paperReaderCss,
    /@media \(max-width: 600px\) \{\s*\.reader-tools-popover\[popover\] \{(?=[^}]*\bmin-width: 0;)(?=[^}]*[\s;]width: min\(280px, calc\(100vw - 24px\)\))/,
    'the narrow ⋯ menu is as wide as its fallback position assumes, below 304px too',
  );
  // …and what is in it fits that width: one shrinkable column, selects that can narrow.
  assert.match(
    ruleBody(paperReaderCss, '.reader-tools-popover-body'),
    /grid-template-columns:\s*minmax\(0,\s*1fr\)/,
  );
  assert.match(ruleBody(paperReaderCss, '.reader-tools-popover-body select'), /min-width:\s*0/);
});

// B1 on narrow screens: the counter turns compact (12/48) so the way back still fits.
criterion('B1 (narrow)', () => {
  const counterText = (narrow) => {
    const toolbar = toolbarAt(narrow);
    const { WebArticleToolbar } = load(
      '../src/reader/WebArticleToolbar.tsx',
      {
        './PaperReaderToolbar': toolbar,
        './ReaderIcon': { ReaderIcon: function ReaderIcon() {} },
        './reading-progress': { WEB_ZOOM_LEVELS: [1, 1.15] },
        './flow-typography': { FLOW_LINE_HEIGHTS: [], FLOW_PAGE_WIDTHS: [] },
        './WebTextSearch': { WebTextSearch: function WebTextSearch() {} },
        '../app/usage': { track: () => {} },
        '../ui/popover.css': {},
      },
      { window: fakeWindow(narrow) },
    );
    const bar = mount(WebArticleToolbar, {
      paperId: 'web-1',
      snapshot: null,
      outlineCount: 48,
      currentSectionIdx: 11,
      currentSectionTitle: '第 12 章',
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
    assert.equal(bar.type, toolbar.ReaderToolbar, 'WebArticleToolbar renders ReaderToolbar');
    const counter = elements(bar.props.position).find((node) =>
      node.props?.className?.split(' ').includes('web-section-counter'),
    );
    return texts(counter).join('');
  };
  assert.equal(counterText(false), '12 / 48 节');
  assert.equal(counterText(true), '12/48', 'compact section counter on narrow screens');
});
assert.deepEqual(failures, [], `#74 toolbar criteria failed:\n${failures.join('\n')}`);

console.log('Mobile & touch layout adaptation contracts passed.');
