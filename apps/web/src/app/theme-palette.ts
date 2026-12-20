export const THEME_SPEC_SCHEMA = 'xuntu-theme@1' as const;
export type ThemeSpecSchema = typeof THEME_SPEC_SCHEMA;

export type ResolvedBaseTheme = 'light' | 'parchment' | 'dark';
export type CardEffect = 'solid' | 'tinted' | 'frosted';
export type BackgroundMode = 'default' | 'preset' | 'color' | 'image';
export type BackgroundScope = 'workbench' | 'global';
export type BackgroundPresetId = 'none' | 'dots' | 'grid' | 'glow' | 'mist';

export type AccentPresetId =
  | 'default'
  | 'indigo'
  | 'slate-blue'
  | 'ochre'
  | 'plum'
  | 'amber-bronze'
  | 'burgundy'
  | 'ink-gray'
  | 'custom';

export type ThemeSpec = {
  schema: ThemeSpecSchema;
  accentPreset: AccentPresetId;
  customAccentHex: string;
  backgroundMode: BackgroundMode;
  backgroundPreset: BackgroundPresetId;
  /** `#rrggbb`, or '' before one is chosen. */
  backgroundColor: string;
  /** An `asset_id` from the installation's wallpaper table. */
  backgroundImageId: string | null;
  backgroundScope: BackgroundScope;
  /** How much of the theme's `--bg-app` covers the background, 20–95 (%). */
  backgroundOverlay: number;
  /** Background blur radius, 0–20 (px). */
  backgroundBlur: number;
  cardEffect: CardEffect;
  /** Card opacity for `tinted` / `frosted`, 76–100 (%). */
  cardOpacity: number;
};

export type CardSurfacePolicy = {
  effect: CardEffect;
  opacity?: number;
  /** The background overlay (%), so cards over a weak overlay stay readable. */
  overlay?: number;
};

export type AccentPresetOption = {
  id: Exclude<AccentPresetId, 'custom'>;
  label: string;
  hex: string;
};

export const DEFAULT_ACCENT_HEX = '#176d59';
export const DEFAULT_BRAND_SEAL_NODE = '#ffd97d';
export const HEX_COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;

export const ACCENT_PRESETS: readonly AccentPresetOption[] = [
  { id: 'default', label: '寻途墨绿', hex: DEFAULT_ACCENT_HEX },
  { id: 'indigo', label: '青黛靛蓝', hex: '#2b4f81' },
  { id: 'slate-blue', label: '松烟石青', hex: '#2c6478' },
  { id: 'ochre', label: '赭石暖棕', hex: '#8a5230' },
  { id: 'plum', label: '绛梅紫', hex: '#6c3f6b' },
  { id: 'amber-bronze', label: '琥珀铜', hex: '#8c6223' },
  { id: 'burgundy', label: '海棠绛', hex: '#8b3a4f' },
  { id: 'ink-gray', label: '墨灰', hex: '#45514d' },
];

export const BACKGROUND_PRESETS: readonly {
  id: Exclude<BackgroundPresetId, 'none'>;
  label: string;
}[] = [
  { id: 'dots', label: '点阵稿纸' },
  { id: 'grid', label: '方格稿纸' },
  { id: 'glow', label: '晨光柔晕' },
  { id: 'mist', label: '远山薄雾' },
];

export const DEFAULT_THEME_SPEC: ThemeSpec = {
  schema: THEME_SPEC_SCHEMA,
  accentPreset: 'default',
  customAccentHex: DEFAULT_ACCENT_HEX,
  backgroundMode: 'default',
  backgroundPreset: 'none',
  backgroundColor: '',
  backgroundImageId: null,
  backgroundScope: 'workbench',
  backgroundOverlay: 78,
  backgroundBlur: 0,
  cardEffect: 'solid',
  cardOpacity: 92,
};

/** Custom properties the fixed `.app-backdrop` layer reads from the root element. */
export const BACKGROUND_VARS = [
  '--app-bg-color',
  '--app-bg-image',
  '--app-bg-overlay',
  '--app-bg-blur',
] as const;
export type BackgroundVar = (typeof BACKGROUND_VARS)[number];

export type ResolvedBackground = {
  mode: Exclude<BackgroundMode, 'default'>;
  scope: BackgroundScope;
  preset: BackgroundPresetId;
  imageId: string | null;
  vars: Partial<Record<BackgroundVar, string>>;
};

export const BACKGROUND_IMAGE_ID_PATTERN = /^[0-9a-f]{32}$/;

