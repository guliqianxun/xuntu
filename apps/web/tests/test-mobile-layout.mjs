import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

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
const paperLibraryCss = readWebFile('src/library/paper-library.css');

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
  /webInkPage\s*=\s*hasCompanionPdf\s*\?\s*0\s*:\s*1/,
  'Companion HTML ink strokes must isolate on page 0 without colliding with PDF page 1',
);
assert.match(
  webReaderTsx,
  /return\s*\(\)\s*=>\s*onNavigationBlockedChange\?\.\(false\)/,
  'WebArticleReader must clear navigationBlocked on unmount',
);
assert.ok(
  paperReaderCss.includes('.paper-reader-selection:not(.web-selection-popover)'),
  'Mobile PDF selection bottom placement must not override .web-selection-popover top placement',
);

// 5. One-click fullscreen reading & mobile banner/chrome reduction
const paperToolbarTsx = readWebFile('src/reader/PaperReaderToolbar.tsx');
const webToolbarTsx = readWebFile('src/reader/WebArticleToolbar.tsx');
assert.ok(
  paperToolbarTsx.includes('export function ReaderFullscreenButton'),
  'PaperReaderToolbar must export shared ReaderFullscreenButton',
);
assert.ok(
  paperReaderTsx.includes('<ReaderFullscreenButton') &&
    webToolbarTsx.includes('<ReaderFullscreenButton'),
  'Both PDF and web/HTML readers must provide one-click fullscreen toggle',
);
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

console.log('Mobile & touch layout adaptation contracts passed.');
