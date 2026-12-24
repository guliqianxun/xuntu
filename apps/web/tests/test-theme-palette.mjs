import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { PREFERENCES_KEY, THEME_SNAPSHOT_KEY } from '../src/app/app-preferences.ts';
import {
  ACCENT_PRESETS,
  ALLOWED_ACCENT_TOKENS,
  ALLOWED_SURFACE_TOKENS,
  ALLOWED_THEME_TOKENS,
  DEFAULT_ACCENT_HEX,
  DEFAULT_BRAND_SEAL_NODE,
  DEFAULT_THEME_SPEC,
  THEME_SPEC_SCHEMA,
  applyThemeTokens,
  buildThemeSnapshot,
  clearThemeTokens,
  contrastRatio,
  hexToRgb,
  isValidHexColor,
  normalizeHexColor,
  normalizeThemeSpec,
  oklchToRgb,
  resolveAccentTokens,
  resolveSurfaceTokens,
  rgbToHex,
  rgbToOklch,
} from '../src/app/theme-palette.ts';

const BASES = ['light', 'parchment', 'dark'];
const BASE_CHECK_SURFACES = {
  light: ['#ffffff', '#f4f6f3'],
  parchment: ['#fbf7ef', '#f2ece1'],
  dark: ['#18211e', '#111715', '#202c28'],
};

// 1. Contract metadata & preset bounds
assert.equal(THEME_SPEC_SCHEMA, 'xuntu-theme@1');
assert.equal(DEFAULT_THEME_SPEC.schema, 'xuntu-theme@1');
assert.equal(DEFAULT_THEME_SPEC.accentPreset, 'default');
assert.equal(DEFAULT_THEME_SPEC.customAccentHex, '#176d59');
assert.equal(DEFAULT_THEME_SPEC.cardEffect, 'solid');
assert.ok(
  ACCENT_PRESETS.length >= 6 && ACCENT_PRESETS.length <= 8,
  `Expected 6-8 presets, got ${ACCENT_PRESETS.length}`,
);
assert.equal(ACCENT_PRESETS[0].id, 'default');

// 2. Strict hex & ThemeSpec normalization (security & fallback)
assert.equal(isValidHexColor('#176d59'), true);
assert.equal(isValidHexColor('#ABCDEF'), true);
for (const bad of [
  '',
  '#fff',
  '#1234567',
  '176d59',
  'red',
  '#176d59; color: red',
  'rgb(0,0,0)',
  null,
  42,
]) {
  assert.equal(isValidHexColor(bad), false, `must reject invalid hex: ${String(bad)}`);
  assert.equal(normalizeHexColor(bad), DEFAULT_ACCENT_HEX);
}
assert.equal(normalizeHexColor('  #2B4F81  '), '#2b4f81');
assert.deepEqual(normalizeThemeSpec(null), DEFAULT_THEME_SPEC);
assert.deepEqual(normalizeThemeSpec([]), DEFAULT_THEME_SPEC);
assert.deepEqual(
  normalizeThemeSpec({ schema: 'xuntu-theme@999', accentPreset: 'indigo' }),
  DEFAULT_THEME_SPEC,
);
assert.deepEqual(
  normalizeThemeSpec({
    schema: 'xuntu-theme@1',
    accentPreset: 'unknown-preset',
    customAccentHex: '#123456; background: url(evil)',
    cardEffect: 'glass-magic',
  }),
  DEFAULT_THEME_SPEC,
);
assert.deepEqual(
  normalizeThemeSpec({
    schema: 'xuntu-theme@1',
    accentPreset: 'custom',
    customAccentHex: '#FFFF88',
    cardEffect: 'tinted',
  }),
  {
    ...DEFAULT_THEME_SPEC,
    accentPreset: 'custom',
    customAccentHex: '#ffff88',
    cardEffect: 'tinted',
  },
);

// 3. OKLCH round-trip fidelity on representative sRGB colors
for (const sample of ['#176d59', '#2b4f81', '#8a5230', '#ffff88', '#111111', '#ffffff']) {
  const rgb = hexToRgb(sample);
  const roundTripped = oklchToRgb(rgbToOklch(rgb));
  assert.ok(
    Math.abs(roundTripped.r - rgb.r) <= 1 &&
      Math.abs(roundTripped.g - rgb.g) <= 1 &&
      Math.abs(roundTripped.b - rgb.b) <= 1,
    `OKLCH round-trip drifted for ${sample}: ${rgbToHex(roundTripped)}`,
  );
}