export const ALLOWED_ACCENT_TOKENS = [
  '--accent',
  '--accent-hover',
  '--accent-solid',
  '--accent-solid-hover',
  '--accent-soft',
  '--accent-soft-hover',
  '--accent-border',
  '--accent-ink',
  '--focus-ring',
  '--focus-glow',
  '--machine-selection-bg',
  '--ink-on-accent',
  '--brand-seal-bg',
  '--brand-seal-ink',
  '--brand-seal-node',
] as const;

export const ALLOWED_SURFACE_TOKENS = [
  '--surface',
  '--surface-subtle',
  '--surface-elevated',
  '--card-backdrop-filter',
] as const;

export const ALLOWED_THEME_TOKENS = [...ALLOWED_ACCENT_TOKENS, ...ALLOWED_SURFACE_TOKENS] as const;

export type AccentTokenName = (typeof ALLOWED_ACCENT_TOKENS)[number];
export type SurfaceTokenName = (typeof ALLOWED_SURFACE_TOKENS)[number];
export type ThemeTokenName = (typeof ALLOWED_THEME_TOKENS)[number];

export type AccentTokens = Record<AccentTokenName, string>;
export type SurfaceTokens = Record<SurfaceTokenName, string>;

export type ThemeTokenSnapshot = {
  schema: ThemeSpecSchema;
  accentPreset: AccentPresetId;
  tokens: Record<ResolvedBaseTheme, AccentTokens>;
};

export type ThemeStyleTarget = {
  style?: {
    setProperty?: (name: string, value: string) => void;
    removeProperty?: (name: string) => string | void;
  };
};

export type RgbColor = {
  r: number;
  g: number;
  b: number;
};

export type OklchColor = {
  L: number;
  C: number;
  h: number;
};

const VALID_PRESET_IDS = new Set<string>([...ACCENT_PRESETS.map((preset) => preset.id), 'custom']);
const VALID_CARD_EFFECTS = new Set<string>(['solid', 'tinted', 'frosted']);
const VALID_BACKGROUND_MODES = new Set<string>(['default', 'preset', 'color', 'image']);
const VALID_BACKGROUND_PRESETS = new Set<string>(BACKGROUND_PRESETS.map((preset) => preset.id));
const ALLOWED_THEME_TOKEN_SET = new Set<string>(ALLOWED_THEME_TOKENS);

