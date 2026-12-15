import {
  isValidCanvasImageSrc,
  sourceFromAnnotation,
  type CanvasPortSide,
  type ObjectCanvasColor,
  type ObjectCanvasEdge,
  type ObjectCanvasEdgeKind,
  type ObjectCanvasNode,
  type ObjectCanvasNodeKind,
  type ObjectCanvasState,
  type ObjectCanvasViewport,
  type ReadingSource,
} from './reading-guide.ts';
import type { DocumentMaterialItem } from '../reader/document-materials.ts';
import type { NativeAnnotation } from '../reader/paper-reader-state.ts';

export type {
  CanvasPortSide,
  ObjectCanvasColor,
  ObjectCanvasEdge,
  ObjectCanvasEdgeKind,
  ObjectCanvasNode,
  ObjectCanvasNodeKind,
  ObjectCanvasState,
  ObjectCanvasViewport,
};

export type CanvasPoint = {
  x: number;
  y: number;
};

export type StreamHighlightItem = {
  id: string;
  color: string;
  quote: string;
  comment: string;
  page: number;
  locationLabel: string;
  source: ReadingSource;
  rawAnnotation?: NativeAnnotation;
};

export const CANVAS_MIN_ZOOM = 0.15;
export const CANVAS_MAX_ZOOM = 3;
export const CANVAS_COORD_LIMIT = 50000;
export const CANVAS_PAN_LIMIT = 100000;
export const CANVAS_MAX_NODES = 1000;
export const CANVAS_MAX_EDGES = 2000;

export const OBJECT_CANVAS_EDGE_ORDER: readonly ObjectCanvasEdgeKind[] = [
  'supports',
  'illustrates',
  'limits',
  'compares',
  'questions',
  'leads_to',
] as const;

export const OBJECT_CANVAS_EDGE_LABELS: Record<ObjectCanvasEdgeKind, string> = {
  supports: '支撑',
  illustrates: '解释',
  limits: '限定',
  compares: '对比',
  questions: '质疑',
  leads_to: '推演',
};

export const OBJECT_CANVAS_COLORS: readonly ObjectCanvasColor[] = [
  'teal',
  'amber',
  'rose',
  'slate',
  'violet',
] as const;

export const OBJECT_CANVAS_COLOR_LABELS: Record<ObjectCanvasColor, string> = {
  teal: '青绿',
  amber: '琥珀',
  rose: '珊瑚',
  slate: '岩灰',
  violet: '靛紫',
};

export const CANVAS_PORT_SIDES: readonly CanvasPortSide[] = [
  'top',
  'right',
  'bottom',
  'left',
] as const;

export function emptyObjectCanvas(): ObjectCanvasState {
  return {
    version: 1,
    viewport: { panX: 48, panY: 48, zoom: 1 },
    nodes: [],
    edges: [],
  };
}

export function clampCanvasZoom(zoom: number): number {
  if (!Number.isFinite(zoom)) return 1;
  return Math.min(CANVAS_MAX_ZOOM, Math.max(CANVAS_MIN_ZOOM, zoom));
}

export function clampCanvasCoord(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(CANVAS_COORD_LIMIT, Math.max(-CANVAS_COORD_LIMIT, value));
}

export function clampCanvasPan(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(CANVAS_PAN_LIMIT, Math.max(-CANVAS_PAN_LIMIT, value));
}

function clampDimension(value: number | undefined, min: number, max: number): number | undefined {
  if (value === undefined || !Number.isFinite(value)) return undefined;
  return Math.min(max, Math.max(min, Math.round(value * 100) / 100));
}

export function sanitizeCanvasImageSrc(src: string | undefined): string | undefined {
  if (src === undefined) return undefined;
  if (isValidCanvasImageSrc(src)) return src;
  return undefined;
}

