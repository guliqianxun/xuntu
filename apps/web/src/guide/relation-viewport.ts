export const MIN_GRAPH_ZOOM = 0.15;
export const MAX_GRAPH_ZOOM = 3;
export const clampGraphZoom = (value: number) =>
  Math.min(MAX_GRAPH_ZOOM, Math.max(MIN_GRAPH_ZOOM, value));

// The scrollable stage is horizontally centred when it is smaller than the viewport.
export function graphPointAt(
  zoom: number,
  width: number,
  viewportWidth: number,
  left: number,
  top: number,
  x: number,
  y: number,
) {
  const inset = Math.max(0, (viewportWidth - width * zoom) / 2);
  return { x: (left + x - inset) / zoom, y: (top + y) / zoom };
}
export function graphScrollAt(
  point: { x: number; y: number },
  zoom: number,
  width: number,
  height: number,
  viewportWidth: number,
  viewportHeight: number,
  x: number,
  y: number,
) {
  const inset = Math.max(0, (viewportWidth - width * zoom) / 2);
  return {
    left: Math.max(
      0,
      Math.min(Math.max(0, width * zoom - viewportWidth), point.x * zoom + inset - x),
    ),
    top: Math.max(0, Math.min(Math.max(0, height * zoom - viewportHeight), point.y * zoom - y)),
  };
}