// 4. S1: WCAG AA contrast guardrails across all presets + extreme custom colors x 3 base themes
const extremeHexes = [
  '#ffff88',
  '#ffffff',
  '#111111',
  '#000000',
  '#ff0000',
  '#00ff00',
  '#0000ff',
  '#00ffff',
  '#ff00ff',
  '#808080',
  '#f59e0b',
  '#eab308',
  '#22c55e',
  '#e11d48',
  '#7c3aed',
];

const specsToCheck = [
  ...ACCENT_PRESETS.map((preset) => ({
    label: `preset:${preset.id}`,
    spec: {
      schema: THEME_SPEC_SCHEMA,
      accentPreset: preset.id,
      customAccentHex: preset.hex,
      cardEffect: 'solid',
    },
  })),
  ...extremeHexes.map((hex) => ({
    label: `custom:${hex}`,
    spec: {
      schema: THEME_SPEC_SCHEMA,
      accentPreset: 'custom',
      customAccentHex: hex,
      cardEffect: 'solid',
    },
  })),
];

for (const { label, spec } of specsToCheck) {
  for (const base of BASES) {
    const tokens = resolveAccentTokens(spec, base);
    assert.deepEqual(
      Object.keys(tokens).sort(),
      [...ALLOWED_ACCENT_TOKENS].sort(),
      `${label}/${base} must emit exact whitelisted accent tokens`,
    );

    const solidContrast = contrastRatio(tokens['--ink-on-accent'], tokens['--accent-solid']);
    assert.ok(
      solidContrast >= 4.5,
      `${label}/${base}: --ink-on-accent (${tokens['--ink-on-accent']}) on --accent-solid (${tokens['--accent-solid']}) contrast ${solidContrast.toFixed(2)} < 4.5`,
    );

    const sealInkContrast = contrastRatio(tokens['--brand-seal-ink'], tokens['--brand-seal-bg']);
    assert.ok(
      sealInkContrast >= 4.5,
      `${label}/${base}: --brand-seal-ink (${tokens['--brand-seal-ink']}) on --brand-seal-bg (${tokens['--brand-seal-bg']}) contrast ${sealInkContrast.toFixed(2)} < 4.5`,
    );

    const sealNodeContrast = contrastRatio(tokens['--brand-seal-node'], tokens['--brand-seal-bg']);
    assert.ok(
      sealNodeContrast >= 3.0,
      `${label}/${base}: --brand-seal-node (${tokens['--brand-seal-node']}) on --brand-seal-bg (${tokens['--brand-seal-bg']}) contrast ${sealNodeContrast.toFixed(2)} < 3.0`,
    );

    if (spec.accentPreset === 'default') {
      assert.equal(
        tokens['--brand-seal-node'],
        DEFAULT_BRAND_SEAL_NODE,
        `default/${base} must preserve warm gold Polaris node #ffd97d`,
      );
    } else {
      const solidHoverContrast = contrastRatio(
        tokens['--ink-on-accent'],
        tokens['--accent-solid-hover'],
      );
      assert.ok(
        solidHoverContrast >= 4.5,
        `${label}/${base}: hover contrast ${solidHoverContrast.toFixed(2)} < 4.5`,
      );
      for (const surfaceHex of BASE_CHECK_SURFACES[base]) {
        const accentContrast = contrastRatio(tokens['--accent'], surfaceHex);
        const accentInkContrast = contrastRatio(tokens['--accent-ink'], surfaceHex);
        assert.ok(
          accentContrast >= 4.5,
          `${label}/${base}: --accent (${tokens['--accent']}) on ${surfaceHex} contrast ${accentContrast.toFixed(2)} < 4.5`,
        );
        assert.ok(
          accentInkContrast >= 4.5,
          `${label}/${base}: --accent-ink (${tokens['--accent-ink']}) on ${surfaceHex} contrast ${accentInkContrast.toFixed(2)} < 4.5`,
        );
      }
      if (base === 'dark') {
        const focusContrast = contrastRatio(tokens['--focus-ring'], '#18211e');
        assert.ok(
          focusContrast >= 3.0,
          `${label}/dark: --focus-ring (${tokens['--focus-ring']}) contrast ${focusContrast.toFixed(2)} < 3.0`,
        );
      }
    }
  }
}

// Verify bright yellow picks dark ink and near-black picks white ink on brand seal
const yellowTokens = resolveAccentTokens(
  { ...DEFAULT_THEME_SPEC, accentPreset: 'custom', customAccentHex: '#ffff88' },
  'light',
);
assert.equal(yellowTokens['--ink-on-accent'], '#111614');
assert.equal(yellowTokens['--brand-seal-ink'], '#111614');