// Reject any CSS injection characters (semicolons, braces, angle brackets, url/expression).
const SAFE_CSS_TOKEN_VALUE =
  /^(?:#[0-9a-fA-F]{6}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)|none|blur\(\d{1,2}(?:\.\d+)?px\))$/;

const LIGHT_ON_ACCENT_HEX = '#ffffff';
const DARK_ON_ACCENT_HEX = '#111614';
const LIGHT_ON_ACCENT_RGB: RgbColor = { r: 255, g: 255, b: 255 };
const DARK_ON_ACCENT_RGB: RgbColor = { r: 17, g: 22, b: 20 };

const BASE_SURFACES: Record<
  ResolvedBaseTheme,
  {
    bgApp: string;
    surface: string;
    surfaceSubtle: string;
    surfaceElevated: string;
  }
> = {
  light: {
    bgApp: '#f4f6f3',
    surface: '#ffffff',
    surfaceSubtle: '#f7faf8',
    surfaceElevated: '#ffffff',
  },
  parchment: {
    bgApp: '#f2ece1',
    surface: '#fbf7ef',
    surfaceSubtle: '#f5efe3',
    surfaceElevated: '#fdfaf3',
  },
  dark: {
    bgApp: '#111715',
    surface: '#18211e',
    surfaceSubtle: '#1d2824',
    surfaceElevated: '#202c28',
  },
};

const DEFAULT_ACCENT_TOKENS: Record<ResolvedBaseTheme, AccentTokens> = {
  light: {
    '--accent': '#176d59',
    '--accent-hover': '#125847',
    '--accent-solid': '#176d59',
    '--accent-solid-hover': '#125847',
    '--accent-soft': '#e6f3ec',
    '--accent-soft-hover': '#d7ebe0',
    '--accent-border': '#9ac2ae',
    '--accent-ink': '#135a48',
    '--focus-ring': '#6fb397',
    '--focus-glow': 'rgba(23, 109, 89, 0.14)',
    '--machine-selection-bg': 'rgba(23, 109, 89, 0.24)',
    '--ink-on-accent': '#ffffff',
    '--brand-seal-bg': '#176d59',
    '--brand-seal-ink': '#ffffff',
    '--brand-seal-node': DEFAULT_BRAND_SEAL_NODE,
  },
  parchment: {
    '--accent': '#1d6650',
    '--accent-hover': '#154f3d',
    '--accent-solid': '#1d6650',
    '--accent-solid-hover': '#154f3d',
    '--accent-soft': '#e3ede4',
    '--accent-soft-hover': '#d4e4d7',
    '--accent-border': '#9abca8',
    '--accent-ink': '#15523f',
    '--focus-ring': '#68a68b',
    '--focus-glow': 'rgba(29, 102, 80, 0.15)',
    '--machine-selection-bg': 'rgba(29, 102, 80, 0.24)',
    '--ink-on-accent': '#ffffff',
    '--brand-seal-bg': '#1b634e',
    '--brand-seal-ink': '#ffffff',
    '--brand-seal-node': DEFAULT_BRAND_SEAL_NODE,
  },
  dark: {
    '--accent': '#44bf9f',
    '--accent-hover': '#64d4b7',
    '--accent-solid': '#1b7b62',
    '--accent-solid-hover': '#229275',
    '--accent-soft': 'rgba(68, 191, 159, 0.15)',
    '--accent-soft-hover': 'rgba(68, 191, 159, 0.24)',
    '--accent-border': 'rgba(68, 191, 159, 0.38)',
    '--accent-ink': '#6ee0c0',
    '--focus-ring': '#44bf9f',
    '--focus-glow': 'rgba(68, 191, 159, 0.22)',
    '--machine-selection-bg': 'rgba(68, 191, 159, 0.32)',
    '--ink-on-accent': '#ffffff',
    '--brand-seal-bg': '#21856c',
    '--brand-seal-ink': '#ffffff',
    '--brand-seal-node': DEFAULT_BRAND_SEAL_NODE,
  },
};

export function isValidHexColor(value: unknown): boolean {
  return typeof value === 'string' && HEX_COLOR_PATTERN.test(value.trim());
}

export function normalizeHexColor(value: unknown, fallback = DEFAULT_ACCENT_HEX): string {
  if (typeof value !== 'string') return fallback;
  const trimmed = value.trim();
  return HEX_COLOR_PATTERN.test(trimmed) ? trimmed.toLowerCase() : fallback;
}

export function normalizeThemeSpec(input: unknown): ThemeSpec {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { ...DEFAULT_THEME_SPEC };
  }
  const raw = input as Record<string, unknown>;
  if ('schema' in raw && raw.schema !== undefined && raw.schema !== THEME_SPEC_SCHEMA) {
    return { ...DEFAULT_THEME_SPEC };
  }
  const accentPreset: AccentPresetId =
    typeof raw.accentPreset === 'string' && VALID_PRESET_IDS.has(raw.accentPreset)
      ? (raw.accentPreset as AccentPresetId)
      : 'default';
  const customAccentHex = normalizeHexColor(raw.customAccentHex, DEFAULT_ACCENT_HEX);
  const cardEffect: CardEffect =
    typeof raw.cardEffect === 'string' && VALID_CARD_EFFECTS.has(raw.cardEffect)
      ? (raw.cardEffect as CardEffect)
      : 'solid';
  const pick = <T extends string>(value: unknown, valid: Set<string>, fallback: T): T =>
    typeof value === 'string' && valid.has(value) ? (value as T) : fallback;
  const percent = (value: unknown, min: number, max: number, fallback: number) =>
    typeof value === 'number' && Number.isFinite(value)
      ? clamp(Math.round(value), min, max)
      : fallback;
  return {
    schema: THEME_SPEC_SCHEMA,
    accentPreset,
    customAccentHex,
    backgroundMode: pick(raw.backgroundMode, VALID_BACKGROUND_MODES, 'default'),
    backgroundPreset: pick(raw.backgroundPreset, VALID_BACKGROUND_PRESETS, 'none'),
    backgroundColor: normalizeHexColor(raw.backgroundColor, ''),
    backgroundImageId:
      typeof raw.backgroundImageId === 'string' &&
      BACKGROUND_IMAGE_ID_PATTERN.test(raw.backgroundImageId)
        ? raw.backgroundImageId
        : null,
    backgroundScope: raw.backgroundScope === 'global' ? 'global' : 'workbench',
    backgroundOverlay: percent(raw.backgroundOverlay, 20, 95, 78),
    backgroundBlur: percent(raw.backgroundBlur, 0, 20, 0),
    cardEffect,
    cardOpacity: percent(raw.cardOpacity, 76, 100, 92),
  };
}

export function backgroundImageUrl(imageId: string): string {
  return `/api/appearance/backgrounds/${imageId}`;
}

/**
 * The background a spec asks for, or `null` when it has none to show (default mode, or a mode
 * whose preset, colour or wallpaper is not chosen yet). Pure; values are already validated.
 */