export function defaultNodeDimensions(
  node: Pick<ObjectCanvasNode, 'kind' | 'width' | 'height' | 'materialKind' | 'imageSrc'>,
): { width: number; height: number } {
  const defaultWidth = node.kind === 'group' ? 520 : node.kind === 'material' ? 300 : 272;
  const defaultHeight =
    node.kind === 'group' ? 360 : node.kind === 'material' ? (node.imageSrc ? 240 : 176) : 168;
  return {
    width: clampDimension(node.width, 120, 2400) ?? defaultWidth,
    height: clampDimension(node.height, 60, 2400) ?? defaultHeight,
  };
}

export function screenToWorld(
  screenPoint: CanvasPoint,
  viewport: ObjectCanvasViewport,
): CanvasPoint {
  const zoom = clampCanvasZoom(viewport.zoom);
  const panX = Number.isFinite(viewport.panX) ? viewport.panX : 0;
  const panY = Number.isFinite(viewport.panY) ? viewport.panY : 0;
  return {
    x: (screenPoint.x - panX) / zoom,
    y: (screenPoint.y - panY) / zoom,
  };
}

export function worldToScreen(
  worldPoint: CanvasPoint,
  viewport: ObjectCanvasViewport,
): CanvasPoint {
  const zoom = clampCanvasZoom(viewport.zoom);
  const panX = Number.isFinite(viewport.panX) ? viewport.panX : 0;
  const panY = Number.isFinite(viewport.panY) ? viewport.panY : 0;
  return {
    x: worldPoint.x * zoom + panX,
    y: worldPoint.y * zoom + panY,
  };
}

export function zoomAtScreenPoint(
  viewport: ObjectCanvasViewport,
  nextZoom: number,
  cursorScreenPoint: CanvasPoint,
): ObjectCanvasViewport {
  const clampedZoom = clampCanvasZoom(nextZoom);
  const world = screenToWorld(cursorScreenPoint, viewport);
  return {
    panX: clampCanvasPan(cursorScreenPoint.x - world.x * clampedZoom),
    panY: clampCanvasPan(cursorScreenPoint.y - world.y * clampedZoom),
    zoom: clampedZoom,
  };
}

export function fitCanvasBounds(
  nodes: readonly ObjectCanvasNode[],
  containerWidth: number,
  containerHeight: number,
  padding = 56,
): ObjectCanvasViewport {
  const cw = Math.max(
    1,
    Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : 800,
  );
  const ch = Math.max(
    1,
    Number.isFinite(containerHeight) && containerHeight > 0 ? containerHeight : 600,
  );
  if (!nodes.length) {
    return {
      panX: clampCanvasPan(Math.round(cw * 0.08)),
      panY: clampCanvasPan(Math.round(ch * 0.08)),
      zoom: 1,
    };
  }

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;

  for (const node of nodes) {
    const { width, height } = defaultNodeDimensions(node);
    const nx = clampCanvasCoord(node.x);
    const ny = clampCanvasCoord(node.y);
    if (nx < minX) minX = nx;
    if (ny < minY) minY = ny;
    if (nx + width > maxX) maxX = nx + width;
    if (ny + height > maxY) maxY = ny + height;
  }

  const boundsW = Math.max(1, maxX - minX);
  const boundsH = Math.max(1, maxY - minY);
  const availW = Math.max(80, cw - padding * 2);
  const availH = Math.max(80, ch - padding * 2);
  const zoom = clampCanvasZoom(Math.min(availW / boundsW, availH / boundsH, 1.2));
  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;

  return {
    panX: clampCanvasPan(cw / 2 - centerX * zoom),
    panY: clampCanvasPan(ch / 2 - centerY * zoom),
    zoom: Math.round(zoom * 1000) / 1000,
  };
}

function formatTablePreviewMarkdown(
  preview: NonNullable<DocumentMaterialItem['tablePreview']>,
): string {
  const headers = preview.headers.length
    ? preview.headers
    : (preview.rows[0] || []).map((_, idx) => `列 ${idx + 1}`);
  if (!headers.length) return '';
  const escapeCell = (cell: string) => cell.replace(/\|/g, '\\|').replace(/\s+/g, ' ').trim();
  const lines = [
    `| ${headers.map(escapeCell).join(' | ')} |`,
    `| ${headers.map(() => '---').join(' | ')} |`,
    ...preview.rows
      .slice(0, 4)
      .map((row) => `| ${headers.map((_, i) => escapeCell(row[i] || '')).join(' | ')} |`),
  ];
  return lines.join('\n');
}

