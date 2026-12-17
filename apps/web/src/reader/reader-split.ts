import type { ReadingTab } from '../guide/reading-guide';

export const READER_SPLIT_KEY = 'xuntu:reader-split:v1';
export const DEFAULT_SIDEBAR_RATIO = 0.34;
export const READER_SPLIT_GUTTER = 8;
const MIN_DOCUMENT_WIDTH = 360;
const MIN_SIDEBAR_WIDTH = 320;
type StorageProvider = () => Pick<Storage, 'getItem' | 'setItem'>;

export function readReaderSplit(storage: StorageProvider = () => localStorage) {
  try {
    const raw = storage().getItem(READER_SPLIT_KEY);
    const value = raw ? JSON.parse(raw) : null;
    const ratio =
      value?.version === 1 &&
      typeof value.sidebarRatio === 'number' &&
      Number.isFinite(value.sidebarRatio) &&
      value.sidebarRatio >= 0.05 &&
      value.sidebarRatio <= 0.95
        ? value.sidebarRatio
        : DEFAULT_SIDEBAR_RATIO;
    return { ratio, unavailable: false };
  } catch {
    return { ratio: DEFAULT_SIDEBAR_RATIO, unavailable: true };
  }
}

export function saveReaderSplit(ratio: number, storage: StorageProvider = () => localStorage) {
  if (!Number.isFinite(ratio) || ratio < 0.05 || ratio > 0.95) return false;
  try {
    storage().setItem(READER_SPLIT_KEY, JSON.stringify({ version: 1, sidebarRatio: ratio }));
    return true;
  } catch {
    return false;
  }
}

// Clamp the visible split without overwriting the preferred ratio when the window shrinks.
export function readerSplitGeometry(width: number, preferredRatio: number) {
  const available = Math.max(1, width - READER_SPLIT_GUTTER);
  const canFit = available >= MIN_DOCUMENT_WIDTH + MIN_SIDEBAR_WIDTH;
  const min = canFit ? Math.max(0.05, MIN_SIDEBAR_WIDTH / available) : 0.5;
  const max = canFit ? Math.min(0.95, 1 - MIN_DOCUMENT_WIDTH / available) : 0.5;
  const ratio = Math.max(
    min,
    Math.min(max, Number.isFinite(preferredRatio) ? preferredRatio : DEFAULT_SIDEBAR_RATIO),
  );
  return { available, min, max, ratio, sidebarWidth: available * ratio };
}

export function readerSplitAtPointer(width: number, left: number, clientX: number) {
  // The pointer follows the centre of the gutter, including on a nonzero container offset.
  const available = Math.max(1, width - READER_SPLIT_GUTTER);
  return readerSplitGeometry(width, 1 - (clientX - left - READER_SPLIT_GUTTER / 2) / available)
    .ratio;
}

export const READER_SIDEBAR_KEY = 'xuntu:reader-sidebar:v1';
const READING_TABS: readonly ReadingTab[] = [
  'outline',
  'materials',
  'annotations',
  'framework',
  'relations',
  'details',
];
export type ReaderSidebarState = { open: boolean; tab: ReadingTab };

/**
 * The sidebar as the reader last left it. With nothing stored, or a damaged entry, it is closed: a
 * first document opens on its own text.
 */
export function readReaderSidebar(
  storage: StorageProvider = () => localStorage,
): ReaderSidebarState {
  try {
    const value = JSON.parse(storage().getItem(READER_SIDEBAR_KEY) || 'null');
    return {
      open: value?.open === true,
      tab: READING_TABS.includes(value?.tab) ? value.tab : 'outline',
    };
  } catch {
    return { open: false, tab: 'outline' };
  }
}

export function saveReaderSidebar(
  state: ReaderSidebarState,
  storage: StorageProvider = () => localStorage,
) {
  try {
    storage().setItem(READER_SIDEBAR_KEY, JSON.stringify(state));
  } catch {
    // Storage is unavailable (private mode, quota): the sidebar just starts from its default.
  }
}
