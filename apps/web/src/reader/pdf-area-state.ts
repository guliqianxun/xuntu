import { selectionPdfRects, type PdfRect, type ViewportTransform } from './paper-reader-state.ts';

export type AreaPoint = { x: number; y: number };
export type AreaBounds = { left: number; top: number; width: number; height: number };

/** A region contains coordinates only. It never claims to extract text from an image. */
export function pdfAreaRectangle(
  start: AreaPoint,
  end: AreaPoint,
  bounds: AreaBounds,
  viewport: ViewportTransform,
): PdfRect | null {
  if (
    ![start.x, start.y, end.x, end.y, bounds.left, bounds.top, bounds.width, bounds.height].every(
      Number.isFinite,
    ) ||
    bounds.width <= 0 ||
    bounds.height <= 0
  )
    return null;
  const left = Math.max(bounds.left, Math.min(start.x, end.x));
  const top = Math.max(bounds.top, Math.min(start.y, end.y));
  const right = Math.min(bounds.left + bounds.width, Math.max(start.x, end.x));
  const bottom = Math.min(bounds.top + bounds.height, Math.max(start.y, end.y));
  if (right - left < 6 || bottom - top < 6) return null;
  return (
    selectionPdfRects(
      [{ left, top, right, bottom, width: right - left, height: bottom - top }],
      { ...bounds, right: bounds.left + bounds.width, bottom: bounds.top + bounds.height },
      viewport,
    )[0] || null
  );
}