const blackTokens = resolveAccentTokens(
  { ...DEFAULT_THEME_SPEC, accentPreset: 'custom', customAccentHex: '#111111' },
  'dark',
);
assert.equal(blackTokens['--ink-on-accent'], '#ffffff');
assert.equal(blackTokens['--brand-seal-ink'], '#ffffff');

// 5. S2: Data semantic color isolation & container-agnostic applyThemeTokens whitelist
for (const token of ALLOWED_THEME_TOKENS) {
  assert.equal(token.startsWith('--status-'), false, `must never allow ${token}`);
  assert.equal(token.startsWith('--zhu'), false, `must never allow ${token}`);
}

const containerProps = new Map();
const mockElement = {
  style: {
    setProperty: (k, v) => containerProps.set(k, v),
    removeProperty: (k) => containerProps.delete(k),
  },
};
applyThemeTokens(mockElement, {
  '--accent': '#2b4f81',
  '--brand-seal-bg': '#2b4f81',
  '--status-danger-ink': '#00ff00',
  '--status-ok-bg': '#000000',
  '--zhu': '#0000ff',
  background: 'red',
  '--accent-hover': '#2b4f81; background: url(evil)',
  '--focus-ring': 'url(javascript:alert(1))',
});
assert.equal(containerProps.get('--accent'), '#2b4f81');
assert.equal(containerProps.get('--brand-seal-bg'), '#2b4f81');
assert.equal(containerProps.has('--status-danger-ink'), false);
assert.equal(containerProps.has('--status-ok-bg'), false);
assert.equal(containerProps.has('--zhu'), false);
assert.equal(containerProps.has('background'), false);
assert.equal(containerProps.has('--accent-hover'), false);
assert.equal(containerProps.has('--focus-ring'), false);

clearThemeTokens(mockElement, ALLOWED_ACCENT_TOKENS);
assert.equal(containerProps.size, 0, 'clearThemeTokens must remove all inline accent overrides');

// 6. S3: Functional surface token mapping (resolveSurfaceTokens)
for (const base of BASES) {
  const solidNoBg = resolveSurfaceTokens(base, 'solid', false);
  const tintedNoBg = resolveSurfaceTokens(base, 'tinted', false);
  const frostedNoBg = resolveSurfaceTokens(base, 'frosted', false);
  assert.deepEqual(
    Object.keys(solidNoBg).sort(),
    [...ALLOWED_SURFACE_TOKENS].sort(),
    'resolveSurfaceTokens must emit exact surface tokens',
  );
  assert.deepEqual(
    tintedNoBg,
    solidNoBg,
    `without background, tinted/${base} must degrade to solid`,
  );
  assert.deepEqual(
    frostedNoBg,
    solidNoBg,
    `without background, frosted/${base} must degrade to solid`,
  );
  assert.equal(solidNoBg['--card-backdrop-filter'], 'none');

  const tintedWithBg = resolveSurfaceTokens(base, { effect: 'tinted', opacity: 20 }, true);
  assert.equal(tintedWithBg['--card-backdrop-filter'], 'none');
  assert.match(tintedWithBg['--surface'], /^rgba\(.+, 0\.76\)$/, 'opacity must clamp floor at 76%');

  const frostedWithBg = resolveSurfaceTokens(base, { effect: 'frosted', opacity: 150 }, true);
  assert.equal(frostedWithBg['--card-backdrop-filter'], 'blur(10px)');
  assert.match(frostedWithBg['--surface'], /^rgba\(.+, 1\)$/, 'opacity must clamp ceiling at 100%');
}

// 7. Zero-FOUC snapshot builder
assert.equal(buildThemeSnapshot(DEFAULT_THEME_SPEC), null);
const indigoSnapshot = buildThemeSnapshot({
  ...DEFAULT_THEME_SPEC,
  accentPreset: 'indigo',
});
assert.ok(indigoSnapshot !== null);
assert.equal(indigoSnapshot.schema, THEME_SPEC_SCHEMA);
assert.deepEqual(Object.keys(indigoSnapshot.tokens).sort(), ['dark', 'light', 'parchment']);

// 8. S3 & BrandMarks & index.html static contract checks
const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

const brandMarksSrc = read('../src/app/BrandMarks.tsx');
assert.ok(
  brandMarksSrc.includes('var(--brand-seal-ink, var(--ink-on-accent, #ffffff))'),
  'BrandMarks must consume --brand-seal-ink for road path and start dot',
);
assert.equal(
  /stroke="#ffffff"|fill="#ffffff"/.test(brandMarksSrc),
  false,
  'BrandMarks must not hardcode #ffffff on seal paths',
);

