// Where library styles live (#38). A rule belongs to the nearest common owner of everything that
// renders its classes: other domains must not depend on library stylesheets having loaded, and a
// library stylesheet keeps no class nobody renders.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { posix } from 'node:path';
import ts from 'typescript';

const SRC = new URL('../src/', import.meta.url);
const read = (rel) => readFileSync(new URL(rel, SRC), 'utf8');
const files = readdirSync(SRC, { recursive: true })
  .map((name) => name.replaceAll('\\', '/'))
  .filter((name) => /\.(tsx?|css)$/.test(name));
const code = new Map(files.filter((f) => !f.endsWith('.css')).map((f) => [f, read(f)]));
// The same sources with comments dropped: a class named only in a comment is not rendered.
const printer = ts.createPrinter({ removeComments: true });
const live = new Map(
  [...code].map(([f, text]) => [
    f,
    printer.printFile(
      ts.createSourceFile(
        f,
        text,
        ts.ScriptTarget.Latest,
        false,
        f.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
      ),
    ),
  ]),
);
const sheets = new Map(files.filter((f) => f.endsWith('.css')).map((f) => [f, read(f)]));

const word = (name) => new RegExp(`(?<![\\w-])${name.replace(/[-]/g, '\\-')}(?![\\w-])`);
/** Class names used in the selectors of a stylesheet (comments, strings and declarations stripped). */
function selectorClasses(css) {
  const selectors = css
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(["'])(?:\\.|(?!\1).)*\1/g, '""')
    .replace(/([{;])\s*[-\w]+\s*:[^;{}]*(?=[;}])/g, '$1');
  return new Set([...selectors.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)].map((m) => m[1]));
}
const definesClass = (css, name) => selectorClasses(css).has(name);
const renderedBy = (name) => [...live].filter(([, text]) => word(name).test(text)).map(([f]) => f);

// Classes only ever built from a template; the template must still exist.
const DYNAMIC = {
  'is-table': ['library/PaperList.tsx', 'asset-kind-tag is-${mat.kind}'],
  'is-equation': ['library/PaperList.tsx', 'asset-kind-tag is-${mat.kind}'],
  'is-add': ['library/custom-fields/RuleDiff.tsx', 'custom-fields-op is-${'],
  'is-change': ['library/custom-fields/RuleDiff.tsx', 'custom-fields-op is-${'],
  'is-remove': ['library/custom-fields/RuleDiff.tsx', 'custom-fields-op is-${'],
  'is-mine': ['library/RecommendMap.tsx', 'map-node is-${node.lane}'],
  'is-catch_up': ['library/RecommendMap.tsx', 'map-node is-${node.lane}'],
  'is-root': ['library/RecommendMap.tsx', 'map-node is-${node.lane}'],
};
for (const [name, [file, template]] of Object.entries(DYNAMIC)) {
  assert.ok(
    live.get(file)?.includes(template),
    `${name}: ${file} no longer builds it from ${template}`,
  );
}

// S1: every class a library stylesheet styles is rendered somewhere.
const librarySheets = [...sheets.keys()].filter((f) => f.startsWith('library/'));
const dead = librarySheets.flatMap((sheet) =>
  [...selectorClasses(sheets.get(sheet))]
    .filter((name) => !(name in DYNAMIC) && renderedBy(name).length === 0)
    .map((name) => `${sheet}: .${name}`),
);
assert.deepEqual(
  dead,
  [],
  `library stylesheets style classes nothing renders:\n${dead.join('\n')}`,
);

// S4: rules other domains render live with their nearest common owner, not in library/.
const HOMES = {
  'anchored-popover': 'ui/popover.css', // library menus, guide/ArrangeMenu, reader toolbars, CitationHover
  'popover-menu-item': 'ui/popover.css', // library menus, guide/ArrangeMenu
  'reader-tools-popover': 'reader/paper-reader.css', // both readers' toolbars
  'workspace-loading': 'style.css', // main.tsx
  'xunzhi-growth-notice': 'style.css', // main.tsx
  'extraction-format': 'app/app-toolbar.css', // app/ServerSettings
};
for (const [name, home] of Object.entries(HOMES)) {
  const stray = librarySheets.filter((sheet) => definesClass(sheets.get(sheet), name));
  assert.deepEqual(
    stray,
    [],
    `.${name} is rendered outside library/ but styled in ${stray.join(', ')}`,
  );
  assert.ok(definesClass(sheets.get(home), name), `.${name} should be styled in ${home}`);
}
assert.ok(
  /\.paper-icon\.is-mini\b/.test(sheets.get('style.css')) &&
    librarySheets.every((sheet) => !/\.paper-icon\.is-mini\b/.test(sheets.get(sheet))),
  '.paper-icon.is-mini (library) sits with .paper-icon in style.css',
);
// critique/ReviewChecksDialog borrows the library dialog look: its base rules are shared. Library
// sheets may still scope their own dialogs' overrides under .library-dialog.
const DIALOG_BASE = [
  '.library-dialog form > label',
  ".library-dialog input:not([type='checkbox'])",
  '.library-dialog .ui-dialog-body footer',
  '.library-dialog .danger',
];
for (const selector of DIALOG_BASE) {
  // also inside a selector list: `.library-dialog select, .library-dialog textarea {`
  const used = new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*[,{]`);
  const stray = librarySheets.filter((sheet) => used.test(sheets.get(sheet)));
  assert.deepEqual(stray, [], `${selector} is the shared dialog base but sits in ${stray}`);
  assert.ok(sheets.get('ui/library-dialog.css').includes(selector), `${selector} belongs in ui/`);
}

// A shared base is imported by every component that renders it, so no domain relies on another
// domain's stylesheet having loaded first. Not primitives.css: style.css comes last in main.tsx, so
// a base there would override each menu's or dialog's own rule of equal specificity.
const relImport = (from, to) => {
  const rel = posix.relative(posix.dirname(from), to);
  return rel.startsWith('.') ? rel : `./${rel}`;
};
const SHARED_BASES = {
  'ui/popover.css': ['anchored-popover', 'popover-menu-item'],
  'ui/library-dialog.css': ['library-dialog'],
};
let baseUsers = 0;
for (const [sheet, names] of Object.entries(SHARED_BASES)) {
  const users = [...live]
    .filter(([f, text]) => !f.startsWith('ui/') && names.some((name) => word(name).test(text)))
    .map(([f]) => f);
  baseUsers += users.length;
  const missing = users.filter((f) => !code.get(f).includes(`import '${relImport(f, sheet)}';`));
  assert.deepEqual(missing, [], `render ${names.join(' / ')} without importing ${sheet}`);
}
assert.ok(baseUsers >= 13, `expected the shared-base users, found ${baseUsers}`);

// Every stylesheet is imported by some module or @import-ed by another stylesheet.
const imported = (sheet) =>
  [...code, ...sheets].some(([from, text]) => {
    const rel = relImport(from, sheet);
    return text.includes(`import '${rel}'`) || text.includes(`@import '${rel}'`);
  });
const orphans = [...sheets.keys()].filter((sheet) => !imported(sheet));
assert.deepEqual(orphans, [], `stylesheets nothing imports: ${orphans.join(', ')}`);

console.log(
  `Library stylesheets passed (${librarySheets.length} sheets, ${baseUsers} shared-base users)`,
);
