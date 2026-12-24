/**
 * Where things are on a canvas and how the camera sees them. Knows nothing of what is drawn: a card
 * is a box, whoever draws it says how large.
 */

export type CanvasPortSide = 'top' | 'right' | 'bottom' | 'left';
export type CanvasViewport = { panX: number; panY: number; zoom: number };
export type CanvasBox = { x: number; y: number; width: number; height: number };
export type CanvasPoint = {
  x: number;
  y: number;
};

export const CANVAS_MIN_ZOOM = 0.15;
export const CANVAS_MAX_ZOOM = 3;
export const CANVAS_COORD_LIMIT = 50000;
export const CANVAS_PAN_LIMIT = 100000;

export const CANVAS_PORT_SIDES: readonly CanvasPortSide[] = [
  'top',
  'right',
  'bottom',
  'left',
] as const;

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

export function screenToWorld(screenPoint: CanvasPoint, viewport: CanvasViewport): CanvasPoint {
  const zoom = clampCanvasZoom(viewport.zoom);
  const panX = Number.isFinite(viewport.panX) ? viewport.panX : 0;
  const panY = Number.isFinite(viewport.panY) ? viewport.panY : 0;
  return {
    x: (screenPoint.x - panX) / zoom,
    y: (screenPoint.y - panY) / zoom,
  };
}

export function worldToScreen(worldPoint: CanvasPoint, viewport: CanvasViewport): CanvasPoint {
  const zoom = clampCanvasZoom(viewport.zoom);
  const panX = Number.isFinite(viewport.panX) ? viewport.panX : 0;
  const panY = Number.isFinite(viewport.panY) ? viewport.panY : 0;
  return {
    x: worldPoint.x * zoom + panX,
    y: worldPoint.y * zoom + panY,
  };
}

export function zoomAtScreenPoint(
  viewport: CanvasViewport,
  nextZoom: number,
  cursorScreenPoint: CanvasPoint,
): CanvasViewport {
  const clampedZoom = clampCanvasZoom(nextZoom);
  const world = screenToWorld(cursorScreenPoint, viewport);
  return {
    panX: clampCanvasPan(cursorScreenPoint.x - world.x * clampedZoom),
    panY: clampCanvasPan(cursorScreenPoint.y - world.y * clampedZoom),
    zoom: clampedZoom,
  };
}

export function fitCanvasBounds(
  boxes: readonly CanvasBox[],
  containerWidth: number,
  containerHeight: number,
  padding = 56,
  /** No closer than this. */
  maxZoom = 1.2,
): CanvasViewport {
  const cw = Math.max(
    1,
    Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : 800,
  );
  const ch = Math.max(
    1,
    Number.isFinite(containerHeight) && containerHeight > 0 ? containerHeight : 600,
  );
  if (!boxes.length) {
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

  for (const box of boxes) {
    const { width, height } = box;
    const nx = clampCanvasCoord(box.x);
    const ny = clampCanvasCoord(box.y);
    if (nx < minX) minX = nx;
    if (ny < minY) minY = ny;
    if (nx + width > maxX) maxX = nx + width;
    if (ny + height > maxY) maxY = ny + height;
  }

  const boundsW = Math.max(1, maxX - minX);
  const boundsH = Math.max(1, maxY - minY);
  const availW = Math.max(80, cw - padding * 2);
  const availH = Math.max(80, ch - padding * 2);
  const zoom = clampCanvasZoom(Math.min(availW / boundsW, availH / boundsH, maxZoom));
  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;

  return {
    panX: clampCanvasPan(cw / 2 - centerX * zoom),
    panY: clampCanvasPan(ch / 2 - centerY * zoom),
    zoom: Math.round(zoom * 1000) / 1000,
  };
}

export function boxPortPoint(box: CanvasBox, side: CanvasPortSide): CanvasPoint {
  const { width, height } = box;
  if (side === 'top') return { x: box.x + width / 2, y: box.y };
  if (side === 'bottom') return { x: box.x + width / 2, y: box.y + height };
  if (side === 'left') return { x: box.x, y: box.y + height / 2 };
  return { x: box.x + width, y: box.y + height / 2 };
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