assert.match(read('../src/library/PaperLibrary.tsx'), /data-view-surface="workbench"/);
assert.match(read('../src/library/PaperList.tsx'), /data-card-surface="list"/);
assert.match(read('../src/library/LibrarySidebar.tsx'), /data-card-surface="panel"/);
assert.match(read('../src/library/RssFeedView.tsx'), /data-view-surface="workbench"/);
assert.match(read('../src/library/RssFeedView.tsx'), /data-card-surface="list"/);
assert.match(read('../src/library/AnalyticsCenterDialog.tsx'), /viewSurface="workbench"/);
assert.match(read('../src/reader/ReaderShell.tsx'), /data-view-surface="reading"/);
assert.match(read('../src/reader/PaperReader.tsx'), /<ReaderShell\b/);
assert.match(read('../src/reader/WebArticleReader.tsx'), /<ReaderShell\b/);
assert.match(read('../src/guide/InfiniteObjectCanvas.tsx'), /data-view-surface="canvas"/);
assert.match(read('../src/library/RecommendMap.tsx'), /data-view-surface="canvas"/);
assert.match(read('../src/ui/ModalDialog.tsx'), /data-card-surface="panel"/);
assert.match(read('../src/app/AppToolbar.tsx'), /data-card-surface="panel"/);

// #32: the desktop shell sends `script-src 'self'`, which blocks inline scripts.
// The boot script must be a same-origin file, loaded synchronously before the app module.
const indexHtml = read('../index.html');
const scriptTags = [...indexHtml.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)];
for (const [tag, body] of scriptTags) {
  assert.match(tag, /\ssrc="\//, `index.html must not carry inline scripts: ${tag.slice(0, 60)}`);
  assert.equal(body.trim(), '', 'a <script src> must have an empty body');
}
const bootTag = scriptTags.find(([tag]) => tag.includes('src="/theme-boot.js"'));
assert.ok(bootTag, 'index.html must load /theme-boot.js');
assert.doesNotMatch(bootTag[0], /\b(type="module"|defer|async)\b/, 'theme-boot.js must block');
assert.ok(
  indexHtml.indexOf('/theme-boot.js') < indexHtml.indexOf('</head>') &&
    indexHtml.indexOf('/theme-boot.js') < indexHtml.indexOf('/src/boot.ts'),
  'theme-boot.js must run in <head>, before the app module',
);

// Run the boot script the way the browser would, before React exists.
const bootSource = read('../public/theme-boot.js');
function runThemeBoot(storage, prefersDark = false) {
  const style = new Map();
  const metaAttrs = new Map();
  const root = { dataset: {}, style: { setProperty: (k, v) => style.set(k, v) } };
  const sandbox = {
    localStorage: { getItem: (key) => (key in storage ? storage[key] : null) },
    document: {
      documentElement: root,
      getElementById: (id) =>
        id === 'xuntu-theme-color' ? { setAttribute: (k, v) => metaAttrs.set(k, v) } : null,
    },
  };
  sandbox.window = { matchMedia: () => ({ matches: prefersDark }) };
  runInNewContext(bootSource, sandbox);
  return { root, style, metaAttrs };
}

const darkIndigo = runThemeBoot({
  [PREFERENCES_KEY]: JSON.stringify({
    version: 1,
    themeMode: 'dark',
    pdfPageTone: 'warm',
    theme: { ...DEFAULT_THEME_SPEC, accentPreset: 'indigo' },
  }),
  [THEME_SNAPSHOT_KEY]: JSON.stringify(indigoSnapshot),
});
assert.equal(darkIndigo.root.dataset.theme, 'dark', 'boot script applies the saved theme');
assert.equal(darkIndigo.root.dataset.pdfTone, 'warm');
assert.equal(darkIndigo.root.style.colorScheme, 'dark');
assert.equal(darkIndigo.metaAttrs.get('content'), '#111715');
assert.equal(darkIndigo.style.get('--accent'), indigoSnapshot.tokens.dark['--accent']);

const systemDark = runThemeBoot({}, true);
assert.equal(systemDark.root.dataset.theme, 'dark', 'no saved preference follows the system');
assert.equal(systemDark.style.size, 0, 'default accent leaves tokens to the stylesheet');

const corrupt = runThemeBoot({ [PREFERENCES_KEY]: '{not json' });
assert.equal(corrupt.root.dataset.theme, undefined, 'corrupt storage must not throw');

console.log(
  `Theme palette contract passed: ${specsToCheck.length} accents x ${BASES.length} bases, WCAG AA contrast, semantic isolation, surface mapping & DOM contracts`,
);