export function nodeFromMaterial(
  item: DocumentMaterialItem,
  position: CanvasPoint,
): ObjectCanvasNode {
  const safeImageSrc = sanitizeCanvasImageSrc(item.imageSrc);
  const label = (item.label || '').trim();
  const rawTitle = (item.title || '').trim();
  const title =
    label && rawTitle && !rawTitle.startsWith(label) && rawTitle !== label
      ? `${label}：${rawTitle}`
      : label || rawTitle || '图表公式素材';
  const color: ObjectCanvasColor =
    item.kind === 'figure' ? 'teal' : item.kind === 'table' ? 'amber' : 'violet';
  const markdown =
    !safeImageSrc && item.kind === 'table' && item.tablePreview
      ? formatTablePreviewMarkdown(item.tablePreview)
      : '';
  const height = safeImageSrc ? 240 : item.kind === 'equation' ? 176 : 196;

  return {
    id: crypto.randomUUID(),
    kind: 'material',
    x: clampCanvasCoord(position.x),
    y: clampCanvasCoord(position.y),
    width: 300,
    height,
    title,
    markdown,
    color,
    materialId: item.id,
    materialKind: item.kind,
    ...(safeImageSrc !== undefined ? { imageSrc: safeImageSrc } : {}),
    ...(item.tex !== undefined ? { tex: item.tex } : {}),
    ...(item.source ? { source: structuredClone(item.source) } : {}),
  };
}

function mapHighlightHexToCanvasColor(hex: string | undefined): ObjectCanvasColor {
  const clean = (hex || '').trim().toLowerCase();
  if (
    clean.includes('ff6b') ||
    clean.includes('ef44') ||
    clean.includes('f43f') ||
    clean === '#ff6666'
  ) {
    return 'rose';
  }
  if (clean.includes('a855') || clean.includes('8b5c') || clean === '#a28ae5') {
    return 'violet';
  }
  if (clean.includes('10b9') || clean.includes('2fb3') || clean.includes('5fb236')) {
    return 'teal';
  }
  if (clean.includes('6474') || clean.includes('2ea8e5')) {
    return 'slate';
  }
  return 'amber';
}

export function nodeFromAnnotation(
  annotation: NativeAnnotation,
  position: CanvasPoint,
): ObjectCanvasNode {
  const source = sourceFromAnnotation(annotation);
  const comment = (annotation.comment || '').trim();
  const quote = (annotation.text || '').trim();
  const firstCommentLine = comment.split(/\r?\n/)[0]?.trim() || '';
  const title =
    firstCommentLine.slice(0, 56) ||
    (quote ? (quote.length > 40 ? `${quote.slice(0, 40)}…` : quote) : '') ||
    (annotation.type === 'image' ? `p.${source.page} 框选区域` : `p.${source.page} 原文标注`);

  const parts: string[] = [];
  if (quote) {
    parts.push(
      quote
        .split(/\r?\n/)
        .map((line) => `> ${line}`)
        .join('\n'),
    );
  }
  if (comment) {
    parts.push(comment);
  }

  return {
    id: crypto.randomUUID(),
    kind: 'note',
    x: clampCanvasCoord(position.x),
    y: clampCanvasCoord(position.y),
    width: 280,
    height: parts.length > 1 ? 200 : 168,
    title,
    markdown: parts.join('\n\n'),
    color: mapHighlightHexToCanvasColor(annotation.color),
    source,
  };
}

