// Ratchet for size, the twin of tests/invariants/test_file_size.py (AGENTS.md §7): a source file
// has at most 1,500 lines and a function at most 300. What was already over when this check came
// in (#94) is listed below with its size, and that number may only go down: PaperReader.tsx was
// split to 1,581 lines and grew back to 1,734 because nothing held it.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import ts from 'typescript';

const SRC = new URL('../src/', import.meta.url);
const CODE = /\.[cm]?[jt]sx?$/; // style sheets are #42
const MAX_FILE = 1500;
const MAX_FUNCTION = 300;

/** The name a function goes by: its own, or that of the variable or property it is given to, also
 * through a call (`const Row = memo(() => …)`). A callback without one has no name. */
function functionName(node, source) {
  if (node.name) return node.name.getText(source);
  if (ts.isConstructorDeclaration(node)) return 'constructor';
  let holder = node.parent;
  while (ts.isCallExpression(holder) || ts.isParenthesizedExpression(holder)) {
    holder = holder.parent;
  }
  const named = ts.isVariableDeclaration(holder) || ts.isPropertyAssignment(holder);
  return named || ts.isPropertyDeclaration(holder) ? holder.name.getText(source) : null;
}

/** Lines of every file (src-relative path → source), and of every function in it as
 * "file:outer.inner". A callback without a name counts towards the function around it. */
function measure(files) {
  const found = new Map();
  for (const [file, text] of files) {
    found.set(file, text.split('\n').length - (text.endsWith('\n') ? 1 : 0));
    const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
    const line = (position) => source.getLineAndCharacterOfPosition(position).line;
    const visit = (node, outer) => {
      let name = outer;
      if (ts.isFunctionLike(node) && node.body) {
        const own = functionName(node, source) ?? (outer ? null : '(anonymous)');
        if (own) {
          name = outer ? `${outer}.${own}` : own;
          const key = `${file}:${name}`; // the larger one, if a name is defined twice
          const lines = line(node.end) - line(node.getStart(source)) + 1;
          found.set(key, Math.max(lines, found.get(key) ?? 0));
        }
      }
      ts.forEachChild(node, (child) => visit(child, name));
    };
    visit(source, '');
  }
  return found;
}

function checkSizes(found, known) {
  const problems = [];
  for (const [name, lines] of found) {
    const limit = name.includes(':') ? MAX_FUNCTION : MAX_FILE;
    const listed = known[name];
    if (listed === undefined) {
      if (lines > limit) problems.push(`${name} has ${lines} lines, over ${limit}: split it`);
    } else if (lines > listed) {
      problems.push(`${name} grew from ${listed} to ${lines} lines: move something out of it`);
    } else if (lines <= limit) {
      problems.push(`${name} is down to ${lines} lines: delete it from KNOWN_LARGE`);
    } else if (lines < listed) {
      problems.push(`${name} is down to ${lines} lines: write that in KNOWN_LARGE`);
    }
  }
  for (const name of Object.keys(known)) {
    if (!found.has(name)) problems.push(`${name} is gone: delete it from KNOWN_LARGE`);
  }
  return problems;
}

// "file" or "file:function" → lines. Lower a number or delete an entry; never add or raise one.
const KNOWN_LARGE = {
  'agent/PiAgentDrawer.tsx': 1733,
  'agent/PiAgentDrawer.tsx:PiAgentDrawer': 1146,
  'app/AppToolbar.tsx:ToolbarPanel': 412,
  'app/DataMigrationPanel.tsx:DataMigrationPanel': 656,
  'app/ServerSettings.tsx': 2001,
  'app/ServerSettings.tsx:ServerSettings': 1378,
  'canvas/TopicCanvasPage.tsx:TopicCanvasPage': 492,
  'guide/FrameworkReview.tsx:FrameworkReview': 428,
  'guide/InfiniteObjectCanvas.tsx': 1537,
  'guide/InfiniteObjectCanvas.tsx:ObjectCanvasSurface': 1265,
  'guide/ObjectStreamPanel.tsx:ObjectStreamPanel': 625,
  'guide/ReadingGuide.tsx': 2116,
  'guide/ReadingGuide.tsx:ReadingGuide': 1977,
  'guide/ReadingRelationGraph.tsx:ReadingRelationGraph': 987,
  'library/AnalyticsCenterDialog.tsx:AnalyticsCenterDialog': 576,
  'library/BatchImportDialog.tsx:BatchImportDialog': 467,
  'library/LibraryBatchBar.tsx:LibraryBatchBar': 363,
  'library/PaperComparisonDialog.tsx:PaperComparisonWorkspace': 360,
  'library/PaperLibrary.tsx:PaperLibrary': 990,
  'library/PaperList.tsx:PaperList': 354,
  'library/RssFeedView.tsx': 1920,
  'library/RssFeedView.tsx:RssFeedView': 1809,
  'library/RssFeedView.tsx:RssFeedView.renderEntryItem': 330,
  'library/RssManageDialog.tsx:RssManageDialog': 700,
  'library/UsageHabitsPane.tsx:UsageHabitsPane': 362,
  'library/WebImportDialog.tsx:WebImportDialog': 386,
  'library/ZoteroImport.tsx:ZoteroImport': 303,
  'library/custom-fields/FieldsTab.tsx:FieldEditor': 325,
  'library/custom-fields/VenuesTab.tsx:VenuesTab': 475,
  'library/useLibraryView.ts:useLibraryView': 324,
  'main.tsx:App': 834,
  'reader/ContinuousPdfPages.tsx:ContinuousPdfPages': 398,
  'reader/DocumentMaterialsPanel.tsx': 1697,
  'reader/DocumentMaterialsPanel.tsx:DocumentMaterialsPanel': 1498,
  'reader/FigureEditorDialog.tsx:FigureEditorDialog': 1111,
  'reader/PaperReader.tsx': 1734,
  'reader/PaperReader.tsx:PaperReaderDocument': 1590,
  'reader/ParsedDocumentView.tsx:ParsedDocumentView': 593,
  'reader/PdfContextMenu.tsx:PdfContextMenu': 336,
  'reader/WebArticleBlocks.tsx:WebBlockView': 510,
  'reader/WebArticleReader.tsx:WebArticleDocument': 1235,
  'reader/document-materials.ts:detectPdfHeuristicMaterials': 365,
  'reader/document-materials.ts:detectPdfHeuristicMaterials.task': 355,
  'reader/usePdfMaterialCapture.ts:usePdfMaterialCapture': 708,
  'ui/useCanvasBoard.ts:useCanvasBoard': 313,
};

