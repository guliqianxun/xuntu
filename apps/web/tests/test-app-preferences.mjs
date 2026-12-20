import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  APP_PREFERENCES_EVENT,
  DEFAULT_PREFERENCES,
  PREFERENCES_KEY,
  THEME_SNAPSHOT_KEY,
  applyThemeToDocument,
  loadAppPreferences,
  loadPreferences,
  nextQuickThemeMode,
  normalizeAppPreferences,
  parsePreferences,
  resolveThemeMode,
  savePreferences,
} from '../src/app/app-preferences.ts';
import { DEFAULT_THEME_SPEC, THEME_SPEC_SCHEMA } from '../src/app/theme-palette.ts';

assert.equal(DEFAULT_PREFERENCES.showZoteroSidebar, false, 'Zotero sidebar must default to false');
assert.equal(
  loadAppPreferences,
  loadPreferences,
  'loadAppPreferences alias must match loadPreferences',
);

for (const raw of [null, '', '{broken', 'null', '[]', '{"version":2,"textLayerMode":"machine"}']) {
  assert.deepEqual(
    parsePreferences(raw),
    DEFAULT_PREFERENCES,
    'unreadable or future preferences must not break startup',
  );
}
assert.deepEqual(
  parsePreferences(
    JSON.stringify({
      version: 1,
      nickname: 10,
      textLayerMode: 'unknown',
      importMode: 'unknown',
      showZoteroSidebar: 'yes',
      themeMode: 'neon',
      pdfPageTone: 'invert',
      locale: 'fr',
      translateTo: 'fr',
    }),
  ),
  DEFAULT_PREFERENCES,
);
// A preference a newer build dropped (where 译 / 查 results show) is ignored, not kept or fatal.
assert.equal('glossPlacement' in normalizeAppPreferences({ glossPlacement: 'pill' }), false);
assert.equal(normalizeAppPreferences(null).showZoteroSidebar, false);
assert.equal(normalizeAppPreferences({ showZoteroSidebar: true }).showZoteroSidebar, true);
assert.equal(normalizeAppPreferences({ showZoteroSidebar: 1 }).showZoteroSidebar, false);
// 寻之's growth is shown unless turned off; only an explicit false turns it off.
assert.equal(DEFAULT_PREFERENCES.showXunzhiGrowth, true);
assert.equal(normalizeAppPreferences({}).showXunzhiGrowth, true);
assert.equal(normalizeAppPreferences({ showXunzhiGrowth: false }).showXunzhiGrowth, false);
assert.equal(normalizeAppPreferences({ showXunzhiGrowth: 'no' }).showXunzhiGrowth, true);
// What 寻之 brings back: on unless turned off, Zotero's too.
assert.equal(DEFAULT_PREFERENCES.recallQuotes, true);
assert.equal(DEFAULT_PREFERENCES.recallZotero, true);
assert.equal(normalizeAppPreferences({ recallQuotes: false }).recallQuotes, false);
assert.equal(normalizeAppPreferences({ recallZotero: false }).recallZotero, false);

const storage = new Map();
const saved = savePreferences(
  { setItem: (key, value) => storage.set(key, value) },
  {
    nickname: '  论文读者  ',
    textLayerMode: 'native',
    renderMath: false,
    importMode: 'server',
    showZoteroSidebar: true,
    themeMode: 'parchment',
    pdfPageTone: 'warm',
  },
);
assert.equal(saved.nickname, '论文读者');
assert.equal(saved.renderMath, false);
assert.equal(saved.showZoteroSidebar, true);
assert.equal(saved.themeMode, 'parchment');
assert.equal(saved.pdfPageTone, 'warm');
assert.deepEqual(
  parsePreferences(storage.get(PREFERENCES_KEY)),
  saved,
  'preferences survive reloading',
);
const legacyV1 = parsePreferences(JSON.stringify({ version: 1, textLayerMode: 'auto' }));
assert.equal(legacyV1.renderMath, true, 'legacy v1 preferences without renderMath default true');
assert.equal(
  legacyV1.showZoteroSidebar,
  false,
  'legacy v1 preferences without showZoteroSidebar default false',
);
assert.equal(legacyV1.themeMode, 'system', 'legacy v1 preferences default to system theme');
assert.equal(legacyV1.pdfPageTone, 'original', 'legacy v1 preferences default to original pdf');
assert.deepEqual(
  legacyV1.theme,
  DEFAULT_THEME_SPEC,
  'legacy v1 preferences without theme default to xuntu-theme@1 default spec',
);
assert.equal(legacyV1.locale, 'zh', 'an install from before the languages stays Chinese');
assert.equal(legacyV1.translateTo, 'interface');
assert.equal(resolveThemeMode('system', true), 'dark');
assert.equal(resolveThemeMode('system', false), 'light');
assert.equal(resolveThemeMode('parchment', true), 'parchment');
assert.equal(nextQuickThemeMode('light'), 'parchment');
assert.equal(nextQuickThemeMode('parchment'), 'dark');
assert.equal(nextQuickThemeMode('dark'), 'light');

// Verify window CustomEvent broadcast on savePreferences
const dispatchedEvents = [];
globalThis.window = {
  dispatchEvent: (ev) => {
    dispatchedEvents.push(ev);
    return true;
  },
};
try {
  savePreferences(
    { setItem: (key, value) => storage.set(key, value) },
    { ...DEFAULT_PREFERENCES, showZoteroSidebar: true },
  );
  assert.equal(dispatchedEvents.length, 1);
  assert.equal(dispatchedEvents[0].type, APP_PREFERENCES_EVENT);
  assert.equal(dispatchedEvents[0].detail.showZoteroSidebar, true);
} finally {
  delete globalThis.window;
}