export function parseQuickNoteInput(
  raw: string,
  fallbackTitle = '随手笔记',
): { title: string; markdown: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { title: fallbackTitle, markdown: '' };
  }
  const lines = trimmed.split(/\r?\n/);
  const headingMatch = lines[0].match(/^#{1,4}\s+(.+)$/);
  if (headingMatch) {
    const title = headingMatch[1].trim().slice(0, 80) || fallbackTitle;
    const rest = lines.slice(1).join('\n').trim();
    return { title, markdown: rest };
  }
  const firstLine = lines[0].trim();
  const title = firstLine.length > 44 ? `${firstLine.slice(0, 44)}…` : firstLine || fallbackTitle;
  return { title, markdown: trimmed };
}

export function createCanvasNoteNode(params: {
  position: CanvasPoint;
  title?: string;
  markdown?: string;
  color?: ObjectCanvasColor;
  source?: ReadingSource;
}): ObjectCanvasNode {
  return {
    id: crypto.randomUUID(),
    kind: 'note',
    x: clampCanvasCoord(params.position.x),
    y: clampCanvasCoord(params.position.y),
    width: 272,
    height: 168,
    title: (params.title ?? '新建笔记').trim() || '新建笔记',
    markdown: params.markdown ?? '',
    color: params.color ?? 'teal',
    ...(params.source ? { source: structuredClone(params.source) } : {}),
  };
}

export function createCanvasGroupNode(params: {
  position: CanvasPoint;
  title?: string;
  color?: ObjectCanvasColor;
  width?: number;
  height?: number;
}): ObjectCanvasNode {
  return {
    id: crypto.randomUUID(),
    kind: 'group',
    x: clampCanvasCoord(params.position.x),
    y: clampCanvasCoord(params.position.y),
    width: clampDimension(params.width, 120, 2400) ?? 520,
    height: clampDimension(params.height, 60, 2400) ?? 360,
    title: (params.title ?? '新建分组').trim() || '新建分组',
    markdown: '',
    color: params.color ?? 'slate',
  };
}

function normalizeNode(node: ObjectCanvasNode): ObjectCanvasNode {
  const safeImageSrc = sanitizeCanvasImageSrc(node.imageSrc);
  const width = clampDimension(node.width, 120, 2400);
  const height = clampDimension(node.height, 60, 2400);
  const normalized: ObjectCanvasNode = {
    id: node.id,
    kind: node.kind,
    x: clampCanvasCoord(node.x),
    y: clampCanvasCoord(node.y),
    ...(width !== undefined ? { width } : {}),
    ...(height !== undefined ? { height } : {}),
    title: node.title,
    markdown: node.markdown,
    ...(node.color !== undefined ? { color: node.color } : {}),
    ...(node.materialId !== undefined ? { materialId: node.materialId } : {}),
    ...(node.materialKind !== undefined ? { materialKind: node.materialKind } : {}),
    ...(safeImageSrc !== undefined ? { imageSrc: safeImageSrc } : {}),
    ...(node.tex !== undefined ? { tex: node.tex } : {}),
    ...(node.source !== undefined ? { source: structuredClone(node.source) } : {}),
  };
  return normalized;
}

export function addCanvasNode(
  canvas: ObjectCanvasState,
  node: ObjectCanvasNode,
): ObjectCanvasState {
  const clean = normalizeNode(node);
  const existingIdx = canvas.nodes.findIndex((item) => item.id === clean.id);
  if (existingIdx >= 0) {
    return {
      ...canvas,
      version: 1,
      nodes: canvas.nodes.map((item, idx) => (idx === existingIdx ? clean : item)),
    };
  }
  if (canvas.nodes.length >= CANVAS_MAX_NODES) {
    throw new Error(`对象白板节点数量已达上限（${CANVAS_MAX_NODES}）。`);
  }
  return {
    ...canvas,
    version: 1,
    nodes: [...canvas.nodes, clean],
  };
}

export function updateCanvasNode(
  canvas: ObjectCanvasState,
  nodeId: string,
  patch: Partial<Omit<ObjectCanvasNode, 'id'>>,
): ObjectCanvasState {
  if (!canvas.nodes.some((item) => item.id === nodeId)) return canvas;
  return {
    ...canvas,
    version: 1,
    nodes: canvas.nodes.map((item) =>
      item.id === nodeId ? normalizeNode({ ...item, ...patch, id: item.id }) : item,
    ),
  };
}

