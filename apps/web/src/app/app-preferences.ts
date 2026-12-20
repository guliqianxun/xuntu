import type { Locale, LocaleSetting } from './i18n';
import type { TextLayerMode } from '../reader/automatic-text-layer';
import {
  ALLOWED_ACCENT_TOKENS,
  ALLOWED_SURFACE_TOKENS,
  BACKGROUND_VARS,
  DEFAULT_THEME_SPEC,
  applyThemeTokens,
  backgroundImageUrl,
  buildThemeSnapshot,
  clearThemeTokens,
  normalizeThemeSpec,
  resolveAccentTokens,
  resolveBackground,
  resolveSurfaceTokens,
  type ThemeSpec,
} from './theme-palette.ts';

export type { ThemeSpec } from './theme-palette.ts';

export type ThemeMode = 'system' | 'light' | 'parchment' | 'dark';
export type PdfPageTone = 'original' | 'warm' | 'dim';
export type ResolvedTheme = 'light' | 'parchment' | 'dark';

/** What 译 translates into: the interface language, or one chosen apart from it. */
export type TranslationTarget = 'interface' | Locale;

export type AppPreferences = {
  nickname: string;
  textLayerMode: TextLayerMode;
  renderMath: boolean;
  importMode: 'directory' | 'server';
  showZoteroSidebar: boolean;
  themeMode: ThemeMode;
  pdfPageTone: PdfPageTone;
  theme: ThemeSpec;
  locale: LocaleSetting;
  translateTo: TranslationTarget;
  /** 寻之's growth in the toolbar and 馆藏中心 · 足迹; the footprints stay either way. */
  showXunzhiGrowth: boolean;
  /** 寻之 brings back, word for word, things the reader wrote (足迹 only). */
  recallQuotes: boolean;
  /** …including comments and notes imported from Zotero. */
  recallZotero: boolean;
};

export const PREFERENCES_KEY = 'xuntu:preferences:v1';
export const THEME_SNAPSHOT_KEY = 'xuntu:theme-snapshot:v1';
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
  theme: { ...DEFAULT_THEME_SPEC },
  locale: 'system',
  translateTo: 'interface',
  showXunzhiGrowth: true,
  recallQuotes: true,
  recallZotero: true,
};

const VALID_THEME_MODES: readonly ThemeMode[] = ['system', 'light', 'parchment', 'dark'];
const VALID_LOCALES: readonly LocaleSetting[] = ['system', 'zh', 'en', 'ja'];
const VALID_TARGETS: readonly TranslationTarget[] = ['interface', 'zh', 'en', 'ja'];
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
    theme: normalizeThemeSpec(value.theme),
    // Preferences saved before the interface had languages belong to someone reading Chinese.
    locale: !('locale' in value)
      ? 'zh'
      : VALID_LOCALES.includes(value.locale as LocaleSetting)
        ? (value.locale as LocaleSetting)
        : 'system',
    translateTo: VALID_TARGETS.includes(value.translateTo as TranslationTarget)
      ? (value.translateTo as TranslationTarget)
      : 'interface',
    showXunzhiGrowth: value.showXunzhiGrowth !== false,
    recallQuotes: value.recallQuotes !== false,
    recallZotero: value.recallZotero !== false,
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

