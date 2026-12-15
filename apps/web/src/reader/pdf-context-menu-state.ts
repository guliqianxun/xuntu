import { annotationEditPolicy } from './highlight-editor-state.ts';
import { positionPages } from './pdf-positions.mjs';
import type {
  AnnotationDocument,
  NativeAnnotation,
  PdfRect,
  SelectionExcerpt,
} from './paper-reader-state.ts';

export type RangeUpdateCandidate = {
  annotation: NativeAnnotation;
  reason: 'point' | 'selected' | 'overlap';
  label: string;
};

export type PdfContextMenuModel =
  | {
      kind: 'selection';
      point: { x: number; y: number };
      excerpts: SelectionExcerpt[];
      rangeUpdate: RangeUpdateCandidate | null;
    }
  | {
      kind: 'annotation';
      point: { x: number; y: number };
      page: number;
      annotations: NativeAnnotation[];
      activeId: string;
    };

export function rectsOverlap(first: PdfRect, second: PdfRect): boolean {
  const overlapX = Math.min(first[2], second[2]) - Math.max(first[0], second[0]);
  const overlapY = Math.min(first[3], second[3]) - Math.max(first[1], second[1]);
  return overlapX > 0.5 && overlapY > 0.5;
}

function canReplaceWithExcerpt(
  document: AnnotationDocument,
  annotation: NativeAnnotation,
  excerpt: SelectionExcerpt,
): boolean {
  if (!['highlight', 'underline'].includes(annotation.type)) return false;
  if (annotationEditPolicy(document, annotation.id).readOnlyReason) return false;
  const hadMachine = 'xuntu_text_source' in annotation;
  const hasMachine = Boolean(excerpt.xuntu_text_source);
  return hadMachine === hasMachine;
}

/**
 * Resolve which existing highlight a single-part selection can update in place:
 * 1. An editable highlight directly under the right-click cursor;
 * 2. The currently selected highlight;
 * 3. A unique editable highlight on the same page whose geometry overlaps the new selection.
 */
export function resolveRangeUpdateTarget(
  document: AnnotationDocument | null | undefined,
  visible: NativeAnnotation[],
  excerpts: SelectionExcerpt[],
  selected: NativeAnnotation | undefined,
  pointHits: NativeAnnotation[],
): RangeUpdateCandidate | null {
  if (!document || excerpts.length !== 1) return null;
  const excerpt = excerpts[0];
  if (!excerpt.text.trim() || !excerpt.position.rects?.length) return null;

  const directHit = pointHits.find((item) => canReplaceWithExcerpt(document, item, excerpt));
  if (directHit) {
    return {
      annotation: directHit,
      reason: 'point',
      label: '更新此处高亮范围',
    };
  }

  if (selected && canReplaceWithExcerpt(document, selected, excerpt)) {
    return {
      annotation: selected,
      reason: 'selected',
      label: '更新选中高亮范围',
    };
  }

  const targetPage = excerpt.position.pageIndex;
  const excerptRects = excerpt.position.rects;
  const overlapping = visible.filter((item) => {
    if (!canReplaceWithExcerpt(document, item, excerpt)) return false;
    const pagePart = positionPages(item.position).find((part) => part.pageIndex === targetPage);
    if (!pagePart) return false;
    return pagePart.rects.some((existingRect) =>
      excerptRects.some((nextRect) => rectsOverlap(existingRect as PdfRect, nextRect)),
    );
  });

  if (overlapping.length === 1) {
    return {
      annotation: overlapping[0],
      reason: 'overlap',
      label: '更新重叠高亮范围',
    };
  }
  return null;
}

export function clampContextMenuPlacement(
  point: { x: number; y: number },
  menuSize: { width: number; height: number },
  viewportSize: { width: number; height: number },
): { left: number; top: number } {
  const margin = 8;
  const maxLeft = Math.max(margin, viewportSize.width - menuSize.width - margin);
  const maxTop = Math.max(margin, viewportSize.height - menuSize.height - margin);
  return {
    left: Math.max(margin, Math.min(point.x + 12, maxLeft)),
    top: Math.max(margin, Math.min(point.y + 10, maxTop)),
  };
}