export function deleteCanvasNode(canvas: ObjectCanvasState, nodeId: string): ObjectCanvasState {
  if (!canvas.nodes.some((item) => item.id === nodeId)) return canvas;
  return {
    ...canvas,
    version: 1,
    nodes: canvas.nodes.filter((item) => item.id !== nodeId),
    edges: canvas.edges.filter((edge) => edge.fromNode !== nodeId && edge.toNode !== nodeId),
  };
}

export function inferBestPortSides(
  fromNode: ObjectCanvasNode,
  toNode: ObjectCanvasNode,
): { fromSide: CanvasPortSide; toSide: CanvasPortSide } {
  const fromDim = defaultNodeDimensions(fromNode);
  const toDim = defaultNodeDimensions(toNode);
  const dx = toNode.x + toDim.width / 2 - (fromNode.x + fromDim.width / 2);
  const dy = toNode.y + toDim.height / 2 - (fromNode.y + fromDim.height / 2);
  if (Math.abs(dx) >= Math.abs(dy)) {
    return dx >= 0 ? { fromSide: 'right', toSide: 'left' } : { fromSide: 'left', toSide: 'right' };
  }
  return dy >= 0 ? { fromSide: 'bottom', toSide: 'top' } : { fromSide: 'top', toSide: 'bottom' };
}

export function connectCanvasNodes(
  canvas: ObjectCanvasState,
  params: {
    id?: string;
    fromNode: string;
    toNode: string;
    fromSide?: CanvasPortSide;
    toSide?: CanvasPortSide;
    kind?: ObjectCanvasEdgeKind;
    label?: string;
  },
): ObjectCanvasState {
  if (!params.fromNode || !params.toNode || params.fromNode === params.toNode) {
    return canvas;
  }
  const sourceNode = canvas.nodes.find((item) => item.id === params.fromNode);
  const targetNode = canvas.nodes.find((item) => item.id === params.toNode);
  if (!sourceNode || !targetNode) {
    return canvas;
  }
  const resolvedKind: ObjectCanvasEdgeKind = params.kind ?? 'supports';
  const duplicate = canvas.edges.some(
    (edge) =>
      edge.fromNode === params.fromNode &&
      edge.toNode === params.toNode &&
      edge.kind === resolvedKind,
  );
  if (duplicate) {
    return canvas;
  }
  if (canvas.edges.length >= CANVAS_MAX_EDGES) {
    throw new Error(`对象白板连线数量已达上限（${CANVAS_MAX_EDGES}）。`);
  }
  const inferred = inferBestPortSides(sourceNode, targetNode);
  const edge: ObjectCanvasEdge = {
    id: params.id || crypto.randomUUID(),
    fromNode: params.fromNode,
    toNode: params.toNode,
    fromSide: params.fromSide ?? inferred.fromSide,
    toSide: params.toSide ?? inferred.toSide,
    kind: resolvedKind,
    label: params.label ?? '',
  };
  return {
    ...canvas,
    version: 1,
    edges: [...canvas.edges, edge],
  };
}

export function nextCanvasEdgeKind(current: ObjectCanvasEdgeKind): ObjectCanvasEdgeKind {
  const idx = OBJECT_CANVAS_EDGE_ORDER.indexOf(current);
  if (idx < 0) return 'supports';
  return OBJECT_CANVAS_EDGE_ORDER[(idx + 1) % OBJECT_CANVAS_EDGE_ORDER.length];
}

export function updateCanvasEdge(
  canvas: ObjectCanvasState,
  edgeId: string,
  patch: Partial<Omit<ObjectCanvasEdge, 'id'>>,
): ObjectCanvasState {
  const existing = canvas.edges.find((item) => item.id === edgeId);
  if (!existing) return canvas;
  const nextFrom = patch.fromNode ?? existing.fromNode;
  const nextTo = patch.toNode ?? existing.toNode;
  if (nextFrom === nextTo) return canvas;
  const nodeIds = new Set(canvas.nodes.map((node) => node.id));
  if (!nodeIds.has(nextFrom) || !nodeIds.has(nextTo)) return canvas;

  return {
    ...canvas,
    version: 1,
    edges: canvas.edges.map((item) =>
      item.id === edgeId
        ? {
            ...item,
            ...patch,
            id: item.id,
            fromNode: nextFrom,
            toNode: nextTo,
          }
        : item,
    ),
  };
}