export function resolveBackground(input: ThemeSpec): ResolvedBackground | null {
  const spec = normalizeThemeSpec(input);
  const mode = spec.backgroundMode;
  if (
    mode === 'default' ||
    (mode === 'preset' && spec.backgroundPreset === 'none') ||
    (mode === 'color' && !spec.backgroundColor) ||
    (mode === 'image' && !spec.backgroundImageId)
  ) {
    return null;
  }
  const vars: ResolvedBackground['vars'] = {
    '--app-bg-overlay': String(spec.backgroundOverlay / 100),
    '--app-bg-blur': `${spec.backgroundBlur}px`,
  };
  if (mode === 'color') vars['--app-bg-color'] = spec.backgroundColor;
  if (mode === 'image' && spec.backgroundImageId) {
    vars['--app-bg-image'] = `url("${backgroundImageUrl(spec.backgroundImageId)}")`;
  }
  return {
    mode,
    scope: spec.backgroundScope,
    preset: mode === 'preset' ? spec.backgroundPreset : 'none',
    imageId: mode === 'image' ? spec.backgroundImageId : null,
    vars,
  };
}

export function resolveThemeAccentHex(spec: ThemeSpec): string {
  if (spec.accentPreset === 'custom') {
    return normalizeHexColor(spec.customAccentHex, DEFAULT_ACCENT_HEX);
  }
  const preset = ACCENT_PRESETS.find((item) => item.id === spec.accentPreset);
  return preset ? preset.hex : DEFAULT_ACCENT_HEX;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function srgbChannelToLinear(channel255: number): number {
  const c = clamp(channel255 / 255, 0, 1);
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function linearChannelToSrgb(linear: number): number {
  const c = clamp(linear, 0, 1);
  const s = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
  return Math.round(clamp(s, 0, 1) * 255);
}

export function hexToRgb(hex: string): RgbColor {
  const normalized = normalizeHexColor(hex);
  const value = Number.parseInt(normalized.slice(1), 16);
  return {
    r: (value >> 16) & 255,
    g: (value >> 8) & 255,
    b: value & 255,
  };
}

export function rgbToHex({ r, g, b }: RgbColor): string {
  const hex = (n: number) => clamp(Math.round(n), 0, 255).toString(16).padStart(2, '0');
  return `#${hex(r)}${hex(g)}${hex(b)}`;
}

function formatRgba({ r, g, b }: RgbColor, alpha: number): string {
  const rounded = Math.round(clamp(alpha, 0, 1) * 100) / 100;
  return `rgba(${clamp(Math.round(r), 0, 255)}, ${clamp(Math.round(g), 0, 255)}, ${clamp(Math.round(b), 0, 255)}, ${rounded})`;
}

function compositeOver(fg: RgbColor, alpha: number, bg: RgbColor): RgbColor {
  const a = clamp(alpha, 0, 1);
  return {
    r: Math.round(fg.r * a + bg.r * (1 - a)),
    g: Math.round(fg.g * a + bg.g * (1 - a)),
    b: Math.round(fg.b * a + bg.b * (1 - a)),
  };
}

export function relativeLuminance(rgb: RgbColor): number {
  const r = srgbChannelToLinear(rgb.r);
  const g = srgbChannelToLinear(rgb.g);
  const b = srgbChannelToLinear(rgb.b);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastRatio(a: RgbColor | string, b: RgbColor | string): number {
  const lumA = relativeLuminance(typeof a === 'string' ? hexToRgb(a) : a);
  const lumB = relativeLuminance(typeof b === 'string' ? hexToRgb(b) : b);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

/** Björn Ottosson's exact sRGB -> OKLCH conversion. */
export function rgbToOklch(rgb: RgbColor): OklchColor {
  const r = srgbChannelToLinear(rgb.r);
  const g = srgbChannelToLinear(rgb.g);
  const b = srgbChannelToLinear(rgb.b);

  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);

  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const bLab = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;

  const C = Math.hypot(a, bLab);
  const rawHue = C < 1e-6 ? 0 : (Math.atan2(bLab, a) * 180) / Math.PI;
  const h = rawHue < 0 ? rawHue + 360 : rawHue;
  return { L: clamp(L, 0, 1), C, h };
}

function oklchToLinearRgbRaw(L: number, C: number, h: number): [number, number, number] {
  const rad = (h * Math.PI) / 180;
  const a = C * Math.cos(rad);
  const b = C * Math.sin(rad);

  const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
  const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
  const s_ = L - 0.0894841775 * a - 1.291485548 * b;

  const l = l_ * l_ * l_;
  const m = m_ * m_ * m_;
  const s = s_ * s_ * s_;

  const r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s;
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s;
  const bOut = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s;
  return [r, g, bOut];
}

function isInLinearSrgbGamut([r, g, b]: [number, number, number]): boolean {
  const eps = 1e-5;
  return r >= -eps && r <= 1 + eps && g >= -eps && g <= 1 + eps && b >= -eps && b <= 1 + eps;
}

/** Gamut-mapped OKLCH -> sRGB: preserves L and hue by binary-searching maximum in-gamut chroma. */
export function oklchToRgb({ L, C, h }: OklchColor): RgbColor {
  const clampedL = clamp(L, 0, 1);
  const clampedC = Math.max(0, C);
  const normH = ((h % 360) + 360) % 360;

  let candidate = oklchToLinearRgbRaw(clampedL, clampedC, normH);
  if (!isInLinearSrgbGamut(candidate)) {
    let lo = 0;
    let hi = clampedC;
    for (let i = 0; i < 14; i += 1) {
      const mid = (lo + hi) * 0.5;
      if (isInLinearSrgbGamut(oklchToLinearRgbRaw(clampedL, mid, normH))) {
        lo = mid;
      } else {
        hi = mid;
      }
    }
    candidate = oklchToLinearRgbRaw(clampedL, lo, normH);
  }
  return {
    r: linearChannelToSrgb(candidate[0]),
    g: linearChannelToSrgb(candidate[1]),
    b: linearChannelToSrgb(candidate[2]),
  };
}

function oklchToHex(color: OklchColor): string {
  return rgbToHex(oklchToRgb(color));
}

function adjustLightnessForContrast(
  base: OklchColor,
  againstList: readonly RgbColor[],
  minRatio: number,
  direction: 'darker' | 'lighter',
  bounds: [number, number] = [0.08, 0.97],
): { oklch: OklchColor; rgb: RgbColor } {
  let L = clamp(base.L, bounds[0], bounds[1]);
  let C = base.C;
  const h = base.h;
  const meets = (rgb: RgbColor) =>
    againstList.every((against) => contrastRatio(rgb, against) >= minRatio);

  let rgb = oklchToRgb({ L, C, h });
  if (meets(rgb)) return { oklch: { L, C, h }, rgb };

  const step = direction === 'darker' ? -0.015 : 0.015;
  for (let i = 0; i < 65; i += 1) {
    L = clamp(L + step, bounds[0], bounds[1]);
    rgb = oklchToRgb({ L, C, h });
    if (meets(rgb)) return { oklch: { L, C, h }, rgb };
    if (L === bounds[0] || L === bounds[1]) break;
  }

  // Fallback for high-chroma edge cases: gently reduce chroma at the bound.
  for (let i = 0; i < 12; i += 1) {
    C *= 0.8;
    rgb = oklchToRgb({ L, C, h });
    if (meets(rgb)) return { oklch: { L, C, h }, rgb };
  }
  return { oklch: { L, C: 0, h }, rgb: oklchToRgb({ L, C: 0, h }) };
}

function chooseSolidAndInk(
  input: OklchColor,
  resolvedBase: ResolvedBaseTheme,
): {
  solidOklch: OklchColor;
  solidRgb: RgbColor;
  solidHoverRgb: RgbColor;
  inkHex: string;
  inkRgb: RgbColor;
} {
  const isNeutral = input.C < 0.015;
  const clampedC = isNeutral ? input.C : clamp(input.C, 0.03, 0.21);
  const clampedL =
    resolvedBase === 'dark' ? clamp(input.L, 0.42, 0.84) : clamp(input.L, 0.24, 0.86);

  let solidOklch: OklchColor = { L: clampedL, C: clampedC, h: input.h };
  let solidRgb = oklchToRgb(solidOklch);

  const crLight = contrastRatio(solidRgb, LIGHT_ON_ACCENT_RGB);
  const crDark = contrastRatio(solidRgb, DARK_ON_ACCENT_RGB);
  const preferLightInk = crLight >= crDark;
  const inkHex = preferLightInk ? LIGHT_ON_ACCENT_HEX : DARK_ON_ACCENT_HEX;
  const inkRgb = preferLightInk ? LIGHT_ON_ACCENT_RGB : DARK_ON_ACCENT_RGB;

  // Eliminate the narrow mid-luminance dead zone so ink contrast is strictly >= 4.5:1.
  if (contrastRatio(solidRgb, inkRgb) < 4.6) {
    const adjusted = adjustLightnessForContrast(
      solidOklch,
      [inkRgb],
      4.65,
      preferLightInk ? 'darker' : 'lighter',
      resolvedBase === 'dark' ? [0.32, 0.92] : [0.18, 0.93],
    );
    solidOklch = adjusted.oklch;
    solidRgb = adjusted.rgb;
  }

  // Hover state shifts noticeably while preserving >= 4.5:1 against the same --ink-on-accent.
  const hoverTargetL = preferLightInk
    ? resolvedBase === 'dark'
      ? Math.min(solidOklch.L + 0.05, 0.72)
      : Math.max(solidOklch.L - 0.06, 0.16)
    : Math.max(solidOklch.L - 0.06, 0.62);

  let solidHoverRgb = oklchToRgb({ L: hoverTargetL, C: solidOklch.C, h: solidOklch.h });
  if (contrastRatio(solidHoverRgb, inkRgb) < 4.55) {
    const hoverAdjusted = adjustLightnessForContrast(
      { L: hoverTargetL, C: solidOklch.C, h: solidOklch.h },
      [inkRgb],
      4.6,
      preferLightInk ? 'darker' : 'lighter',
      [0.14, 0.94],
    );
    solidHoverRgb = hoverAdjusted.rgb;
  }

  return { solidOklch, solidRgb, solidHoverRgb, inkHex, inkRgb };
}

/**
 * Derive a harmonious, high-contrast Polaris star color in OKLCH via complementary hue rotation
 * (165 deg) + lightness/chroma clamping, avoiding muddy RGB 255-c inversion.
 */
function deriveBrandSealNodeHex(
  sealOklch: OklchColor,
  sealRgb: RgbColor,
  sealIsDark: boolean,
): string {
  const isNearAchromatic = sealOklch.C < 0.025;
  // Neutral charcoal seals receive a classic warm gold star; chromatic seals rotate 165 deg.
  const starHue = isNearAchromatic ? 84 : (sealOklch.h + 165) % 360;
  const starC = isNearAchromatic ? 0.12 : clamp(Math.max(sealOklch.C * 0.85, 0.11), 0.1, 0.17);
  const initialL = sealIsDark ? 0.87 : 0.34;

  const adjusted = adjustLightnessForContrast(
    { L: initialL, C: starC, h: starHue },
    [sealRgb],
    3.5,
    sealIsDark ? 'lighter' : 'darker',
    [0.16, 0.97],
  );
  return rgbToHex(adjusted.rgb);
}

/**
 * Deterministically derive the complete accent and brand-seal token set for a given ThemeSpec and
 * resolved base theme (`light` | `parchment` | `dark`). Pure and DOM-independent.
 */
export function resolveAccentTokens(
  spec: ThemeSpec,
  resolvedBase: ResolvedBaseTheme,
): AccentTokens {
  const normalized = normalizeThemeSpec(spec);
  if (normalized.accentPreset === 'default') {
    return { ...DEFAULT_ACCENT_TOKENS[resolvedBase] };
  }

  const seedHex = resolveThemeAccentHex(normalized);
  const seedRgb = hexToRgb(seedHex);
  const seedOklch = rgbToOklch(seedRgb);
  const isNeutral = seedOklch.C < 0.015;
  const baseC = isNeutral ? seedOklch.C : clamp(seedOklch.C, 0.03, 0.21);

  const { solidOklch, solidRgb, solidHoverRgb, inkHex } = chooseSolidAndInk(
    seedOklch,
    resolvedBase,
  );

  const sealIsDark = inkHex === LIGHT_ON_ACCENT_HEX;
  const brandSealNodeHex = deriveBrandSealNodeHex(solidOklch, solidRgb, sealIsDark);

  const surfaceMeta = BASE_SURFACES[resolvedBase];
  const surfaceRgb = hexToRgb(surfaceMeta.surface);
  const bgAppRgb = hexToRgb(surfaceMeta.bgApp);
  const elevatedRgb = hexToRgb(surfaceMeta.surfaceElevated);

  if (resolvedBase === 'dark') {
    const liftedAccent = adjustLightnessForContrast(
      {
        L: Math.max(seedOklch.L, 0.72),
        C: isNeutral ? baseC : Math.min(baseC, 0.17),
        h: seedOklch.h,
      },
      [surfaceRgb, bgAppRgb, elevatedRgb],
      4.9,
      'lighter',
      [0.64, 0.93],
    );
    const softComposite = compositeOver(liftedAccent.rgb, 0.16, surfaceRgb);
    const accentChecked = adjustLightnessForContrast(
      liftedAccent.oklch,
      [surfaceRgb, bgAppRgb, elevatedRgb, softComposite],
      4.6,
      'lighter',
      [0.64, 0.94],
    );
    const accentHover = adjustLightnessForContrast(
      { L: Math.min(accentChecked.oklch.L + 0.07, 0.95), C: accentChecked.oklch.C, h: seedOklch.h },
      [surfaceRgb, elevatedRgb],
      5.2,
      'lighter',
      [0.7, 0.96],
    );
    const accentInk = adjustLightnessForContrast(
      { L: Math.min(accentChecked.oklch.L + 0.08, 0.96), C: accentChecked.oklch.C, h: seedOklch.h },
      [surfaceRgb, elevatedRgb, softComposite],
      5.4,
      'lighter',
      [0.72, 0.96],
    );
    const focusRing = adjustLightnessForContrast(
      { L: Math.max(accentChecked.oklch.L, 0.72), C: accentChecked.oklch.C, h: seedOklch.h },
      [surfaceRgb, bgAppRgb],
      4.5,
      'lighter',
      [0.66, 0.94],
    );

    return {
      '--accent': rgbToHex(accentChecked.rgb),
      '--accent-hover': rgbToHex(accentHover.rgb),
      '--accent-solid': rgbToHex(solidRgb),
      '--accent-solid-hover': rgbToHex(solidHoverRgb),
      '--accent-soft': formatRgba(accentChecked.rgb, 0.16),
      '--accent-soft-hover': formatRgba(accentChecked.rgb, 0.25),
      '--accent-border': formatRgba(accentChecked.rgb, 0.4),
      '--accent-ink': rgbToHex(accentInk.rgb),
      '--focus-ring': rgbToHex(focusRing.rgb),
      '--focus-glow': formatRgba(accentChecked.rgb, 0.24),
      '--machine-selection-bg': formatRgba(accentChecked.rgb, 0.32),
      '--ink-on-accent': inkHex,
      '--brand-seal-bg': rgbToHex(solidRgb),
      '--brand-seal-ink': inkHex,
      '--brand-seal-node': brandSealNodeHex,
    };
  }

  // Light and parchment modes: paper-harmonious soft tints + strictly readable text/ink accents.
  const isParchment = resolvedBase === 'parchment';
  const softC = isNeutral ? 0 : Math.min(baseC * 0.24, 0.032);
  const softHoverC = isNeutral ? 0 : Math.min(baseC * 0.34, 0.045);
  const borderC = isNeutral ? 0 : Math.min(baseC * 0.55, 0.075);

  const accentSoftRgb = oklchToRgb({
    L: isParchment ? 0.925 : 0.952,
    C: softC,
    h: seedOklch.h,
  });
  const accentSoftHoverRgb = oklchToRgb({
    L: isParchment ? 0.895 : 0.918,
    C: softHoverC,
    h: seedOklch.h,
  });
  const accentBorderRgb = oklchToRgb({
    L: isParchment ? 0.74 : 0.76,
    C: borderC,
    h: seedOklch.h,
  });

  const textAccent = adjustLightnessForContrast(
    { L: Math.min(seedOklch.L, 0.54), C: baseC, h: seedOklch.h },
    [surfaceRgb, bgAppRgb, accentSoftRgb],
    4.65,
    'darker',
    [0.16, 0.58],
  );
  const accentHover = adjustLightnessForContrast(
    { L: Math.max(textAccent.oklch.L - 0.06, 0.14), C: textAccent.oklch.C, h: seedOklch.h },
    [surfaceRgb, bgAppRgb, accentSoftHoverRgb],
    5.2,
    'darker',
    [0.12, 0.52],
  );
  const accentInk = adjustLightnessForContrast(
    { L: Math.max(textAccent.oklch.L - 0.04, 0.14), C: textAccent.oklch.C, h: seedOklch.h },
    [surfaceRgb, bgAppRgb, accentSoftRgb, accentSoftHoverRgb],
    5.1,
    'darker',
    [0.12, 0.54],
  );
  const focusRingHex = oklchToHex({
    L: clamp(textAccent.oklch.L + 0.18, 0.52, 0.66),
    C: isNeutral ? 0 : clamp(baseC * 0.82, 0.04, 0.13),
    h: seedOklch.h,
  });

  return {
    '--accent': rgbToHex(textAccent.rgb),
    '--accent-hover': rgbToHex(accentHover.rgb),
    '--accent-solid': rgbToHex(solidRgb),
    '--accent-solid-hover': rgbToHex(solidHoverRgb),
    '--accent-soft': rgbToHex(accentSoftRgb),
    '--accent-soft-hover': rgbToHex(accentSoftHoverRgb),
    '--accent-border': rgbToHex(accentBorderRgb),
    '--accent-ink': rgbToHex(accentInk.rgb),
    '--focus-ring': focusRingHex,
    '--focus-glow': formatRgba(textAccent.rgb, isParchment ? 0.16 : 0.14),
    '--machine-selection-bg': formatRgba(textAccent.rgb, 0.24),
    '--ink-on-accent': inkHex,
    '--brand-seal-bg': rgbToHex(solidRgb),
    '--brand-seal-ink': inkHex,
    '--brand-seal-node': brandSealNodeHex,
  };
}

/**
 * The share of the picture that reaches text on a card is (1 - card) x (1 - overlay). At 12% or
 * less, `--ink-secondary` keeps >= 4.5:1 over a pure black or pure white wallpaper in all three
 * bases, so a weak overlay raises the card's minimum opacity above the 76% floor.
 */
const MAX_SHOW_THROUGH = 0.12;

export function readableOpacityFloor(overlay: number | undefined): number {
  if (typeof overlay !== 'number' || !Number.isFinite(overlay)) return 76;
  const covered = clamp(overlay, 20, 95) / 100;
  return Math.max(76, Math.ceil(100 * (1 - MAX_SHOW_THROUGH / (1 - covered))));
}

/**
 * Functional surface token mapping consumed by built-in views and future multi-view plugins.
 * Automatically degrades to crisp opaque solid surfaces whenever `hasBackground` is false or
 * `effect === 'solid'`.
 */
export function resolveSurfaceTokens(
  resolvedBase: ResolvedBaseTheme,
  cardPolicy: CardEffect | CardSurfacePolicy = 'solid',
  hasBackground = false,
): SurfaceTokens {
  const base = BASE_SURFACES[resolvedBase];
  const effect: CardEffect =
    typeof cardPolicy === 'string'
      ? VALID_CARD_EFFECTS.has(cardPolicy)
        ? cardPolicy
        : 'solid'
      : VALID_CARD_EFFECTS.has(cardPolicy.effect)
        ? cardPolicy.effect
        : 'solid';

  if (!hasBackground || effect === 'solid') {
    return {
      '--surface': base.surface,
      '--surface-subtle': base.surfaceSubtle,
      '--surface-elevated': base.surfaceElevated,
      '--card-backdrop-filter': 'none',
    };
  }

  const rawOpacity =
    typeof cardPolicy === 'string' ||
    typeof cardPolicy.opacity !== 'number' ||
    !Number.isFinite(cardPolicy.opacity)
      ? 92
      : cardPolicy.opacity;
  const floor = readableOpacityFloor(
    typeof cardPolicy === 'string' ? undefined : cardPolicy.overlay,
  );
  const clampedOpacity = clamp(Math.round(rawOpacity), floor, 100);
  const alpha = clampedOpacity / 100;
  const subtleAlpha = clamp(Math.round(clampedOpacity - 4), floor, 100) / 100;
  const elevatedAlpha = clamp(Math.round(clampedOpacity + 3), floor, 100) / 100;

  return {
    '--surface': formatRgba(hexToRgb(base.surface), alpha),
    '--surface-subtle': formatRgba(hexToRgb(base.surfaceSubtle), subtleAlpha),
    '--surface-elevated': formatRgba(hexToRgb(base.surfaceElevated), elevatedAlpha),
    '--card-backdrop-filter': effect === 'frosted' ? 'blur(10px)' : 'none',
  };
}

/**
 * Precompute a zero-FOUC snapshot for all three resolved base themes.
 * Returns `null` when the theme uses the default accent (no inline overrides needed on boot).
 */
export function buildThemeSnapshot(spec: ThemeSpec): ThemeTokenSnapshot | null {
  const normalized = normalizeThemeSpec(spec);
  if (normalized.accentPreset === 'default') return null;
  return {
    schema: THEME_SPEC_SCHEMA,
    accentPreset: normalized.accentPreset,
    tokens: {
      light: resolveAccentTokens(normalized, 'light'),
      parchment: resolveAccentTokens(normalized, 'parchment'),
      dark: resolveAccentTokens(normalized, 'dark'),
    },
  };
}

/**
 * Apply whitelisted theme CSS custom properties to any HTMLElement (documentElement globally,
 * or a plugin/view container locally). Non-whitelisted properties or unsafe values are ignored.
 */
export function applyThemeTokens(
  target: ThemeStyleTarget | null | undefined,
  tokens: Partial<Record<string, string | null>>,
): void {
  const style = target?.style;
  if (!style) return;
  for (const [name, value] of Object.entries(tokens)) {
    if (!ALLOWED_THEME_TOKEN_SET.has(name)) continue;
    if (value === null || value === undefined || value === '') {
      if (typeof style.removeProperty === 'function') {
        style.removeProperty(name);
      }
      continue;
    }
    const trimmed = String(value).trim();
    if (!SAFE_CSS_TOKEN_VALUE.test(trimmed)) continue;
    if (typeof style.setProperty === 'function') {
      style.setProperty(name, trimmed);
    }
  }
}

export function clearThemeTokens(
  target: ThemeStyleTarget | null | undefined,
  tokenNames: readonly ThemeTokenName[] = ALLOWED_ACCENT_TOKENS,
): void {
  const style = target?.style;
  if (!style || typeof style.removeProperty !== 'function') return;
  for (const name of tokenNames) {
    if (ALLOWED_THEME_TOKEN_SET.has(name)) {
      style.removeProperty(name);
    }
  }
}
