import { updateHighlight } from './highlight-editor-state.ts';
import type { MachineTextSource } from './machine-text-selection.ts';

/** PDF user-space coordinates are retained; screen pixels never enter storage. */
export type PdfRect = [number, number, number, number];
export type PdfPosition = {
  pageIndex: number;
  rects?: PdfRect[];
  nextPageRects?: PdfRect[];
  additionalPages?: { pageIndex: number; rects: PdfRect[] }[];
};
export type NativeAnnotation = {
  id: string;
  type: string;
  text?: string;
  comment?: string;
  color: string;
  sortIndex: string;
  position: PdfPosition;
  [key: string]: unknown;
};
export type PdfEntity = {
  annotation_id: string;
  annotator_id: string;
  target_id: string;
  derived_from: string | null;
  decision: 'active' | 'excluded';
  label: string | null;
  notes: string;
  question: string;
  resolution: string;
  status: 'draft' | 'reviewed';
  reviewer: string;
};
export type AnnotationDocument = {
  schema_version: 'pdf-1.1';
  source_sha256: string;
  configuration: {
    annotators: {
      id: string;
      name: string;
      kind: 'human' | 'model' | 'import';
      model_version?: string;
    }[];
    current_annotator: string;
    system: 'entity';
  };
  annotations: NativeAnnotation[];
  entities: PdfEntity[];
};
export type AnnotationSnapshot = { document: AnnotationDocument; revision: string };
export type AnnotationDraft = {
  base: AnnotationSnapshot;
  document: AnnotationDocument;
  /** Highlights kept from 译 (留) not yet saved as such: kept with the draft across a reload. */
  glossIds?: string[];
};
export type SelectionExcerpt = {
  text: string;
  position: PdfPosition;
  xuntu_text_source?: MachineTextSource;
};
export type ViewportTransform = {
  width: number;
  height: number;
  convertToPdfPoint: (x: number, y: number) => number[];
  convertToViewportRectangle: (rect: number[]) => number[];
};
type ClientRect = {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
};

export function mergePdfLineRects(rects: PdfRect[], maxGapRatio = 0.08): PdfRect[] {
  if (rects.length <= 1) return rects;
  const merged: PdfRect[] = [];
  for (const rect of rects) {
    const prev = merged.at(-1);
    if (!prev) {
      merged.push([...rect]);
      continue;
    }
    const prevH = prev[3] - prev[1];
    const curH = rect[3] - rect[1];
    const minH = Math.min(prevH, curH);
    const maxH = Math.max(prevH, curH);
    const overlapY = Math.min(prev[3], rect[3]) - Math.max(prev[1], rect[1]);
    const gapX = Math.max(prev[0], rect[0]) - Math.min(prev[2], rect[2]);
    if (
      minH > 0 &&
      overlapY >= minH * 0.65 &&
      maxH - minH <= maxH * 0.35 &&
      gapX <= minH * maxGapRatio
    ) {
      prev[0] = Math.min(prev[0], rect[0]);
      prev[1] = Math.min(prev[1], rect[1]);
      prev[2] = Math.max(prev[2], rect[2]);
      prev[3] = Math.max(prev[3], rect[3]);
    } else {
      merged.push([...rect]);
    }
  }
  return merged;
}

export function coalesceDisplayRects(rects: PdfRect[]): PdfRect[] {
  return mergePdfLineRects(rects, 0.6);
}