export function deleteCanvasEdge(canvas: ObjectCanvasState, edgeId: string): ObjectCanvasState {
  if (!canvas.edges.some((item) => item.id === edgeId)) return canvas;
  return {
    ...canvas,
    version: 1,
    edges: canvas.edges.filter((item) => item.id !== edgeId),
  };
}

export function nodePortPoint(node: ObjectCanvasNode, side: CanvasPortSide): CanvasPoint {
  const { width, height } = defaultNodeDimensions(node);
  if (side === 'top') return { x: node.x + width / 2, y: node.y };
  if (side === 'bottom') return { x: node.x + width / 2, y: node.y + height };
  if (side === 'left') return { x: node.x, y: node.y + height / 2 };
  return { x: node.x + width, y: node.y + height / 2 };
}

export function cubicBezierEdgePath(
  start: CanvasPoint,
  fromSide: CanvasPortSide,
  end: CanvasPoint,
  toSide: CanvasPortSide,
): { path: string; midX: number; midY: number } {
  const dist = Math.hypot(end.x - start.x, end.y - start.y);
  const offset = Math.max(44, Math.min(200, dist * 0.42));
  const controlDelta = (side: CanvasPortSide): CanvasPoint => {
    if (side === 'left') return { x: -offset, y: 0 };
    if (side === 'right') return { x: offset, y: 0 };
    if (side === 'top') return { x: 0, y: -offset };
    return { x: 0, y: offset };
  };
  const d1 = controlDelta(fromSide);
  const d2 = controlDelta(toSide);
  const c1 = { x: start.x + d1.x, y: start.y + d1.y };
  const c2 = { x: end.x + d2.x, y: end.y + d2.y };
  // Evaluate B(0.5) = 0.125*P0 + 0.375*C1 + 0.375*C2 + 0.125*P3
  const midX = 0.125 * start.x + 0.375 * c1.x + 0.375 * c2.x + 0.125 * end.x;
  const midY = 0.125 * start.y + 0.375 * c1.y + 0.375 * c2.y + 0.125 * end.y;
  const r = (v: number) => Math.round(v * 100) / 100;
  return {
    path: `M ${r(start.x)} ${r(start.y)} C ${r(c1.x)} ${r(c1.y)}, ${r(c2.x)} ${r(c2.y)}, ${r(end.x)} ${r(end.y)}`,
    midX: r(midX),
    midY: r(midY),
  };
}

const MATERIAL_KIND_ORDER: Record<string, number> = {
  figure: 0,
  table: 1,
  equation: 2,
};

