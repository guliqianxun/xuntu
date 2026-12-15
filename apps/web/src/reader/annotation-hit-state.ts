import { positionPages } from './pdf-positions.mjs';
import type { NativeAnnotation } from './paper-reader-state';

/** Only inspect the reader's already-visible set, in topmost-first drawing order. */
export function annotationsAtPoint(
  visible: NativeAnnotation[],
  page: number,
  x: number,
  y: number,
): NativeAnnotation[] {
  return [...visible].reverse().filter(
    (annotation) =>
      ['highlight', 'underline', 'image'].includes(annotation.type) &&
      positionPages(annotation.position)
        .find((position) => position.pageIndex === page - 1)
        ?.rects.some(([x1, y1, x2, y2]) => x >= x1 && x <= x2 && y >= y1 && y <= y2),
  );
}

export type AnnotationHits = {
  annotations: NativeAnnotation[];
  page: number;
  point: { x: number; y: number };
};

/** A save acknowledgement alone must not dismiss a still-valid hit list. */
export function annotationHitIdentity(visible: NativeAnnotation[]): string {
  return JSON.stringify(
    visible.map(({ id, type, position, text, xuntu_text_source }) => [
      id,
      type,
      position,
      text,
      xuntu_text_source,
    ]),
    (_key, value) =>
      value && typeof value === 'object' && !Array.isArray(value)
        ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
        : value,
  );
}
