/**
 * What a board does with cards it cannot read: find the one under a point, route an edge between
 * two of them, and step a drag (pan, move, resize, connect) from press to release. A card here is
 * an id and a box; whoever draws the board says what is on it.
 */
import {
  boxPortPoint,
  clampCanvasCoord,
  cubicBezierEdgePath,
  type CanvasBox,
  type CanvasPoint,
  type CanvasPortSide,
} from './canvas-geometry.ts';

/** A card as the board sees it. A card `behind` others (a frame) loses hit tests to them. */
export type BoardCard = CanvasBox & { id: string; behind?: boolean };

export type BoardEdge = {
  id: string;
  fromNode: string;
  toNode: string;
  fromSide?: CanvasPortSide;
  toSide?: CanvasPortSide;
};

export type CanvasDrag =
  | {
      kind: 'pan';
      pointerId: number;
      /** Pressed on a card: a pan only once the pointer is away from here. */
      pressedAt?: ClientPoint;
    }
  | {
      kind: 'move-node';
      pointerId: number;
      nodeId: string;
      startClientX: number;
      startClientY: number;
      originX: number;
      originY: number;
      moved: boolean;
      /** Counts as moved from this many screen px, not from MOVE_THRESHOLD world px. */
      slop?: number;
    }
  | {
      kind: 'resize-node';
      pointerId: number;
      nodeId: string;
      startClientX: number;
      startClientY: number;
      originW: number;
      originH: number;
    }
  | {
      kind: 'connect';
      pointerId: number;
      fromNodeId: string;
      fromSide: CanvasPortSide;
      startClientX: number;
      startClientY: number;
      cursorWorld: CanvasPoint;
      hoverNodeId: string | null;
    };

/** Where a card is shown while it is dragged, before the drop commits it. */
export type TransientPatch = {
  id: string;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
};

export type CanvasDragResult =
  | { kind: 'pan' }
  | { kind: 'move'; id: string; x: number; y: number }
  | { kind: 'resize'; id: string; width: number; height: number }
  | { kind: 'connect'; fromId: string; fromSide: CanvasPortSide; toId: string }
  | { kind: 'connect-empty'; fromId: string; fromSide: CanvasPortSide };

type ClientPoint = { clientX: number; clientY: number };

/** Below this many world px a pressed card has not moved yet. */
const MOVE_THRESHOLD = 3;
/** Below this many screen px a press anywhere on a card is a click on what is there. */
export const PRESS_SLOP = 4;
/** The same for a finger: about where browsers start to scroll by one. */
export const TOUCH_SLOP = 16;
/** Below this many screen px a dragged port was only clicked. */
const CONNECT_THRESHOLD = 14;

/** The sides two boxes face each other with; horizontal on a tie. */
export function bestPortSides(
  from: CanvasBox,
  to: CanvasBox,
): { fromSide: CanvasPortSide; toSide: CanvasPortSide } {
  const dx = to.x + to.width / 2 - (from.x + from.width / 2);
  const dy = to.y + to.height / 2 - (from.y + from.height / 2);
  if (Math.abs(dx) >= Math.abs(dy)) {
    return dx >= 0 ? { fromSide: 'right', toSide: 'left' } : { fromSide: 'left', toSide: 'right' };
  }
  return dy >= 0 ? { fromSide: 'bottom', toSide: 'top' } : { fromSide: 'top', toSide: 'bottom' };
}

const OPPOSITE: Record<CanvasPortSide, CanvasPortSide> = {
  left: 'right',
  right: 'left',
  top: 'bottom',
  bottom: 'top',
};

/** The topmost card under a world point, cards before the frames behind them. */
export function findCardAt(
  cards: readonly BoardCard[],
  world: CanvasPoint,
  excludeId?: string,
): BoardCard | null {
  const candidates = [...cards].sort((a, b) => Number(!!a.behind) - Number(!!b.behind));
  for (const card of candidates) {
    if (card.id === excludeId) continue;
    if (
      world.x >= card.x &&
      world.x <= card.x + card.width &&
      world.y >= card.y &&
      world.y <= card.y + card.height
    ) {
      return card;
    }
  }
  return null;
}