export function autoLayoutCanvas(canvas: ObjectCanvasState): ObjectCanvasState {
  if (!canvas.nodes.length) return canvas;

  const pageOf = (node: ObjectCanvasNode) => node.source?.page ?? 9999;

  const groups = canvas.nodes
    .filter((node) => node.kind === 'group')
    .sort(
      (a, b) => pageOf(a) - pageOf(b) || a.title.localeCompare(b.title) || a.id.localeCompare(b.id),
    );

  const materials = canvas.nodes
    .filter((node) => node.kind === 'material')
    .sort(
      (a, b) =>
        pageOf(a) - pageOf(b) ||
        (MATERIAL_KIND_ORDER[a.materialKind || 'figure'] ?? 9) -
          (MATERIAL_KIND_ORDER[b.materialKind || 'figure'] ?? 9) ||
        a.title.localeCompare(b.title) ||
        a.id.localeCompare(b.id),
    );

  // Build affinity page for notes connected to materials so notes align near their visual evidence.
  const materialOrderMap = new Map<string, number>();
  materials.forEach((mat, idx) => materialOrderMap.set(mat.id, idx));

  const noteAffinity = (note: ObjectCanvasNode): { matRank: number; page: number } => {
    let bestMatRank = Infinity;
    for (const edge of canvas.edges) {
      if (edge.fromNode === note.id && materialOrderMap.has(edge.toNode)) {
        bestMatRank = Math.min(bestMatRank, materialOrderMap.get(edge.toNode)!);
      } else if (edge.toNode === note.id && materialOrderMap.has(edge.fromNode)) {
        bestMatRank = Math.min(bestMatRank, materialOrderMap.get(edge.fromNode)!);
      }
    }
    return { matRank: bestMatRank, page: pageOf(note) };
  };

  const notes = canvas.nodes
    .filter((node) => node.kind === 'note')
    .sort((a, b) => {
      const aa = noteAffinity(a);
      const ba = noteAffinity(b);
      return (
        aa.page - ba.page ||
        aa.matRank - ba.matRank ||
        a.title.localeCompare(b.title) ||
        a.id.localeCompare(b.id)
      );
    });

  const GAP_X = 96;
  const GAP_Y = 36;
  const NOTES_PER_COL = 6;
  const positioned = new Map<string, ObjectCanvasNode>();
  let cursorX = 0;

  if (materials.length > 0) {
    let cursorY = 0;
    let colMaxW = 0;
    for (const mat of materials) {
      const dim = defaultNodeDimensions(mat);
      positioned.set(mat.id, {
        ...mat,
        x: clampCanvasCoord(cursorX),
        y: clampCanvasCoord(cursorY),
      });
      cursorY += dim.height + GAP_Y;
      if (dim.width > colMaxW) colMaxW = dim.width;
    }
    cursorX += colMaxW + GAP_X;
  }

  for (let start = 0; start < notes.length; start += NOTES_PER_COL) {
    const chunk = notes.slice(start, start + NOTES_PER_COL);
    let cursorY = 0;
    let colMaxW = 0;
    for (const note of chunk) {
      const dim = defaultNodeDimensions(note);
      positioned.set(note.id, {
        ...note,
        x: clampCanvasCoord(cursorX),
        y: clampCanvasCoord(cursorY),
      });
      cursorY += dim.height + GAP_Y;
      if (dim.width > colMaxW) colMaxW = dim.width;
    }
    cursorX += colMaxW + GAP_X;
  }

  if (groups.length > 0) {
    let cursorY = 0;
    for (const group of groups) {
      const dim = defaultNodeDimensions(group);
      positioned.set(group.id, {
        ...group,
        x: clampCanvasCoord(cursorX),
        y: clampCanvasCoord(cursorY),
      });
      cursorY += dim.height + GAP_Y;
    }
  }

  const nextNodes = canvas.nodes.map((node) => positioned.get(node.id) ?? node);
  const byId = new Map(nextNodes.map((node) => [node.id, node]));
  const nextEdges = canvas.edges.map((edge) => {
    const src = byId.get(edge.fromNode);
    const dst = byId.get(edge.toNode);
    if (!src || !dst) return edge;
    const sides = inferBestPortSides(src, dst);
    return {
      ...edge,
      fromSide: sides.fromSide,
      toSide: sides.toSide,
    };
  });

  return {
    ...canvas,
    version: 1,
    nodes: nextNodes,
    edges: nextEdges,
  };
}

const OBSIDIAN_COLOR_MAP: Record<ObjectCanvasColor, string> = {
  rose: '1',
  amber: '2',
  teal: '4',
  slate: '5',
  violet: '6',
};

