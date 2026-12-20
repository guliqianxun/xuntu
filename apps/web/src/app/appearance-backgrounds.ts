import { apiRaw } from './api.ts';
import { markBackgroundImageMissing, markBackgroundImagePresent } from './app-preferences.ts';
import type { ThemeSpec } from './theme-palette.ts';

/** One row of the installation's bounded wallpaper table (`/api/appearance/backgrounds`). */
export type BackgroundAsset = {
  id: string;
  sha256: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  width: number;
  height: number;
  created_at: string;
  url: string;
};

export type BackgroundLibrary = {
  items: BackgroundAsset[];
  max_count: number;
  max_bytes: number;
  max_file_bytes: number;
  used_bytes: number;
};

export const BACKGROUND_UPLOAD_TYPES = ['image/png', 'image/jpeg', 'image/webp'];
export const MAX_BACKGROUND_SIDE = 2560;
export const MAX_BACKGROUND_FILE_BYTES = 5 * 1024 * 1024;

/**
 * What to send for a picture: `null` when its type is not allowed, otherwise whether it has to be
 * re-encoded (longest side over 2560 px, or over 5 MB) and at what size.
 */
export function planBackgroundUpload(file: {
  type: string;
  size: number;
  width: number;
  height: number;
}): { reencode: boolean; width: number; height: number } | null {
  const valid = (n: number) => Number.isFinite(n) && n > 0;
  if (!BACKGROUND_UPLOAD_TYPES.includes(file.type) || !valid(file.width) || !valid(file.height)) {
    return null;
  }
  const scale = Math.min(1, MAX_BACKGROUND_SIDE / Math.max(file.width, file.height));
  return {
    reencode: scale < 1 || file.size > MAX_BACKGROUND_FILE_BYTES,
    width: Math.max(1, Math.round(file.width * scale)),
    height: Math.max(1, Math.round(file.height * scale)),
  };
}

async function prepareBackgroundFile(file: File): Promise<Blob> {
  if (!BACKGROUND_UPLOAD_TYPES.includes(file.type)) {
    throw new Error('只支持 PNG、JPEG 或 WebP 图片');
  }
  const bitmap = await createImageBitmap(file).catch(() => null);
  if (!bitmap) throw new Error('无法读取这张图片');
  const plan = planBackgroundUpload({
    type: file.type,
    size: file.size,
    width: bitmap.width,
    height: bitmap.height,
  });
  if (!plan?.reencode) {
    bitmap.close();
    return file;
  }
  const canvas = document.createElement('canvas');
  canvas.width = plan.width;
  canvas.height = plan.height;
  canvas.getContext('2d')?.drawImage(bitmap, 0, 0, plan.width, plan.height);
  bitmap.close();
  // WebP keeps transparency; browsers that cannot encode it hand back PNG, so fall back to JPEG.
  for (const [type, quality] of [
    ['image/webp', 0.86],
    ['image/jpeg', 0.86],
    ['image/jpeg', 0.7],
  ] as const) {
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, quality));
    if (blob && blob.type === type && blob.size <= MAX_BACKGROUND_FILE_BYTES) return blob;
  }
  throw new Error('图片压缩后仍超过 5 MB');
}

export function listBackgrounds(): Promise<BackgroundLibrary> {
  return apiRaw<BackgroundLibrary>('/appearance/backgrounds');
}

export async function uploadBackground(file: File): Promise<BackgroundAsset> {
  const body = await prepareBackgroundFile(file);
  return apiRaw<BackgroundAsset>(
    `/appearance/backgrounds?filename=${encodeURIComponent(file.name.slice(0, 255))}`,
    { method: 'POST', headers: { 'Content-Type': body.type }, body },
  );
}

export function deleteBackground(id: string): Promise<void> {
  return apiRaw<void>(`/appearance/backgrounds/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** The settings as they are now, or `null` once the dialog showing them is gone. */
export type LiveTheme = () => { theme: ThemeSpec; onChange: (next: ThemeSpec) => void } | null;

/** Upload a picture and, if the settings are still open, select it in their current state. */
export async function addWallpaper(file: File, live: LiveTheme): Promise<BackgroundAsset> {
  const item = await uploadBackground(file);
  markBackgroundImagePresent(item.id);
  const now = live();
  now?.onChange({ ...now.theme, backgroundMode: 'image', backgroundImageId: item.id });
  return item;
}

/** Delete a wallpaper; it is never shown again on this page, whatever spec asks for it. */
export async function removeWallpaper(id: string, live: LiveTheme): Promise<void> {
  await deleteBackground(id);
  markBackgroundImageMissing(id);
  const now = live();
  if (now?.theme.backgroundImageId === id) now.onChange({ ...now.theme, backgroundImageId: null });
}

/** A selected wallpaper the library no longer lists was deleted elsewhere: drop it everywhere. */
export function reconcileWallpapers(library: Pick<BackgroundLibrary, 'items'>, live: LiveTheme) {
  const now = live();
  const id = now?.theme.backgroundImageId;
  if (!now || !id || library.items.some((item) => item.id === id)) return;
  markBackgroundImageMissing(id);
  // A new object, so the dialog re-applies the draft and the page drops the wallpaper now.
  if (now.theme.backgroundMode === 'image') now.onChange({ ...now.theme });
}
