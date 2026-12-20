import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  applyThemeToDocument,
  shownBackground,
  subscribeMissingImages,
} from '../src/app/app-preferences.ts';
import {
  addWallpaper,
  planBackgroundUpload,
  reconcileWallpapers,
  removeWallpaper,
} from '../src/app/appearance-backgrounds.ts';
import {
  BACKGROUND_PRESETS,
  DEFAULT_THEME_SPEC,
  contrastRatio,
  hexToRgb,
  normalizeThemeSpec,
  resolveBackground,
  resolveSurfaceTokens,
} from '../src/app/theme-palette.ts';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const BASES = ['light', 'parchment', 'dark'];
const IMAGE_ID = '0123456789abcdef0123456789abcdef';

// 1. ThemeSpec.background defaults and normalization (old specs keep working)
assert.equal(DEFAULT_THEME_SPEC.backgroundMode, 'default');
assert.equal(DEFAULT_THEME_SPEC.backgroundPreset, 'none');
assert.equal(DEFAULT_THEME_SPEC.backgroundColor, '');
assert.equal(DEFAULT_THEME_SPEC.backgroundImageId, null);
assert.equal(DEFAULT_THEME_SPEC.backgroundScope, 'workbench');
assert.equal(DEFAULT_THEME_SPEC.backgroundOverlay, 78);
assert.equal(DEFAULT_THEME_SPEC.backgroundBlur, 0);
assert.equal(DEFAULT_THEME_SPEC.cardEffect, 'solid');
assert.equal(DEFAULT_THEME_SPEC.cardOpacity, 92);
assert.ok(BACKGROUND_PRESETS.length >= 3, 'ships a few pure-CSS presets');

const legacy = { schema: 'xuntu-theme@1', accentPreset: 'indigo', customAccentHex: '#2b4f81' };
assert.deepEqual(normalizeThemeSpec(legacy), {
  ...DEFAULT_THEME_SPEC,
  accentPreset: 'indigo',
  customAccentHex: '#2b4f81',
});

assert.deepEqual(
  normalizeThemeSpec({
    ...DEFAULT_THEME_SPEC,
    backgroundMode: 'video',
    backgroundPreset: 'url(evil)',
    backgroundColor: '#fff; color: red',
    backgroundImageId: '../../xuntu.sqlite3',
    backgroundScope: 'everywhere',
    backgroundOverlay: 3,
    backgroundBlur: 99,
    cardOpacity: 10,
  }),
  {
    ...DEFAULT_THEME_SPEC,
    backgroundOverlay: 20,
    backgroundBlur: 20,
    cardOpacity: 76,
  },
  'unknown values fall back, numbers clamp to their ranges',
);
const clamped = normalizeThemeSpec({
  backgroundOverlay: 140,
  backgroundBlur: -4,
  cardOpacity: 300,
});
assert.equal(clamped.backgroundOverlay, 95);
assert.equal(clamped.backgroundBlur, 0);
assert.equal(clamped.cardOpacity, 100);
assert.equal(normalizeThemeSpec({ backgroundColor: '#ABCDEF' }).backgroundColor, '#abcdef');
assert.equal(normalizeThemeSpec({ backgroundImageId: IMAGE_ID }).backgroundImageId, IMAGE_ID);

// 2. resolveBackground: only a usable choice counts as a background
const spec = (patch) => normalizeThemeSpec({ ...DEFAULT_THEME_SPEC, ...patch });
assert.equal(resolveBackground(DEFAULT_THEME_SPEC), null);
assert.equal(resolveBackground(spec({ backgroundMode: 'preset', backgroundPreset: 'none' })), null);
assert.equal(resolveBackground(spec({ backgroundMode: 'color', backgroundColor: '' })), null);
assert.equal(resolveBackground(spec({ backgroundMode: 'image', backgroundImageId: null })), null);

const preset = resolveBackground(
  spec({ backgroundMode: 'preset', backgroundPreset: BACKGROUND_PRESETS[0].id }),
);
assert.equal(preset.mode, 'preset');
assert.equal(preset.preset, BACKGROUND_PRESETS[0].id);
assert.equal(preset.scope, 'workbench');