function formatObsidianNodeText(node: ObjectCanvasNode): string {
  const blocks: string[] = [];
  if (node.title.trim()) {
    const badge =
      node.kind === 'material'
        ? node.materialKind === 'table'
          ? '[表] '
          : node.materialKind === 'equation'
            ? '[公式] '
            : '[图] '
        : '';
    blocks.push(`### ${badge}${node.title.trim()}`);
  }
  if (node.tex?.trim()) {
    blocks.push(`$$\n${node.tex.trim()}\n$$`);
  }
  if (node.markdown.trim()) {
    blocks.push(node.markdown.trim());
  }
  if (node.source) {
    const loc = node.source.webAnchor
      ? `块 ${node.source.webAnchor.blockId}`
      : `p.${node.source.page}`;
    const quote = node.source.quote?.trim();
    blocks.push(
      quote && !node.markdown.includes(quote) ? `*出处：${loc}* — ${quote}` : `*出处：${loc}*`,
    );
  }
  return blocks.join('\n\n') || node.title || '';
}

export function toObsidianCanvasJson(canvas: ObjectCanvasState): string {
  const nodes = canvas.nodes.map((node) => {
    const { width, height } = defaultNodeDimensions(node);
    const base = {
      id: node.id,
      x: Math.round(node.x),
      y: Math.round(node.y),
      width: Math.round(width),
      height: Math.round(height),
      ...(node.color ? { color: OBSIDIAN_COLOR_MAP[node.color] } : {}),
    };
    if (node.kind === 'group') {
      return {
        ...base,
        type: 'group' as const,
        label: node.title || '分组',
      };
    }
    return {
      ...base,
      type: 'text' as const,
      text: formatObsidianNodeText(node),
    };
  });

  const edges = canvas.edges.map((edge) => {
    const kindLabel = OBJECT_CANVAS_EDGE_LABELS[edge.kind] || edge.kind;
    const fullLabel = edge.label.trim() ? `${kindLabel} · ${edge.label.trim()}` : kindLabel;
    return {
      id: edge.id,
      fromNode: edge.fromNode,
      ...(edge.fromSide ? { fromSide: edge.fromSide } : {}),
      toNode: edge.toNode,
      ...(edge.toSide ? { toSide: edge.toSide } : {}),
      toEnd: 'arrow' as const,
      label: fullLabel,
    };
  });

  return JSON.stringify({ nodes, edges }, null, 2);
}

export function canvasToMarkdownOutline(paperTitle: string, canvas: ObjectCanvasState): string {
  const lines: string[] = [`# ${paperTitle} · 对象白板大纲`, ''];
  if (!canvas.nodes.length) {
    lines.push('_白板暂无卡片。_');
    return lines.join('\n');
  }
  const materials = canvas.nodes.filter((n) => n.kind === 'material');
  const notes = canvas.nodes.filter((n) => n.kind === 'note');
  if (materials.length) {
    lines.push('## 图表与公式素材', '');
    for (const mat of materials) {
      const loc = mat.source ? ` (p.${mat.source.page})` : '';
      lines.push(`- **${mat.title}**${loc}`);
      if (mat.tex?.trim()) lines.push(`  - 公式：\`${mat.tex.trim()}\``);
      if (mat.markdown.trim()) lines.push(`  - 批注：${mat.markdown.trim().replace(/\n+/g, ' ')}`);
    }
    lines.push('');
  }
  if (notes.length) {
    lines.push('## 研究笔记卡片', '');
    for (const note of notes) {
      const loc = note.source ? ` (p.${note.source.page})` : '';
      lines.push(`### ${note.title}${loc}`, '');
      if (note.markdown.trim()) {
        lines.push(note.markdown.trim(), '');
      }
    }
  }
  if (canvas.edges.length) {
    const byId = new Map(canvas.nodes.map((n) => [n.id, n]));
    lines.push('## 对象关联网络', '');
    for (const edge of canvas.edges) {
      const src = byId.get(edge.fromNode)?.title || edge.fromNode;
      const dst = byId.get(edge.toNode)?.title || edge.toNode;
      const rel = OBJECT_CANVAS_EDGE_LABELS[edge.kind];
      const extra = edge.label.trim() ? `（${edge.label.trim()}）` : '';
      lines.push(`- ${src} → **${rel}**${extra} → ${dst}`);
    }
    lines.push('');
  }
  return lines.join('\n');
}
