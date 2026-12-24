// Ratchet for frontend dependency direction, the twin of tests/test_layering.py: imports point
// down ui → app → feature domains; main.tsx and boot.ts assemble everything and may import
// anything. A feature domain reaching into another domain is cross-domain debt.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { posix } from 'node:path';
import ts from 'typescript';

const SRC = new URL('../src/', import.meta.url);
const RANK = { ui: 0, app: 1, library: 2, reader: 2, guide: 2, critique: 2, agent: 2, canvas: 2 };
const CODE = /\.(ts|tsx|mts|mjs)$/;

/** Every import of `files` (src-relative path → source) that points up or across domains. */
function crossings(files) {
  const found = new Set();
  for (const [from, source] of files) {
    const layer = from.split('/')[0];
    if (!(layer in RANK)) continue; // the shell (main.tsx, boot.ts)
    for (const { fileName } of ts.preProcessFile(source, true, true).importedFiles) {
      if (!fileName.startsWith('.')) continue;
      const base = posix.normalize(posix.join(posix.dirname(from), fileName));
      const to =
        ['', '.ts', '.tsx', '/index.ts', '/index.tsx']
          .map((suffix) => base + suffix)
          .find((path) => files.has(path)) ?? base;
      const target = to.split('/')[0];
      if (target === layer || !(target in RANK)) continue;
      if (RANK[target] < RANK[layer]) continue;
      found.add(`${from} -> ${to}`);
    }
  }
  return found;
}

function sources(dir = SRC, prefix = '') {
  const files = new Map();
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const rel = prefix + entry.name;
    if (entry.isDirectory()) {
      for (const [path, text] of sources(new URL(`${entry.name}/`, dir), `${rel}/`)) {
        files.set(path, text);
      }
    } else if (CODE.test(entry.name) && !entry.name.endsWith('.d.mts')) {
      files.set(rel, readFileSync(new URL(entry.name, dir), 'utf8'));
    }
  }
  return files;
}

// Known upward and cross-domain imports, frozen so the debt cannot grow. Delete an entry when its
// import is removed; never add one. ui/ and app/ -> library/ may never appear here.
const KNOWN_CROSS_DOMAIN = new Set([
  'agent/PiAgentDrawer.tsx -> library/WebImportDialog.tsx',
  'agent/PiAgentDrawer.tsx -> library/rss-types.ts',
  'app/AppToolbar.tsx -> reader/highlight-editor-state.ts',
  'app/app-preferences.ts -> reader/automatic-text-layer.ts',
  'critique/CritiquePanel.tsx -> guide/reading-guide.ts',
  'critique/ReviewCandidates.tsx -> guide/reading-guide.ts',
  'critique/review.ts -> guide/reading-guide.ts',
  'guide/ArgumentGraphInspector.tsx -> reader/ReaderIcon.tsx',
  'guide/ArrangeMenu.tsx -> library/popover-position.ts',
  'guide/InfiniteObjectCanvas.tsx -> reader/ReaderIcon.tsx',
  'guide/InfiniteObjectCanvas.tsx -> reader/document-materials.ts',
  'guide/InfiniteObjectCanvas.tsx -> reader/paper-reader-state.ts',
  'guide/ObjectStreamPanel.tsx -> reader/document-materials.ts',
  'guide/ObjectStreamPanel.tsx -> reader/paper-reader-state.ts',
  'guide/PendingReadingSource.tsx -> reader/ReaderIcon.tsx',
  'guide/ReadingGuide.tsx -> reader/ReaderIcon.tsx',
  'guide/ReadingGuide.tsx -> reader/document-materials.ts',
  'guide/ReadingGuide.tsx -> reader/paper-reader-state.ts',
  'guide/ReadingRelationGraph.tsx -> reader/ReaderIcon.tsx',
  'guide/ReadingSourcePreview.tsx -> reader/pdf-positions.mjs',
  'guide/object-canvas.ts -> reader/document-materials.ts',
  'guide/object-canvas.ts -> reader/paper-reader-state.ts',
  'guide/reading-guide.ts -> reader/machine-text-selection.ts',
  'guide/reading-guide.ts -> reader/paper-reader-state.ts',
  'guide/reading-guide.ts -> reader/pdf-positions.mjs',
  'library/AnalyticsCenterDialog.tsx -> reader/reading-place.ts',
  'library/FootprintsPane.tsx -> reader/reading-place.ts',
  'library/FootprintsPane.tsx -> reader/reading-time.ts',
  'library/PaperLibrary.tsx -> critique/critique.ts',
  // PaperLibrary's own Seal and verdict imports, moved with the rows and the ⋯ menu (#36).
  'library/PaperList.tsx -> critique/Seal.tsx',
  'library/PaperRowMenu.tsx -> critique/Seal.tsx',
  'library/PaperRowMenu.tsx -> critique/critique.ts',
  'library/VerdictGradesDialog.tsx -> critique/critique.ts',
  'library/custom-fields.ts -> critique/critique.ts',
  'library/library-state.ts -> critique/critique.ts',
  'reader/DocumentMaterialsPanel.tsx -> library/library-state.ts',
  'reader/PaperReader.tsx -> agent/KeptConversations.tsx',
  'reader/PaperReader.tsx -> agent/kept-conversations.ts',
  'reader/PaperReader.tsx -> critique/CritiquePanel.tsx',
  'reader/PaperReader.tsx -> critique/critique.ts',
  'reader/PaperReader.tsx -> critique/review.ts',
  'reader/PaperReader.tsx -> guide/InfiniteObjectCanvas.tsx',
  'reader/PaperReader.tsx -> guide/ObjectStreamPanel.tsx',
  'reader/PaperReader.tsx -> guide/ReadingGuide.tsx',
  'reader/PaperReader.tsx -> guide/object-canvas.css',
  'reader/PaperReader.tsx -> guide/reading-guide.css',
  'reader/PaperReader.tsx -> guide/reading-guide.ts',
  'reader/PaperReader.tsx -> library/library-state.ts',
  'reader/PaperReaderAnnotations.tsx -> critique/critique.ts',
  'reader/PaperReaderAnnotations.tsx -> critique/review.ts',
  'reader/PaperReaderToolbar.tsx -> library/copy-bibtex.ts',
  'reader/PdfContextMenu.tsx -> critique/critique.ts',
  'reader/WebArticlePanels.tsx -> guide/reading-guide.ts',
  'reader/WebArticleReader.tsx -> agent/KeptConversations.tsx',
  'reader/WebArticleReader.tsx -> agent/kept-conversations.ts',
  'reader/WebArticleReader.tsx -> critique/CritiqueMarks.tsx',
  'reader/WebArticleReader.tsx -> critique/CritiquePanel.tsx',
  'reader/WebArticleReader.tsx -> critique/critique.ts',
  'reader/WebArticleReader.tsx -> critique/review.ts',
  'reader/WebArticleReader.tsx -> guide/InfiniteObjectCanvas.tsx',
  'reader/WebArticleReader.tsx -> guide/ObjectStreamPanel.tsx',
  'reader/WebArticleReader.tsx -> guide/ReadingGuide.tsx',
  'reader/WebArticleReader.tsx -> guide/object-canvas.css',
  'reader/WebArticleReader.tsx -> guide/object-canvas.ts',
  'reader/WebArticleReader.tsx -> guide/reading-guide.css',
  'reader/WebArticleReader.tsx -> guide/reading-guide.ts',
  'reader/WebArticleReader.tsx -> library/library-state.ts',
  'reader/WebArticleReader.tsx -> library/useFormatPlugins.ts',
  'reader/WebSelectionMenus.tsx -> critique/critique.ts',
  'reader/document-materials.ts -> guide/reading-guide.ts',
  'reader/reader-split.ts -> guide/reading-guide.ts',
  'reader/usePdfGuideBridge.ts -> guide/reading-guide.ts',
  'reader/usePdfMaterialCapture.ts -> guide/reading-guide.ts',
  'reader/useReaderSidebar.ts -> guide/reading-guide.ts',
  'reader/useWebSelection.ts -> guide/reading-guide.ts',
  'reader/web-article-selection.ts -> guide/reading-guide.ts',
  'reader/web-article-state.ts -> guide/reading-guide.ts',
]);