const color = resolveBackground(
  spec({ backgroundMode: 'color', backgroundColor: '#335577', backgroundScope: 'global' }),
);
assert.equal(color.vars['--app-bg-color'], '#335577');
assert.equal(color.scope, 'global');

const image = resolveBackground(
  spec({
    backgroundMode: 'image',
    backgroundImageId: IMAGE_ID,
    backgroundOverlay: 60,
    backgroundBlur: 8,
  }),
);
assert.equal(image.imageId, IMAGE_ID);
assert.equal(image.vars['--app-bg-image'], `url("/api/appearance/backgrounds/${IMAGE_ID}")`);
assert.equal(image.vars['--app-bg-overlay'], '0.6');
assert.equal(image.vars['--app-bg-blur'], '8px');

// 3. resolveSurfaceTokens: solid / tinted / frosted x background x base x readability clamp
const inkSecondary = {};
const tokensCss = read('../src/tokens.css');
for (const base of BASES) {
  const block = tokensCss.split(`:root[data-theme='${base}']`)[1].split('\n}')[0];
  inkSecondary[base] = block.match(/--ink-secondary:\s*(#[0-9a-f]{6})/i)[1];
  for (const name of ['--surface-solid', '--surface-subtle-solid', '--surface-elevated-solid']) {
    assert.match(block, new RegExp(`${name}:\\s*#[0-9a-f]{6};`), `${base} declares ${name}`);
  }
}

const mix = (a, x, y) => ({
  r: a * x.r + (1 - a) * y.r,
  g: a * x.g + (1 - a) * y.g,
  b: a * x.b + (1 - a) * y.b,
});
const parseRgba = (value) => {
  const [r, g, b, a] = value.match(/[\d.]+/g).map(Number);
  return { rgb: { r, g, b }, a };
};
const BG_APP = { light: '#f4f6f3', parchment: '#f2ece1', dark: '#111715' };

for (const base of BASES) {
  for (const effect of ['solid', 'tinted', 'frosted']) {
    const noBackground = resolveSurfaceTokens(base, { effect, opacity: 80 }, false);
    assert.equal(noBackground['--card-backdrop-filter'], 'none');
    assert.match(noBackground['--surface'], /^#[0-9a-f]{6}$/, 'no background means solid paper');
  }
  const solid = resolveSurfaceTokens(base, { effect: 'solid', opacity: 80 }, true);
  assert.match(solid['--surface'], /^#[0-9a-f]{6}$/);

  for (let overlay = 20; overlay <= 95; overlay += 5) {
    for (const opacity of [0, 50, 76, 84, 92, 100]) {
      for (const effect of ['tinted', 'frosted']) {
        const tokens = resolveSurfaceTokens(base, { effect, opacity, overlay }, true);
        assert.equal(
          tokens['--card-backdrop-filter'],
          effect === 'frosted' ? 'blur(10px)' : 'none',
          'tinted is pure alpha; only frosted blurs',
        );
        assert.ok(parseRgba(tokens['--surface']).a >= 0.76, 'opacity floor stays at 76%');
        for (const name of ['--surface', '--surface-subtle', '--surface-elevated']) {
          const { rgb, a } = parseRgba(tokens[name]);
          assert.ok(a > 0 && a <= 1, `${name} alpha in range (${a})`);
          // Worst case behind the card: a pure black or white picture under the overlay.
          for (const extreme of [
            { r: 0, g: 0, b: 0 },
            { r: 255, g: 255, b: 255 },
          ]) {
            const behind = mix(overlay / 100, hexToRgb(BG_APP[base]), extreme);
            const card = mix(a, rgb, behind);
            const ratio = contrastRatio(hexToRgb(inkSecondary[base]), card);
            assert.ok(
              ratio >= 4.5,
              `${base} ${name} overlay ${overlay}% opacity ${opacity}%: ${ratio.toFixed(2)}:1`,
            );
          }
        }
      }
    }
  }
}

// 4. applyThemeToDocument drives the backdrop through data attributes and custom properties
function mockDocument() {
  const vars = new Map();
  return {
    vars,
    documentElement: {
      dataset: {},
      style: {
        colorScheme: '',
        setProperty: (k, v) => vars.set(k, v),
        removeProperty: (k) => vars.delete(k),
      },
    },
    getElementById: () => null,
  };
}
const doc = mockDocument();
const root = doc.documentElement;
const prefs = (theme) => ({ themeMode: 'light', pdfPageTone: 'original', theme });

applyThemeToDocument(
  prefs(
    spec({
      backgroundMode: 'preset',
      backgroundPreset: BACKGROUND_PRESETS[1].id,
      cardEffect: 'frosted',
      cardOpacity: 88,
    }),
  ),
  doc,
  false,
);
assert.equal(root.dataset.appBackground, 'preset');
assert.equal(root.dataset.backgroundPreset, BACKGROUND_PRESETS[1].id);
assert.equal(root.dataset.backgroundScope, 'workbench');
assert.equal(doc.vars.get('--app-bg-overlay'), '0.78');
assert.match(doc.vars.get('--surface'), /^rgba\(/, 'translucent cards over a background');
assert.equal(doc.vars.get('--card-backdrop-filter'), 'blur(10px)');

applyThemeToDocument(prefs(spec({ cardEffect: 'tinted' })), doc, false);
assert.equal(root.dataset.appBackground, undefined, 'default mode removes the backdrop');
assert.equal(root.dataset.backgroundScope, undefined);
assert.equal(doc.vars.size, 0, 'and every inline background or surface override');

// 5. A wallpaper deleted elsewhere (404) degrades to the plain theme background. The probe
// revalidates past the immutable HTTP cache, once per wallpaper; network errors change nothing.
const probes = [];
const answers = { [IMAGE_ID]: 404, ['f'.repeat(32)]: 'offline', ['e'.repeat(32)]: 200 };
globalThis.fetch = async (url, init) => {
  probes.push([url, init?.cache]);
  const answer = answers[url.split('/').pop()];
  if (answer === 'offline') throw new TypeError('Failed to fetch');
  return { status: answer };
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const imageTheme = (id) =>
  prefs(spec({ backgroundMode: 'image', backgroundImageId: id, cardEffect: 'tinted' }));

applyThemeToDocument(imageTheme(IMAGE_ID), doc, false);
assert.equal(root.dataset.appBackground, 'image');
await settle();
assert.deepEqual(probes, [[`/api/appearance/backgrounds/${IMAGE_ID}`, 'no-cache']]);
assert.equal(root.dataset.appBackground, undefined, 'missing wallpaper falls back');
assert.equal(doc.vars.has('--app-bg-image'), false);
assert.equal(doc.vars.has('--surface'), false, 'cards turn solid again');

applyThemeToDocument(imageTheme(IMAGE_ID), doc, false);
assert.equal(root.dataset.appBackground, undefined, 'a known-missing wallpaper is not shown again');
await settle();
assert.equal(probes.length, 1, 'and not probed again');

for (const id of ['f'.repeat(32), 'e'.repeat(32)]) {
  applyThemeToDocument(imageTheme(id), doc, false);
  applyThemeToDocument(imageTheme(id), doc, false); // e.g. dragging the overlay slider
  await settle();
  assert.equal(root.dataset.appBackground, 'image', 'offline or present: keep the wallpaper');
}
assert.equal(probes.length, 3, 'one probe per wallpaper, not per re-apply');

// 5b. Settings: delete the saved wallpaper, then close without saving. The rollback re-applies
// the saved spec, whose wallpaper was already probed (200) and is now gone.
const SAVED_ID = 'd'.repeat(32);
answers[SAVED_ID] = 200;
const requests = [];
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  if (init?.method) {
    requests.push([init.method, url]);
    return new Response(null, { status: 204 });
  }
  return realFetch(url, init);
};
applyThemeToDocument(imageTheme(SAVED_ID), doc, false);
await settle();
assert.equal(root.dataset.appBackground, 'image');
await removeWallpaper(SAVED_ID, () => null);
assert.deepEqual(requests, [['DELETE', `/api/appearance/backgrounds/${SAVED_ID}`]]);
const probesBefore = probes.length;
applyThemeToDocument(imageTheme(SAVED_ID), doc, false); // the close-without-save rollback
assert.equal(root.dataset.appBackground, undefined, 'a wallpaper deleted here is not shown again');
assert.equal(doc.vars.has('--surface'), false);
assert.equal(probes.length, probesBefore, 'known without asking the server');
assert.equal(shownBackground(imageTheme(SAVED_ID).theme), null, 'the settings see it as gone too');
assert.equal(shownBackground(imageTheme('e'.repeat(32)).theme)?.mode, 'image');

// 5c. Async results use the settings as they are when the request ends, and nothing at all
// once the dialog is gone.
const NEW_ID = 'c'.repeat(32);
globalThis.createImageBitmap = async () => ({ width: 800, height: 600, close() {} });
let release;
globalThis.fetch = (url, init) => {
  if (init?.method === 'POST') {
    return new Promise((resolve) => {
      release = () => resolve(new Response(JSON.stringify({ id: NEW_ID }), { status: 201 }));
    });
  }
  if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
  return Promise.resolve({ status: 200 });
};
const file = new File([new Uint8Array(16)], 'a.webp', { type: 'image/webp' });
const stale = [];
const latest = [];
let live = { theme: spec({ accentPreset: 'indigo' }), onChange: (next) => stale.push(next) };
let pending = addWallpaper(file, () => live);
await settle();
live = {
  theme: spec({ accentPreset: 'plum', backgroundOverlay: 40 }),
  onChange: (next) => latest.push(next),
};
release();
await pending;
assert.deepEqual(stale, [], 'the handler from when the upload began is not called');
assert.deepEqual(latest, [
  spec({
    accentPreset: 'plum',
    backgroundOverlay: 40,
    backgroundMode: 'image',
    backgroundImageId: NEW_ID,
  }),
]);

pending = addWallpaper(file, () => live);
await settle();
live = null; // settings closed while uploading
release();
assert.equal((await pending).id, NEW_ID, 'the upload itself still lands in the library');
assert.equal(latest.length, 1, 'but a closed dialog changes nothing');

// Re-uploading the same bytes restores a wallpaper whose file had gone (same id): show it again.
const RESTORED_ID = 'b'.repeat(32);
globalThis.fetch = async (url, init) => {
  if (init?.method === 'POST') {
    return new Response(JSON.stringify({ id: RESTORED_ID }), { status: 200 });
  }
  if (init?.method === 'DELETE') return new Response(null, { status: 204 });
  return { status: 404 };
};
applyThemeToDocument(imageTheme(RESTORED_ID), doc, false);
await settle();
assert.equal(root.dataset.appBackground, undefined, 'its file is gone');
await addWallpaper(file, () => null);
applyThemeToDocument(imageTheme(RESTORED_ID), doc, false);
await settle();
assert.equal(root.dataset.appBackground, 'image', 'restored by the upload');

// Another tab deleted the selected wallpaper (already probed 200 here): when the settings list
// comes back without it, the page and both settings sections drop it.
const ELSEWHERE_ID = 'a'.repeat(32);
globalThis.fetch = async () => ({ status: 200 });
let notified = 0;
const unsubscribe = subscribeMissingImages(() => notified++);
applyThemeToDocument(imageTheme(ELSEWHERE_ID), doc, false);
await settle();
assert.equal(root.dataset.appBackground, 'image');
const reapplied = [];
const elsewhereTheme = imageTheme(ELSEWHERE_ID).theme;
reconcileWallpapers({ items: [{ id: NEW_ID }] }, () => ({
  theme: elsewhereTheme,
  onChange: (next) => reapplied.push(next),
}));
assert.equal(notified, 1, 'open settings are told to re-render');
assert.deepEqual(reapplied, [elsewhereTheme], 'the draft is re-applied as it is');
assert.notEqual(reapplied[0], elsewhereTheme, 'as a new object, so the dialog re-applies it');
applyThemeToDocument({ ...imageTheme(ELSEWHERE_ID), theme: reapplied[0] }, doc, false);
assert.equal(root.dataset.appBackground, undefined);
assert.equal(shownBackground(elsewhereTheme), null);
reconcileWallpapers({ items: [] }, () => null);
reconcileWallpapers({ items: [{ id: ELSEWHERE_ID }] }, () => ({
  theme: elsewhereTheme,
  onChange: () => assert.fail('a listed wallpaper is left alone'),
}));

// A 404 probe that lands while the settings are open re-renders them too.
const LATE_ID = '9'.repeat(32);
globalThis.fetch = async () => ({ status: 404 });
applyThemeToDocument(imageTheme(LATE_ID), doc, false);
await settle();
assert.equal(notified, 2, 'the probe result is announced');
unsubscribe();
globalThis.fetch = async (url, init) =>
  init?.method === 'DELETE' ? new Response(null, { status: 204 }) : { status: 200 };

const removed = [];
await removeWallpaper(NEW_ID, () => ({
  theme: spec({ backgroundMode: 'image', backgroundImageId: NEW_ID, backgroundBlur: 4 }),
  onChange: (next) => removed.push(next),
}));
assert.deepEqual(removed, [
  spec({ backgroundMode: 'image', backgroundImageId: null, backgroundBlur: 4 }),
]);
delete globalThis.createImageBitmap;
delete globalThis.fetch;

// 6. Upload planning: browser-side re-encode keeps the longest side <= 2560 px and <= 5 MB
assert.deepEqual(
  planBackgroundUpload({ type: 'image/png', size: 6_000_000, width: 4000, height: 3000 }),
  { reencode: true, width: 2560, height: 1920 },
);
assert.deepEqual(
  planBackgroundUpload({ type: 'image/webp', size: 400_000, width: 1920, height: 1080 }),
  { reencode: false, width: 1920, height: 1080 },
);
assert.deepEqual(
  planBackgroundUpload({ type: 'image/jpeg', size: 6_000_000, width: 1600, height: 900 }),
  { reencode: true, width: 1600, height: 900 },
  'oversized files are re-encoded even when small enough in pixels',
);
assert.equal(
  planBackgroundUpload({ type: 'image/svg+xml', size: 100, width: 10, height: 10 }),
  null,
);
assert.equal(planBackgroundUpload({ type: 'image/gif', size: 100, width: 10, height: 10 }), null);
assert.deepEqual(
  planBackgroundUpload({ type: 'image/png', size: 100, width: 25600, height: 1 }),
  { reencode: true, width: 2560, height: 1 },
  'a very thin strip keeps at least one pixel',
);
for (const bad of [NaN, Infinity, 0, -5]) {
  assert.equal(
    planBackgroundUpload({ type: 'image/png', size: 100, width: bad, height: 10 }),
    null,
    `width ${bad}`,
  );
}

// 7. Layout contracts: one fixed backdrop, readable reading/canvas, list never blurs, CSP intact
const mainTsx = read('../src/main.tsx');
assert.match(mainTsx, /className="app-backdrop"/, 'the app shell renders the backdrop layer');
const backdropCss = read('../src/app/app-backdrop.css');
for (const rule of ['position: fixed', 'inset: 0', 'pointer-events: none']) {
  assert.ok(backdropCss.includes(rule), `.app-backdrop declares ${rule}`);
}
assert.match(backdropCss, /\[data-view-surface='reading'\]/);
assert.match(backdropCss, /\[data-view-surface='canvas'\]/);
assert.match(backdropCss, /--surface: var\(--surface-solid\)/, 'reading and canvas stay solid');
assert.match(tokensCss, /\[data-card-surface='list'\]\s*\{\s*--card-backdrop-filter: none;/);
assert.ok(
  read('../../desktop/electron/paths.cjs').includes(`"img-src 'self' data: blob:; "`),
  'SIDECAR_CSP keeps img-src to self, data and blob',
);

console.log('Appearance background contract passed');