// 1. The checker itself.
const lines = (count) => 'x();\n'.repeat(count);
const check = (count, known = {}) => checkSizes(measure([['a.ts', lines(count)]]), known);
assert.deepEqual(check(1500), []);
assert.deepEqual(check(1501), ['a.ts has 1501 lines, over 1500: split it']);
assert.deepEqual(check(1600, { 'a.ts': 1600 }), []);
assert.deepEqual(check(1601, { 'a.ts': 1600 }), [
  'a.ts grew from 1600 to 1601 lines: move something out of it',
]);
assert.deepEqual(check(1599, { 'a.ts': 1600 }), [
  'a.ts is down to 1599 lines: write that in KNOWN_LARGE',
]);
assert.deepEqual(check(1500, { 'a.ts': 1600 }), [
  'a.ts is down to 1500 lines: delete it from KNOWN_LARGE',
]);
assert.deepEqual(check(1, { 'b.ts': 1600 }), ['b.ts is gone: delete it from KNOWN_LARGE']);
assert.equal(measure([['a.ts', `${lines(1500)}x();`]]).get('a.ts'), 1501); // no newline at the end
const read = ['a.ts', 'a.tsx', 'a.mts', 'a.cts', 'a.js', 'a.jsx', 'a.mjs', 'a.cjs'];
assert.deepEqual(
  [...read, 'a.css', 'a.json'].filter((path) => CODE.test(path)),
  read,
);

const functions = [
  `export function Page() {\n  const save = useCallback(async () => {\n${lines(299)}  }, []);\n}`,
  `const Row = memo((props) => {\n${lines(1)}});`,
  `class Jobs {\n  constructor() {\n${lines(2)}  }\n  run = () => {\n${lines(3)}  };\n}`,
  `const api = { get(id) {\n${lines(4)}}, put: (id) => {\n${lines(7)}} };`,
  `const Wrapped = (function () {\n${lines(8)}});`,
  `function Edge() {\n${lines(298)}}`,
  `function Twice() {\n${lines(10)}}\nfunction Twice() {\n${lines(9)}}`,
  `function List() {\n  return rows.map((row) => {\n${lines(5)}  });\n}`,
  `start(() => {\n${lines(6)}});\n`,
].join('\n');
const measured = measure([['a.tsx', functions]]);
assert.deepEqual(Object.fromEntries([...measured].filter(([name]) => name.includes(':'))), {
  'a.tsx:Page': 303,
  'a.tsx:Page.save': 301,
  'a.tsx:Row': 3,
  'a.tsx:constructor': 4,
  'a.tsx:run': 5,
  'a.tsx:get': 6,
  'a.tsx:put': 9,
  'a.tsx:Wrapped': 10,
  'a.tsx:Edge': 300,
  'a.tsx:Twice': 12,
  'a.tsx:List': 9,
  'a.tsx:(anonymous)': 8,
});
assert.deepEqual(checkSizes(measured, { 'a.tsx:Page': 303 }), [
  'a.tsx:Page.save has 301 lines, over 300: split it',
]);

// 2. The real source tree.
const paths = readdirSync(SRC, { recursive: true }).map((path) => path.replaceAll('\\', '/'));
const sources = paths
  .filter((path) => CODE.test(path))
  .map((path) => [path, readFileSync(new URL(path, SRC), 'utf8')]);
assert.ok(sources.length, 'no source files under src/');
assert.deepEqual(checkSizes(measure(sources), KNOWN_LARGE), []);

console.log(`File sizes passed (${Object.keys(KNOWN_LARGE).length} listed over the limit)`);