export function selectionPdfRects(
  rectangles: ClientRect[],
  bounds: ClientRect,
  viewport: ViewportTransform,
): PdfRect[] {
  if (bounds.width <= 0 || bounds.height <= 0) return [];
  const unique = new Map<string, PdfRect>();
  for (const rect of rectangles) {
    const left = Math.max(rect.left, bounds.left);
    const top = Math.max(rect.top, bounds.top);
    const right = Math.min(rect.right, bounds.right);
    const bottom = Math.min(rect.bottom, bounds.bottom);
    if (right - left < 0.5 || bottom - top < 0.5) continue;
    const first = viewport.convertToPdfPoint(
      ((left - bounds.left) * viewport.width) / bounds.width,
      ((top - bounds.top) * viewport.height) / bounds.height,
    );
    const last = viewport.convertToPdfPoint(
      ((right - bounds.left) * viewport.width) / bounds.width,
      ((bottom - bounds.top) * viewport.height) / bounds.height,
    );
    const pdf: PdfRect = [
      Math.min(first[0], last[0]),
      Math.min(first[1], last[1]),
      Math.max(first[0], last[0]),
      Math.max(first[1], last[1]),
    ];
    if (pdf.every(Number.isFinite)) unique.set(pdf.map((value) => value.toFixed(3)).join(','), pdf);
  }
  return mergePdfLineRects([...unique.values()]);
}

export function viewportRect(rect: PdfRect, viewport: ViewportTransform) {
  const [x1, y1, x2, y2] = viewport.convertToViewportRectangle(rect);
  return {
    left: Math.min(x1, x2),
    top: Math.min(y1, y2),
    width: Math.abs(x2 - x1),
    height: Math.abs(y2 - y1),
  };
}

export function addHighlight(
  document: AnnotationDocument,
  excerpt: SelectionExcerpt,
  id: string,
  createdAt: string,
): AnnotationDocument {
  if (!excerpt.text.trim() || !excerpt.position.rects?.length)
    throw new Error('请选择当前 PDF 页中的文字。');
  const annotator = document.configuration.annotators.find(
    (item) => item.id === document.configuration.current_annotator,
  );
  if (annotator?.kind !== 'human') throw new Error('当前操作者必须是人工标注员。');
  if (
    'xuntu_text_source' in excerpt &&
    (!excerpt.xuntu_text_source ||
      excerpt.xuntu_text_source.source_sha256 !== document.source_sha256)
  )
    throw new Error('机器文字与当前 PDF 身份不同，不能保存。');
  const annotation: NativeAnnotation = {
    id,
    type: 'highlight',
    text: excerpt.text,
    comment: '',
    color: '#ffd400',
    position: structuredClone(excerpt.position),
    ...(excerpt.xuntu_text_source
      ? { xuntu_text_source: structuredClone(excerpt.xuntu_text_source) }
      : {}),
    pageLabel: String(excerpt.position.pageIndex + 1),
    sortIndex: `${String(excerpt.position.pageIndex).padStart(5, '0')}|${createdAt}|${id}`,
    dateCreated: createdAt,
    dateModified: createdAt,
    tags: [],
  };
  const entity: PdfEntity = {
    annotation_id: id,
    annotator_id: annotator.id,
    target_id: id,
    derived_from: null,
    decision: 'active',
    label: null,
    notes: '',
    question: '',
    resolution: '',
    status: 'draft',
    reviewer: '',
  };
  return {
    ...document,
    annotations: [...document.annotations, annotation],
    entities: [...document.entities, entity],
  };
}

/** Prepare every part before publishing a single document revision. No input is mutated. */
export function addHighlights(
  document: AnnotationDocument,
  excerpts: SelectionExcerpt[],
  ids: string[],
  createdAt: string,
  color: string,
): AnnotationDocument {
  if (
    !excerpts.length ||
    ids.length !== excerpts.length ||
    new Set(ids).size !== ids.length ||
    ids.some((id) => !id || document.annotations.some((annotation) => annotation.id === id))
  )
    throw new Error('选区或标注编号无效；没有保存任何标注。');
  return excerpts.reduce((next, excerpt, index) => {
    const added = addHighlight(next, excerpt, ids[index], createdAt);
    return updateHighlight(added, ids[index], { color }, createdAt);
  }, document);
}

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(stableJson).join(',') + ']';
  if (value && typeof value === 'object')
    return (
      '{' +
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, child]) => JSON.stringify(key) + ':' + stableJson(child))
        .join(',') +
      '}'
    );
  return JSON.stringify(value) ?? 'undefined';
}

