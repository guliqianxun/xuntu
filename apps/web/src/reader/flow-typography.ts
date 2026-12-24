import { useCallback, useSyncExternalStore } from 'react';

export type FlowLineHeight = 'compact' | 'normal' | 'relaxed';
export type FlowPageWidth = 'narrow' | 'normal' | 'wide';

export type FlowTypography = {
  lineHeight: FlowLineHeight;
  pageWidth: FlowPageWidth;
};

export const FLOW_TYPOGRAPHY_KEY = 'xuntu:flow-typography:v1';
export const FLOW_TYPOGRAPHY_EVENT = 'xuntu:flow-typography-changed';

export const FLOW_LINE_HEIGHTS: readonly {
  value: FlowLineHeight;
  css: string;
  label: string;
}[] = [
  { value: 'compact', css: '1.55', label: '紧凑（1.55）' },
  { value: 'normal', css: '1.8', label: '适中（1.8）' },
  { value: 'relaxed', css: '2.05', label: '宽松（2.05）' },
];

export const FLOW_PAGE_WIDTHS: readonly {
  value: FlowPageWidth;
  css: string;
  label: string;
}[] = [
  { value: 'narrow', css: '640px', label: '窄栏（640px）' },
  { value: 'normal', css: '780px', label: '标准（780px）' },
  { value: 'wide', css: '960px', label: '宽栏（960px）' },
];

export const DEFAULT_FLOW_TYPOGRAPHY: FlowTypography = {
  lineHeight: 'normal',
  pageWidth: 'normal',
};

const VALID_LINE_HEIGHTS = new Set<FlowLineHeight>(['compact', 'normal', 'relaxed']);
const VALID_PAGE_WIDTHS = new Set<FlowPageWidth>(['narrow', 'normal', 'wide']);

export function normalizeFlowTypography(input: unknown): FlowTypography {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { ...DEFAULT_FLOW_TYPOGRAPHY };
  }
  const value = input as Record<string, unknown>;
  const lineHeight = VALID_LINE_HEIGHTS.has(value.lineHeight as FlowLineHeight)
    ? (value.lineHeight as FlowLineHeight)
    : 'normal';
  const pageWidth = VALID_PAGE_WIDTHS.has(value.pageWidth as FlowPageWidth)
    ? (value.pageWidth as FlowPageWidth)
    : 'normal';
  return { lineHeight, pageWidth };
}

let memoryTypography: FlowTypography = DEFAULT_FLOW_TYPOGRAPHY;
let storageUnavailable = false;
let cachedKey = '';
let cachedSnapshot: FlowTypography = DEFAULT_FLOW_TYPOGRAPHY;

function currentStorage(): Pick<Storage, 'getItem' | 'setItem'> | null {
  try {
    if (typeof localStorage !== 'undefined' && localStorage) return localStorage;
    if (typeof window !== 'undefined' && window.localStorage) return window.localStorage;
  } catch {
    return null;
  }
  return null;
}

export function loadFlowTypography(): FlowTypography {
  const storage = currentStorage();
  if (!storage) return memoryTypography;
  try {
    const raw = storage.getItem(FLOW_TYPOGRAPHY_KEY);
    if (!raw) return storageUnavailable ? memoryTypography : { ...DEFAULT_FLOW_TYPOGRAPHY };
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ...DEFAULT_FLOW_TYPOGRAPHY };
    }
    return normalizeFlowTypography(parsed);
  } catch {
    return memoryTypography;
  }
}

function getFlowTypographySnapshot(): FlowTypography {
  const next = loadFlowTypography();
  const key = `${next.lineHeight}:${next.pageWidth}`;
  if (key !== cachedKey) {
    cachedKey = key;
    cachedSnapshot = next;
  }
  return cachedSnapshot;
}

const localListeners = new Set<() => void>();

export function saveFlowTypography(nextInput: FlowTypography): FlowTypography {
  const next = normalizeFlowTypography(nextInput);
  memoryTypography = next;
  cachedKey = `${next.lineHeight}:${next.pageWidth}`;
  cachedSnapshot = next;
  const storage = currentStorage();
  if (storage) {
    try {
      storage.setItem(FLOW_TYPOGRAPHY_KEY, JSON.stringify({ ...next, version: 1 }));
      storageUnavailable = false;
    } catch {
      storageUnavailable = true;
    }
  } else {
    storageUnavailable = true;
  }
  for (const listener of localListeners) listener();
  if (
    typeof window !== 'undefined' &&
    typeof window.dispatchEvent === 'function' &&
    typeof CustomEvent === 'function'
  ) {
    window.dispatchEvent(new CustomEvent(FLOW_TYPOGRAPHY_EVENT, { detail: next }));
  }
  return next;
}

export function flowTypographyVars(value: FlowTypography): {
  '--web-line-height': string;
  '--web-page-width': string;
} {
  const lh =
    FLOW_LINE_HEIGHTS.find((item) => item.value === value.lineHeight) ?? FLOW_LINE_HEIGHTS[1];
  const pw = FLOW_PAGE_WIDTHS.find((item) => item.value === value.pageWidth) ?? FLOW_PAGE_WIDTHS[1];
  return {
    '--web-line-height': lh.css,
    '--web-page-width': pw.css,
  };
}

function subscribeFlowTypography(onChange: () => void) {
  localListeners.add(onChange);
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {
      localListeners.delete(onChange);
    };
  }
  const onStorage = (event: Event) => {
    if (
      'key' in event &&
      (event as StorageEvent).key &&
      (event as StorageEvent).key !== FLOW_TYPOGRAPHY_KEY
    )
      return;
    onChange();
  };
  window.addEventListener('storage', onStorage);
  return () => {
    localListeners.delete(onChange);
    window.removeEventListener('storage', onStorage);
  };
}

/** Per-device flow typography preferences (line height & page width), synced across open tabs. */
export function useFlowTypography() {
  const value = useSyncExternalStore(subscribeFlowTypography, getFlowTypographySnapshot);
  const update = useCallback((next: FlowTypography) => {
    saveFlowTypography(next);
  }, []);
  return [value, update] as const;
}