const metaAttrs = new Map();
const mockDoc = {
  documentElement: { dataset: {}, style: {} },
  getElementById: (id) =>
    id === 'xuntu-theme-color' ? { setAttribute: (k, v) => metaAttrs.set(k, v) } : null,
};
assert.equal(
  applyThemeToDocument({ themeMode: 'system', pdfPageTone: 'dim' }, mockDoc, true),
  'dark',
);
assert.equal(mockDoc.documentElement.dataset.theme, 'dark');
assert.equal(mockDoc.documentElement.dataset.pdfTone, 'dim');
assert.equal(mockDoc.documentElement.style.colorScheme, 'dark');
assert.equal(metaAttrs.get('content'), '#111715');

// Theme token application, zero-FOUC snapshot persistence, and clean reset to default
const styleVars = new Map();
const richMockDoc = {
  documentElement: {
    dataset: {},
    style: {
      colorScheme: '',
      setProperty: (k, v) => styleVars.set(k, v),
      removeProperty: (k) => styleVars.delete(k),
    },
  },
  getElementById: () => null,
};
const customTheme = {
  schema: THEME_SPEC_SCHEMA,
  accentPreset: 'custom',
  customAccentHex: '#2b4f81',
  cardEffect: 'solid',
};
applyThemeToDocument(
  { themeMode: 'light', pdfPageTone: 'original', theme: customTheme },
  richMockDoc,
  false,
);
assert.ok(styleVars.has('--accent-solid'), 'custom theme must write --accent-solid');
assert.ok(styleVars.has('--brand-seal-node'), 'custom theme must write --brand-seal-node');
assert.equal(styleVars.has('--status-danger-ink'), false, 'status tokens must never be overridden');

applyThemeToDocument(
  { themeMode: 'light', pdfPageTone: 'original', theme: DEFAULT_THEME_SPEC },
  richMockDoc,
  false,
);
assert.equal(styleVars.size, 0, 'restoring default accent must clear all custom inline overrides');

const snapshotStore = new Map();
const fullStorage = {
  setItem: (k, v) => snapshotStore.set(k, v),
  removeItem: (k) => snapshotStore.delete(k),
};
savePreferences(fullStorage, { ...DEFAULT_PREFERENCES, theme: customTheme });
const snap = JSON.parse(snapshotStore.get(THEME_SNAPSHOT_KEY));
assert.equal(snap.schema, THEME_SPEC_SCHEMA);
assert.ok(snap.tokens.light['--accent-solid'] && snap.tokens.dark['--accent-solid']);
savePreferences(fullStorage, { ...DEFAULT_PREFERENCES, theme: DEFAULT_THEME_SPEC });
assert.equal(
  snapshotStore.has(THEME_SNAPSHOT_KEY),
  false,
  'restoring default accent must remove cached FOUC snapshot',
);

assert.throws(
  () =>
    savePreferences(
      {
        setItem: () => {
          throw new Error('QuotaExceededError');
        },
      },
      saved,
    ),
  /QuotaExceededError/,
  'failed persistence must reach the UI instead of reporting success',
);
assert.equal(
  parsePreferences(JSON.stringify({ version: 1, nickname: 'a'.repeat(100) })).nickname.length,
  32,
);

// Clean Zotero-free workspace contracts in PaperLibrary & AppToolbar
// PaperLibrary and the modules split out of it (#36).
const paperLibrarySource = [
  'PaperLibrary.tsx',
  'useLibraryView.ts',
  'LibrarySidebar.tsx',
  'LibraryImportDialogs.tsx',
]
  .map((file) => readFileSync(new URL(`../src/library/${file}`, import.meta.url), 'utf8'))
  .join('\n');
const appToolbarSource = readFileSync(
  new URL('../src/app/AppToolbar.tsx', import.meta.url),
  'utf8',
);

const popoverStart = paperLibrarySource.indexOf('id="library-import-popover"');
const popoverEnd = paperLibrarySource.indexOf('</div>', popoverStart);
const popoverMarkup = paperLibrarySource.slice(popoverStart, popoverEnd);
assert.equal(
  popoverMarkup.includes('从 Zotero 导入'),
  false,
  'Hero #library-import-popover must not show direct Zotero import item',
);
assert.ok(
  popoverMarkup.includes('更多文献导入（设置 → 文献导入）') &&
    popoverMarkup.includes("detail: { section: 'import' }"),
  'Hero #library-import-popover must link to settings -> import section',
);
assert.match(
  paperLibrarySource,
  /showMenu=\{activeSelection !== 'rss'\}[\s\S]*\{showMenu && \(\s*<div\s+id="library-import-popover"/,
  'the 导入 ▾ menu exists only outside the inbox, beside its trigger (#36)',
);
assert.match(
  paperLibrarySource,
  /effectiveShowZoteroSidebar\s*&&\s*zoteroCollections\.length\s*>\s*0\s*&&\s*\(\s*<div className="zotero-subcollection-group"/,
  'PaperLibrary must gate zotero-subcollection-group behind showZoteroSidebar',
);
assert.match(
  paperLibrarySource,
  /selected === 'zotero' && effectiveShowZoteroSidebar && zoteroCollections\.length > 0/,
  "PaperLibrary must fall back selected === 'zotero' cleanly to 'all' when Zotero sidebar is hidden",
);
assert.ok(
  appToolbarSource.includes('在文献库侧栏显示 Zotero 来源分类树') &&
    appToolbarSource.includes('仅作为导入来源（保持主侧栏清爽）'),
  "AppToolbar 'import' settings section must expose showZoteroSidebar choice",
);

console.log(
  'App preferences validation, Zotero-free workspace defaults, theme resolution, persistence and storage failures passed',
);
