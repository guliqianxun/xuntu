import { positionPages } from './pdf-positions.mjs';
import type { NativeAnnotation } from './paper-reader-state';

function originalPosition(annotation: NativeAnnotation): [number, number, number] {
  const first = positionPages(annotation.position)[0];
  if (!first) return [Number.POSITIVE_INFINITY, Number.POSITIVE_INFINITY, Number.POSITIVE_INFINITY];
  // PDF user-space y increases upwards. This is coordinate order, not an inferred
  // reading order for rotated pages, columns or figures. Generated sortIndex uses dates.
  const rect = [...first.rects].sort((a, b) => b[3] - a[3] || a[0] - b[0])[0];
  return [
    first.pageIndex,
    rect ? -rect[3] : Number.POSITIVE_INFINITY,
    rect?.[0] ?? Number.POSITIVE_INFINITY,
  ];
}

/** Input is the reader's already-visible set; search never widens that boundary. */
export function annotationListItems(visible: NativeAnnotation[], query = ''): NativeAnnotation[] {
  const needle = query.trim().toLowerCase();
  return visible
    .filter((item) => ['highlight', 'underline', 'image'].includes(item.type))
    .filter(
      (item) =>
        !needle ||
        (item.type !== 'image' && (item.text || '').toLowerCase().includes(needle)) ||
        (item.comment || '').toLowerCase().includes(needle),
    )
    .map((annotation) => ({ annotation, position: originalPosition(annotation) }))
    .sort((a, b) => {
      for (let i = 0; i < a.position.length; i++) {
        if (a.position[i] !== b.position[i]) return a.position[i] < b.position[i] ? -1 : 1;
      }
      return a.annotation.id < b.annotation.id ? -1 : a.annotation.id > b.annotation.id ? 1 : 0;
    })
    .map(({ annotation }) => annotation);
}
