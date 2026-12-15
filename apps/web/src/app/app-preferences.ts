import type { TextLayerMode } from '../reader/automatic-text-layer';
import type { GlossPlacement } from '../reader/selection-gloss';

export type ThemeMode = 'system' | 'light' | 'parchment' | 'dark';
export type PdfPageTone = 'original' | 'warm' | 'dim';
export type ResolvedTheme = 'light' | 'parchment' | 'dark';

export type AppPreferences = {
  nickname: string;
  textLayerMode: TextLayerMode;
  renderMath: boolean;
  importMode: 'directory' | 'server';
  showZoteroSidebar: boolean;
  themeMode: ThemeMode;
  pdfPageTone: PdfPageTone;
  /** 译 / 查: one card in the sidebar (译查合一), or the result under the selection (分开). */
  glossPlacement: GlossPlacement;
};

export const PREFERENCES_KEY = 'xuntu:preferences:v1';
export const APP_PREFERENCES_EVENT = 'xuntu:preferences-changed';
export const OPEN_ZOTERO_IMPORT_EVENT = 'xuntu:open-zotero-import';

export const DEFAULT_PREFERENCES: AppPreferences = {
  nickname: '',
  textLayerMode: 'auto',
  renderMath: true,
  importMode: 'directory',
  showZoteroSidebar: false,
  themeMode: 'system',
  pdfPageTone: 'original',
  glossPlacement: 'sidebar',
};

const VALID_THEME_MODES: readonly ThemeMode[] = ['system', 'light', 'parchment', 'dark'];
const VALID_PDF_TONES: readonly PdfPageTone[] = ['original', 'warm', 'dim'];

export function normalizeAppPreferences(input: unknown): AppPreferences {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { ...DEFAULT_PREFERENCES };
  }
  const value = input as Record<string, unknown>;
  if ('version' in value && value.version !== undefined && value.version !== 1) {
    return { ...DEFAULT_PREFERENCES };
  }
  return {
    nickname: typeof value.nickname === 'string' ? value.nickname.trim().slice(0, 32) : '',
    textLayerMode:
      value.textLayerMode === 'auto' ||
      value.textLayerMode === 'native' ||
      value.textLayerMode === 'machine'
        ? value.textLayerMode
        : 'auto',
    renderMath: value.renderMath !== false,
    importMode: value.importMode === 'server' ? 'server' : 'directory',
    showZoteroSidebar: value.showZoteroSidebar === true,
    themeMode: VALID_THEME_MODES.includes(value.themeMode as ThemeMode)
      ? (value.themeMode as ThemeMode)
      : 'system',
    pdfPageTone: VALID_PDF_TONES.includes(value.pdfPageTone as PdfPageTone)
      ? (value.pdfPageTone as PdfPageTone)
      : 'original',
    glossPlacement: value.glossPlacement === 'pill' ? 'pill' : 'sidebar',
  };
}

export function parsePreferences(raw: string | null): AppPreferences {
  try {
    const value = JSON.parse(raw || 'null');
    if (!value || typeof value !== 'object' || Array.isArray(value) || value.version !== 1) {
      return { ...DEFAULT_PREFERENCES };
    }
    return normalizeAppPreferences(value);
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

export function loadPreferences(): AppPreferences {
  try {
    return parsePreferences(localStorage.getItem(PREFERENCES_KEY));
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

export const loadAppPreferences = loadPreferences;

export function savePreferences(storage: Pick<Storage, 'setItem'>, value: AppPreferences) {
  const next = parsePreferences(JSON.stringify({ ...value, version: 1 }));
  storage.setItem(PREFERENCES_KEY, JSON.stringify({ ...next, version: 1 }));
  if (
    typeof window !== 'undefined' &&
    typeof window.dispatchEvent === 'function' &&
    typeof CustomEvent === 'function'
  ) {
    window.dispatchEvent(new CustomEvent(APP_PREFERENCES_EVENT, { detail: next }));
  }
  return next;
}

export function resolveThemeMode(mode: ThemeMode, prefersDark: boolean): ResolvedTheme {
  return mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode;
}

export function nextQuickThemeMode(currentResolved: ResolvedTheme): ThemeMode {
  if (currentResolved === 'light') return 'parchment';
  if (currentResolved === 'parchment') return 'dark';
  return 'light';
}

export function applyThemeToDocument(
  preferences: Pick<AppPreferences, 'themeMode' | 'pdfPageTone'>,
  doc?: Document,
  prefersDark?: boolean,
): ResolvedTheme {
  const dark =
    prefersDark ??
    (typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : false);
  const resolved = resolveThemeMode(preferences.themeMode, dark);
  const targetDoc = doc ?? (typeof document !== 'undefined' ? document : undefined);
  if (targetDoc) {
    const root = targetDoc.documentElement;
    root.dataset.theme = resolved;
    root.dataset.pdfTone = preferences.pdfPageTone;
    root.style.colorScheme = resolved === 'dark' ? 'dark' : 'light';
    const meta = targetDoc.getElementById('xuntu-theme-color');
    if (meta) {
      meta.setAttribute(
        'content',
        resolved === 'dark' ? '#111715' : resolved === 'parchment' ? '#f2ece1' : '#f4f6f3',
      );
    }
  }
  return resolved;
}