export function savePreferences(
  storage: Pick<Storage, 'setItem'> & Partial<Pick<Storage, 'removeItem'>>,
  value: AppPreferences,
) {
  const next = parsePreferences(JSON.stringify({ ...value, version: 1 }));
  storage.setItem(PREFERENCES_KEY, JSON.stringify({ ...next, version: 1 }));
  try {
    const snapshot = buildThemeSnapshot(next.theme);
    if (snapshot) {
      storage.setItem(THEME_SNAPSHOT_KEY, JSON.stringify(snapshot));
    } else if (typeof storage.removeItem === 'function') {
      storage.removeItem(THEME_SNAPSHOT_KEY);
    } else {
      storage.setItem(THEME_SNAPSHOT_KEY, '');
    }
  } catch {
    /* Snapshot cache is a progressive enhancement for zero-FOUC boot */
  }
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

// Wallpapers are served `immutable`, so a deleted one can still sit in this browser's cache.
// Each is revalidated once per page; one that answers 404 is not shown again.
const probedImages = new Set<string>();
const missingImages = new Set<string>();
// Open settings re-render when this changes (`useSyncExternalStore`).
const missingListeners = new Set<() => void>();
let missingVersion = 0;

function setMissing(imageId: string, missing: boolean) {
  if (missing) missingImages.add(imageId);
  else missingImages.delete(imageId);
  missingVersion += 1;
  for (const listener of missingListeners) listener();
}

export function subscribeMissingImages(listener: () => void) {
  missingListeners.add(listener);
  return () => {
    missingListeners.delete(listener);
  };
}

export function missingImagesVersion() {
  return missingVersion;
}

/** This page learned the wallpaper is gone: never show it again, even from the HTTP cache. */
export function markBackgroundImageMissing(imageId: string) {
  setMissing(imageId, true);
}

/** The server just stored this wallpaper (possibly restoring a missing file under its old id). */
export function markBackgroundImagePresent(imageId: string) {
  probedImages.add(imageId);
  if (missingImages.has(imageId)) setMissing(imageId, false);
}

/** The background this page shows for a spec: a wallpaper known to be gone counts as none. */
export function shownBackground(theme: ThemeSpec) {
  const id = theme.backgroundImageId;
  return resolveBackground(
    id && missingImages.has(id) ? { ...theme, backgroundImageId: null } : theme,
  );
}

/**
 * Show the theme's background through the fixed `.app-backdrop` layer (data attributes and
 * custom properties on the root), with translucent card surfaces only while one is shown.
 */
function applyBackground(root: HTMLElement, theme: ThemeSpec, resolved: ResolvedTheme) {
  const background = shownBackground(theme);
  for (const name of BACKGROUND_VARS) root.style.removeProperty?.(name);
  if (!background) {
    delete root.dataset.appBackground;
    delete root.dataset.backgroundScope;
    delete root.dataset.backgroundPreset;
    delete root.dataset.backgroundImage;
    clearThemeTokens(root, ALLOWED_SURFACE_TOKENS);
    return;
  }
  root.dataset.appBackground = background.mode;
  root.dataset.backgroundScope = background.scope;
  if (background.mode === 'preset') root.dataset.backgroundPreset = background.preset;
  else delete root.dataset.backgroundPreset;
  for (const [name, value] of Object.entries(background.vars)) {
    root.style.setProperty?.(name, value);
  }
  if (theme.cardEffect === 'solid') {
    clearThemeTokens(root, ALLOWED_SURFACE_TOKENS);
  } else {
    const policy = {
      effect: theme.cardEffect,
      opacity: theme.cardOpacity,
      overlay: theme.backgroundOverlay,
    };
    applyThemeTokens(root, resolveSurfaceTokens(resolved, policy, true));
  }
  const imageId = background.imageId;
  if (!imageId) {
    delete root.dataset.backgroundImage;
    return;
  }
  root.dataset.backgroundImage = imageId;
  if (probedImages.has(imageId) || typeof fetch !== 'function') return;
  probedImages.add(imageId);
  fetch(backgroundImageUrl(imageId), { cache: 'no-cache' })
    .then((response) => {
      if (response.status !== 404) return;
      setMissing(imageId, true);
      if (root.dataset.backgroundImage === imageId) applyBackground(root, theme, resolved);
    })
    .catch(() => {
      /* Offline or server restarting: keep showing what the browser has. */
    });
}

export function applyThemeToDocument(
  preferences: Pick<AppPreferences, 'themeMode' | 'pdfPageTone'> & { theme?: ThemeSpec },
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
    const theme = normalizeThemeSpec(preferences.theme);
    if (theme.accentPreset === 'default') {
      clearThemeTokens(root, ALLOWED_ACCENT_TOKENS);
    } else {
      applyThemeTokens(root, resolveAccentTokens(theme, resolved));
    }
    applyBackground(root, theme, resolved);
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