export function sameDocument(first: AnnotationDocument, second: AnnotationDocument): boolean {
  return stableJson(first) === stableJson(second);
}

export function annotationDraftNeedsProtection(
  current: AnnotationDraft | null,
  storageFailed: boolean,
  downloaded: AnnotationDraft | null,
): boolean {
  if (!current || !storageFailed || sameDocument(current.base.document, current.document))
    return false;
  return (
    !downloaded ||
    downloaded.base.revision !== current.base.revision ||
    !sameDocument(downloaded.base.document, current.base.document) ||
    !sameDocument(downloaded.document, current.document)
  );
}

type AnnotationPair = { annotation: NativeAnnotation; entity?: PdfEntity };
function annotationPairs(document: AnnotationDocument): Map<string, AnnotationPair> {
  const entities = new Map(document.entities.map((entity) => [entity.annotation_id, entity]));
  return new Map(
    document.annotations.map((annotation) => [
      annotation.id,
      { annotation, entity: entities.get(annotation.id) },
    ]),
  );
}

/** Merge each native annotation together with its entity record, including deletions. */
export function mergeAnnotationDraft(
  base: AnnotationDocument,
  local: AnnotationDocument,
  current: AnnotationDocument,
  choices: Record<string, 'local' | 'current'> = {},
) {
  if (new Set([base.source_sha256, local.source_sha256, current.source_sha256]).size !== 1) {
    throw new Error('PDF 版本不同，不能合并标注。请下载草稿并核对原始文件。');
  }
  const originals = annotationPairs(base),
    edits = annotationPairs(local),
    latest = annotationPairs(current);
  const merged: AnnotationPair[] = [];
  const conflicts: { id: string; local?: AnnotationPair; current?: AnnotationPair }[] = [];
  for (const id of new Set([...originals.keys(), ...edits.keys(), ...latest.keys()])) {
    const before = originals.get(id),
      draft = edits.get(id),
      saved = latest.get(id);
    const localChanged = stableJson(before) !== stableJson(draft);
    const currentChanged = stableJson(before) !== stableJson(saved);
    if (localChanged && currentChanged && stableJson(draft) !== stableJson(saved) && !choices[id]) {
      conflicts.push({ id, local: draft, current: saved });
    }
    const chosen = localChanged && choices[id] !== 'current' ? draft : saved;
    if (chosen) merged.push(chosen);
  }
  return {
    document: {
      ...current,
      annotations: merged.map((item) => item.annotation),
      entities: merged.flatMap((item) => (item.entity ? [item.entity] : [])),
    },
    conflicts,
  };
}

export function readAnnotationDraft(
  storage: Pick<Storage, 'getItem'>,
  key: string,
  sourceSha256: string,
): AnnotationDraft | null {
  try {
    const value = JSON.parse(storage.getItem(key) || 'null') as AnnotationDraft | null;
    if (!value || typeof value.base?.revision !== 'string') return null;
    for (const document of [value.base.document, value.document]) {
      if (
        document?.schema_version !== 'pdf-1.1' ||
        document.source_sha256 !== sourceSha256 ||
        !Array.isArray(document.annotations) ||
        !Array.isArray(document.entities) ||
        !document.configuration
      )
        return null;
    }
    return value;
  } catch {
    return null;
  }
}

/** The 留 highlights a recovered draft still has to mark: only ones the draft really holds. */
export function draftGlossIds(draft: AnnotationDraft): string[] {
  const held = new Set(draft.document.annotations.map((item) => item.id));
  return Array.isArray(draft.glossIds)
    ? draft.glossIds.filter((id) => typeof id === 'string' && held.has(id))
    : [];
}

/** A passage as it was when it was cited; its annotation may have changed or gone since. */
export type FixedAnchor = {
  id?: string;
  native_annotation_id?: string;
  source_sha256?: string;
  type?: string;
  text?: string;
  position?: {
    pageIndex?: number;
    rects?: number[][];
    nextPageRects?: number[][];
    additionalPages?: { pageIndex: number; rects: number[][] }[];
  };
};