// 1. The checker itself: an unlisted upward import is caught, downward ones are not.
const probe = crossings(
  new Map([
    ['ui/Probe.tsx', "import { api } from '../app/api';\nimport { Badge } from './Badge';"],
    ['ui/Badge.tsx', ''],
    ['app/api.ts', "import { Badge } from '../ui/Badge';"],
    ['app/Shell.tsx', "import type { LibraryPaper } from '../library/library-state';"],
    ['library/library-state.ts', "export { api } from '../app/api';"],
    ['library/Row.tsx', "const lazy = () => import('../reader/PaperReader');"],
    ['reader/PaperReader.tsx', ''],
    ['main.tsx', "import { Row } from './library/Row';"],
  ]),
);
assert.deepEqual(
  [...probe].sort(),
  [
    'app/Shell.tsx -> library/library-state.ts',
    'library/Row.tsx -> reader/PaperReader.tsx',
    'ui/Probe.tsx -> app/api.ts',
  ],
  'type-only and dynamic imports count; downward imports and the shell do not',
);

// 2. The real source tree.
for (const entry of KNOWN_CROSS_DOMAIN) {
  assert.doesNotMatch(entry, /^ui\/|^app\/\S+ -> library\//, `may not be frozen: ${entry}`);
}
const actual = crossings(sources());
const added = [...actual].filter((entry) => !KNOWN_CROSS_DOMAIN.has(entry)).sort();
const paid = [...KNOWN_CROSS_DOMAIN].filter((entry) => !actual.has(entry)).sort();
assert.deepEqual(added, [], 'new upward or cross-domain import: depend on a lower layer instead');
assert.deepEqual(paid, [], 'debt paid: remove these entries from KNOWN_CROSS_DOMAIN');

// 3. PaperLibrary stays an assembly, not a switchboard (#36).
const paperLibrary = readFileSync(new URL('library/PaperLibrary.tsx', SRC), 'utf8');
const lines = paperLibrary.split('\n').length - (paperLibrary.endsWith('\n') ? 1 : 0);
const states = paperLibrary.match(/\buseState\s*[<(]/g)?.length ?? 0;
assert.ok(lines <= 1200, `PaperLibrary.tsx has ${lines} lines; keep it at most 1200`);
assert.ok(states <= 18, `PaperLibrary.tsx has ${states} useState; keep it at most 18`);

console.log(`Frontend layering passed (${actual.size} frozen cross-domain imports)`);
