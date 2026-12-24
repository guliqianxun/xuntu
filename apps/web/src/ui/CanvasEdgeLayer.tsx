import { memo, useId, useRef, type ReactNode } from 'react';
import { edgeRoute, previewRoute, type BoardEdge } from './canvas-board';
import { boxPortPoint, CANVAS_PORT_SIDES, type CanvasBox } from './canvas-geometry';
import type { CanvasBoard } from './useCanvasBoard';

type EdgeLayerProps<E extends BoardEdge> = {
  board: CanvasBoard;
  edges: readonly E[];
  /** Where a card is drawn now (dragged cards included); edges to unknown cards are skipped. */
  boxOf: (id: string) => CanvasBox | undefined;
  /** What sits on the middle of an edge; the board places it and keeps presses off the pan. */
  renderLabel: (edge: E, selected: boolean) => ReactNode;
};

/**
 * The edges of a board, drawn inside its world layer: arrowed curves between card ports, a wide
 * invisible stroke to click them by, a label slot on each middle, and the dashed edge being drawn.
 */
export function CanvasEdgeLayer<E extends BoardEdge>({
  board,
  edges,
  boxOf,
  renderLabel,
}: EdgeLayerProps<E>) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const arrowMarkerId = `canvas-arrow-${uid}`;
  const arrowSelectedMarkerId = `canvas-arrow-sel-${uid}`;
  // A curve is worked out again only when a box at one of its ends is a new object, so a board
  // that keeps its boxes while one card is dragged redraws only the lines of that card.
  const cache = useRef(new Map<string, Routed>());
  const seen = new Map<string, Routed>();
  const routed = edges.flatMap((edge) => {
    const from = boxOf(edge.fromNode);
    const to = boxOf(edge.toNode);
    if (!from || !to) return [];
    const kept = cache.current.get(edge.id);
    const route =
      kept &&
      kept.from === from &&
      kept.to === to &&
      kept.fromSide === edge.fromSide &&
      kept.toSide === edge.toSide
        ? kept.route
        : edgeRoute(from, to, edge.fromSide, edge.toSide);
    seen.set(edge.id, { from, to, fromSide: edge.fromSide, toSide: edge.toSide, route });
    return [{ edge, route }];
  });
  cache.current = seen;
  const selectRef = useRef(board.selectEdge);
  selectRef.current = board.selectEdge;
  const { drag } = board;
  const drawing = drag?.kind === 'connect' ? drag : null;
  const drawingFrom = drawing ? boxOf(drawing.fromNodeId) : undefined;

  return (
    <>
      <svg className="object-canvas-edges" aria-label="卡片之间的连线">
        <defs>
          <marker
            id={arrowMarkerId}
            markerWidth="9"
            markerHeight="9"
            refX="7.5"
            refY="4.5"
            orient="auto"
          >
            <path d="M 0 0.8 L 8.2 4.5 L 0 8.2 Z" style={{ fill: 'var(--accent)' }} />
          </marker>
          <marker
            id={arrowSelectedMarkerId}
            markerWidth="9"
            markerHeight="9"
            refX="7.5"
            refY="4.5"
            orient="auto"
          >
            <path d="M 0 0.8 L 8.2 4.5 L 0 8.2 Z" style={{ fill: 'var(--brand-spark)' }} />
          </marker>
        </defs>

        {routed.map(({ edge, route }) => (
          <EdgeCurve
            key={edge.id}
            id={edge.id}
            path={route.path}
            selected={board.selectedEdgeId === edge.id}
            marker={board.selectedEdgeId === edge.id ? arrowSelectedMarkerId : arrowMarkerId}
            selectRef={selectRef}
          />
        ))}

        {drawing && drawingFrom && (
          <path
            d={previewRoute(
              drawingFrom,
              drawing.fromSide,
              (drawing.hoverNodeId && boxOf(drawing.hoverNodeId)) || null,
              drawing.cursorWorld,
            )}
            fill="none"
            style={{ stroke: 'var(--accent)' }}
            strokeWidth={2}
            strokeDasharray="6 4"
            markerEnd={`url(#${arrowMarkerId})`}
          />
        )}
      </svg>

      {routed.map(({ edge, route }) => (
        <div
          key={`pill-${edge.id}`}
          className="object-canvas-edge-pill-wrap"
          style={{ left: route.midX, top: route.midY }}
          onPointerDown={(e) => e.stopPropagation()}
        >
          {renderLabel(edge, board.selectedEdgeId === edge.id)}
        </div>
      ))}
    </>
  );
}

type Routed = {
  from: CanvasBox;
  to: CanvasBox;
  fromSide?: string;
  toSide?: string;
  route: ReturnType<typeof edgeRoute>;
};

/** One line and the wide invisible stroke it is clicked by; drawn again only when it changes. */
const EdgeCurve = memo(function EdgeCurve({
  id,
  path,
  selected,
  marker,
  selectRef,
}: {
  id: string;
  path: string;
  selected: boolean;
  marker: string;
  selectRef: { current: (id: string) => void };
}) {
  return (
    <g>
      <path
        d={path}
        fill="none"
        style={{ stroke: selected ? 'var(--brand-spark)' : 'var(--accent)' }}
        strokeWidth={selected ? 2.6 : 1.9}
        markerEnd={`url(#${marker})`}
      />
      <path
        d={path}
        fill="none"
        stroke="transparent"
        strokeWidth={16}
        className="object-canvas-edge-hit"
        onClick={(event) => {
          event.stopPropagation();
          selectRef.current(id);
        }}
      />
    </g>
  );
});

/** The four dots on a card's sides that edges are dragged out of. Hidden on a read-only board. */
export function CanvasPorts({
  board,
  cardId,
  box,
  title,
}: {
  /** Only these two: a card drawn by a memoised component can hand in a stable pair. */
  board: Pick<CanvasBoard, 'disabled' | 'startConnect'>;
  cardId: string;
  box: CanvasBox;
  title: string;
}) {
  if (board.disabled) return null;
  return CANVAS_PORT_SIDES.map((side) => (
    <button
      key={side}
      type="button"
      aria-label={`从${side}端口拖出连线`}
      title={title}
      className={`object-canvas-port side-${side}`}
      onPointerDown={(event) => board.startConnect(event, cardId, side, boxPortPoint(box, side))}
    />
  ));
}

/** The corner a card is resized by. Hidden on a read-only board. */
export function CanvasResizeHandle({
  board,
  cardId,
  size,
}: {
  board: Pick<CanvasBoard, 'disabled' | 'startResize'>;
  cardId: string;
  size: { width: number; height: number };
}) {
  if (board.disabled) return null;
  return (
    <div
      className="object-canvas-resize-handle"
      title="拖拽调整卡片尺寸"
      onPointerDown={(event) => board.startResize(event, cardId, size)}
    />
  );
}