/** An edge's curve and the middle where its label sits; sides not stored face each other. */
export function edgeRoute(
  from: CanvasBox,
  to: CanvasBox,
  fromSide?: CanvasPortSide,
  toSide?: CanvasPortSide,
): { path: string; midX: number; midY: number } {
  const fallback = bestPortSides(from, to);
  const start = fromSide ?? fallback.fromSide;
  const end = toSide ?? fallback.toSide;
  return cubicBezierEdgePath(boxPortPoint(from, start), start, boxPortPoint(to, end), end);
}

/** The edge being drawn: to the card under the pointer, or to the pointer itself. */
export function previewRoute(
  from: CanvasBox,
  fromSide: CanvasPortSide,
  hover: CanvasBox | null,
  cursorWorld: CanvasPoint,
): string {
  const toSide = hover ? bestPortSides(from, hover).toSide : OPPOSITE[fromSide];
  const end = hover ? boxPortPoint(hover, toSide) : cursorWorld;
  return cubicBezierEdgePath(boxPortPoint(from, fromSide), fromSide, end, toSide).path;
}

/** One pointer move of a card drag or resize at the given zoom. */
export function canvasDragStep(
  drag: CanvasDrag,
  pointer: ClientPoint,
  zoom: number,
): { drag: CanvasDrag; patch: TransientPatch | null } {
  if (drag.kind === 'move-node') {
    const dx = (pointer.clientX - drag.startClientX) / zoom;
    const dy = (pointer.clientY - drag.startClientY) / zoom;
    const threshold = drag.slop === undefined ? MOVE_THRESHOLD : drag.slop / zoom;
    const moved = drag.moved || Math.hypot(dx, dy) > threshold;
    return {
      drag: moved === drag.moved ? drag : { ...drag, moved },
      patch: moved
        ? {
            id: drag.nodeId,
            x: clampCanvasCoord(drag.originX + dx),
            y: clampCanvasCoord(drag.originY + dy),
          }
        : null,
    };
  }
  if (drag.kind === 'resize-node') {
    const dw = (pointer.clientX - drag.startClientX) / zoom;
    const dh = (pointer.clientY - drag.startClientY) / zoom;
    return {
      drag,
      patch: {
        id: drag.nodeId,
        width: Math.min(2400, Math.max(150, Math.round(drag.originW + dw))),
        height: Math.min(2400, Math.max(80, Math.round(drag.originH + dh))),
      },
    };
  }
  return { drag, patch: null };
}

/** What a released drag commits; `dropTargetId` is the card a connection was dropped on. */
export function canvasDragResult(
  drag: CanvasDrag,
  patch: TransientPatch | null,
  pointer: ClientPoint,
  dropTargetId?: string | null,
): CanvasDragResult | null {
  if (drag.kind === 'pan') return { kind: 'pan' };
  if (drag.kind === 'move-node') {
    if (!drag.moved || patch?.id !== drag.nodeId) return null;
    if (patch.x === undefined || patch.y === undefined) return null;
    return { kind: 'move', id: drag.nodeId, x: patch.x, y: patch.y };
  }
  if (drag.kind === 'resize-node') {
    if (patch?.id !== drag.nodeId || patch.width === undefined || patch.height === undefined) {
      return null;
    }
    return { kind: 'resize', id: drag.nodeId, width: patch.width, height: patch.height };
  }
  const distance = Math.hypot(
    pointer.clientX - drag.startClientX,
    pointer.clientY - drag.startClientY,
  );
  if (distance < CONNECT_THRESHOLD) return null;
  if (dropTargetId && dropTargetId !== drag.fromNodeId) {
    return {
      kind: 'connect',
      fromId: drag.fromNodeId,
      fromSide: drag.fromSide,
      toId: dropTargetId,
    };
  }
  return { kind: 'connect-empty', fromId: drag.fromNodeId, fromSide: drag.fromSide };
}

export function withTransientPatch<T extends { id: string }>(
  items: readonly T[],
  patch: TransientPatch | null,
): readonly T[] {
  if (!patch) return items;
  return items.map((item) => (item.id === patch.id ? { ...item, ...patch } : item));
}

/**
 * Whether a press landed on the empty board, not on a card, an edge label or the controls. A card
 * is anything marked `data-canvas-node-id`, so a board need not borrow the whiteboard's class.
 */
export function boardBackground(target: { closest(selector: string): unknown }): boolean {
  return (
    !target.closest('.object-canvas-node') &&
    !target.closest('[data-canvas-node-id]') &&
    !target.closest('.object-canvas-edge-pill-wrap') &&
    !target.closest('.object-canvas-hud')
  );
}
