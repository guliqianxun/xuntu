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
const paperLibraryTsx = readWebFile('src/library/PaperLibrary.tsx');
const rssFeedViewTsx = readWebFile('src/library/RssFeedView.tsx');
const paperLibraryCss = readWebFile('src/library/paper-library.css');

assert.ok(
  paperLibraryTsx.includes('mobile-sidebar-toggle') && paperLibraryTsx.includes('is-mobile-open'),
  'PaperLibrary must provide collapsible mobile sidebar toggle',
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

console.log('Mobile & touch layout adaptation contracts passed.');
