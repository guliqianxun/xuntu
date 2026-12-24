import { useEffect, useRef, useState } from 'react';
import {
  boardBackground,
  canvasDragResult,
  canvasDragStep,
  findCardAt,
  PRESS_SLOP,
  TOUCH_SLOP,
  withTransientPatch,
  type BoardCard,
  type CanvasDrag,
  type TransientPatch,
} from './canvas-board';
import {
  clampCanvasZoom,
  fitCanvasBounds,
  screenToWorld,
  type CanvasPoint,
  type CanvasPortSide,
  type CanvasViewport,
} from './canvas-geometry';
import type { useCanvasCamera } from './useCanvasCamera';

type PointerLike = {
  pointerId: number;
  pointerType?: string;
  button: number;
  clientX: number;
  clientY: number;
  target: EventTarget | null;
  currentTarget: EventTarget & Element;
  preventDefault(): void;
  stopPropagation(): void;
};

type KeyLike = { key: string; target: EventTarget | null; preventDefault(): void };

export type CanvasBoardOptions = {
  camera: ReturnType<typeof useCanvasCamera>;
  /** Every card as last saved; a card being dragged is overlaid with `transient`. */
  cards: readonly BoardCard[];
  disabled: boolean;
  /**
   * The mouse moves a card from anywhere on it, not only from its header; on a disabled board a
   * press on a card pans, as one beside it does. A press that hardly moves stays a click on what is
   * there. Its buttons and fields keep their press, except a button marked `data-canvas-drag`.
   * A finger or a pen moves it by what is marked `data-canvas-handle` only, as without this: on the
   * rest it may be scrolling, or the first of two.
   */
  wholeCard?: boolean;
  /** A card whose text is being edited is not deleted by Delete / Backspace. */
  editingCardId?: string | null;
  onMoveCard: (id: string, at: { x: number; y: number }) => void;
  onResizeCard: (id: string, size: { width: number; height: number }) => void;
  /** A connection dropped on a card; `world` is where it was let go. */
  onConnect: (fromId: string, fromSide: CanvasPortSide, toId: string, world: CanvasPoint) => void;
  /** A connection dropped on empty board, at that world point. */
  onConnectToEmpty: (fromId: string, fromSide: CanvasPortSide, world: CanvasPoint) => void;
  onDeleteCard: (id: string) => void;
  onDeleteEdge: (id: string) => void;
  /** Fit-all moved the camera. */
  onCommitViewport: (viewport: CanvasViewport) => void;
  /** True from press to release of any drag, so the owner can hold back outside updates. */
  onInteractionActiveChange?: (active: boolean) => void;
};

const TYPING = ['INPUT', 'TEXTAREA', 'SELECT'];
const OWN_PRESS = 'button:not([data-canvas-drag]), input, textarea, select';

/**
 * The interaction every card board shares, on top of the camera: pan the empty board (or anywhere
 * while Space is held), drag a card, resize it, draw an edge from one of its ports, select a card
 * or an edge, delete the selection with Delete, fit everything with 0. The board says what is
 * pressed by calling `startMove` / `startResize` / `startConnect` and spreads `viewportProps` on
 * the element the camera watches; every change comes back through the callbacks.
 */
export function useCanvasBoard({
  camera,
  cards,
  disabled,
  wholeCard = false,
  editingCardId = null,
  onMoveCard,
  onResizeCard,
  onConnect,
  onConnectToEmpty,
  onDeleteCard,
  onDeleteEdge,
  onCommitViewport,
  onInteractionActiveChange,
}: CanvasBoardOptions) {
  const { elementRef, viewportRef } = camera;
  const [spaceHeld, setSpaceHeld] = useState(false);
  const [selectedCardId, setSelectedCardId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [drag, setDrag] = useState<CanvasDrag | null>(null);
  const dragRef = useRef<CanvasDrag | null>(null);
  dragRef.current = drag;
  const [transient, setTransientState] = useState<TransientPatch | null>(null);
  // Also kept here: a release in the same task as the last move must commit that move (#70).
  const transientRef = useRef<TransientPatch | null>(null);
  const setTransient = (next: TransientPatch | null) => {
    transientRef.current = next;
    setTransientState(next);
  };
  const shownCards = withTransientPatch(cards, transient);

  // Lifecycle symmetry: a board unmounted mid-drag does not leave its owner waiting. Only on
  // unmount: an owner that passes a new callback each render must not hear `false` mid-drag.
  const activeChangeRef = useRef(onInteractionActiveChange);
  activeChangeRef.current = onInteractionActiveChange;
  useEffect(() => () => activeChangeRef.current?.(false), []);

  // Space turns the whole board into a pan handle while it is held.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (target && TYPING.includes(target.tagName)) return;
      if (elementRef.current && elementRef.current.offsetParent !== null) {
        setSpaceHeld(true);
      }
    };
    const release = () => setSpaceHeld(false);
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code === 'Space') release();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', release);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', release);
    };
  }, [elementRef]);

  function begin(next: CanvasDrag) {
    dragRef.current = next;
    setDrag(next);
    onInteractionActiveChange?.(true);
  }

  function clientToWorld(clientX: number, clientY: number): CanvasPoint {
    const el = elementRef.current;
    if (!el) return { x: 0, y: 0 };
    const rect = el.getBoundingClientRect();
    return screenToWorld({ x: clientX - rect.left, y: clientY - rect.top }, viewportRef.current);
  }

  function selectCard(id: string | null) {
    setSelectedCardId(id);
    setSelectedEdgeId(null);
  }

  function selectEdge(id: string | null) {
    setSelectedEdgeId(id);
    setSelectedCardId(null);
  }

  function fitAll() {
    const el = elementRef.current;
    const next = fitCanvasBounds(cards, el?.clientWidth || 800, el?.clientHeight || 560);
    camera.show(next);
    onCommitViewport(next);
  }

  /** A press anywhere on a card selects it, unless Space or the middle button is panning. */
  function pressCard(event: { button: number }, id: string) {
    if (spaceHeld || event.button === 1) return;
    selectCard(id);
  }

  /** A press on a card's drag handle: its header, or with `wholeCard` and the mouse all of it. */
  function startMove(event: PointerLike, id: string, origin: CanvasPoint) {
    const target = event.target as HTMLElement;
    const anywhere = wholeCard && event.pointerType === 'mouse';
    if (wholeCard && !anywhere && !target.closest('[data-canvas-handle]')) return;
    if (
      event.button !== 0 ||
      disabled ||
      spaceHeld ||
      target.closest(anywhere ? OWN_PRESS : 'button, input')
    ) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    selectCard(id);
    // The click after the release goes to what holds the pointer: moved from `anywhere`, to what was
    // pressed (a title opens its paper), until the pointer moves and the board takes it over.
    (anywhere ? target : elementRef.current)?.setPointerCapture(event.pointerId);
    begin({
      kind: 'move-node',
      pointerId: event.pointerId,
      nodeId: id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      originX: origin.x,
      originY: origin.y,
      moved: false,
      ...(anywhere && { slop: PRESS_SLOP }),
    });
  }

  function startResize(event: PointerLike, id: string, size: { width: number; height: number }) {
    if (event.button !== 0 || disabled) return;
    event.preventDefault();
    event.stopPropagation();
    elementRef.current?.setPointerCapture(event.pointerId);
    begin({
      kind: 'resize-node',
      pointerId: event.pointerId,
      nodeId: id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      originW: size.width,
      originH: size.height,
    });
  }

  function startConnect(event: PointerLike, id: string, side: CanvasPortSide, from: CanvasPoint) {
    if (event.button !== 0 || disabled) return;
    event.preventDefault();
    event.stopPropagation();
    elementRef.current?.setPointerCapture(event.pointerId);
    begin({
      kind: 'connect',
      pointerId: event.pointerId,
      fromNodeId: id,
      fromSide: side,
      startClientX: event.clientX,
      startClientY: event.clientY,
      cursorWorld: from,
      hoverNodeId: null,
    });
  }

  function onPointerDown(event: PointerLike) {
    const target = event.target as HTMLElement;
    const isMiddle = event.button === 1;
    const isBackground = event.button === 0 && (spaceHeld || boardBackground(target));
    const isCard =
      wholeCard &&
      disabled &&
      event.button === 0 &&
      !isBackground &&
      !!target.closest('[data-canvas-node-id]');
    if (!isMiddle && !isBackground && !isCard) return;
    event.preventDefault();
    if (!isCard) selectCard(null);
    (isCard ? target : event.currentTarget).setPointerCapture(event.pointerId);
    camera.startPan(event);
    begin({
      kind: 'pan',
      pointerId: event.pointerId,
      ...(isCard && { pressedAt: { clientX: event.clientX, clientY: event.clientY } }),
    });
  }

  function onPointerMove(event: PointerLike) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId || camera.isPinching()) return;
    if (active.kind === 'pan') {
      if (active.pressedAt) {
        const { clientX, clientY } = active.pressedAt;
        const slop = event.pointerType === 'touch' ? TOUCH_SLOP : PRESS_SLOP;
        if (Math.hypot(event.clientX - clientX, event.clientY - clientY) < slop) return;
        elementRef.current?.setPointerCapture(event.pointerId);
        dragRef.current = { kind: 'pan', pointerId: active.pointerId };
        setDrag(dragRef.current);
        // The view follows from the next move on: a finger the browser takes to scroll what it is
        // on (`touch-action: pan-y`) is cancelled right after this one, and must not nudge it.
        return;
      }
      camera.movePan(event);
      return;
    }
    if (active.kind === 'connect') {
      const cursorWorld = clientToWorld(event.clientX, event.clientY);
      // The card element under the pointer first, so a card drawn over another wins.
      const hitEl = document
        .elementFromPoint(event.clientX, event.clientY)
        ?.closest('[data-canvas-node-id]');
      const domId = hitEl?.getAttribute('data-canvas-node-id') || null;
      const hit =
        domId && domId !== active.fromNodeId
          ? shownCards.find((card) => card.id === domId) || null
          : findCardAt(shownCards, cursorWorld, active.fromNodeId);
      const updated: CanvasDrag = { ...active, cursorWorld, hoverNodeId: hit ? hit.id : null };
      dragRef.current = updated;
      setDrag(updated);
      return;
    }
    const step = canvasDragStep(active, event, clampCanvasZoom(viewportRef.current.zoom));
    if (step.drag !== active) {
      // Pressed anywhere on the card, it moved: no click there.
      if (active.kind === 'move-node' && active.slop !== undefined) {
        elementRef.current?.setPointerCapture(event.pointerId);
      }
      dragRef.current = step.drag;
      setDrag(step.drag);
    }
    if (step.patch) setTransient(step.patch);
  }

  function finish(event: PointerLike, cancelled: boolean) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId) return;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      // Ignore already-released capture.
    }
    const patch = transientRef.current;
    dragRef.current = null;
    setDrag(null);
    onInteractionActiveChange?.(false);
    setTransient(null);
    if (cancelled) return;

    const dropWorld =
      active.kind === 'connect' ? clientToWorld(event.clientX, event.clientY) : null;
    const dropTargetId =
      active.kind === 'connect' && dropWorld
        ? active.hoverNodeId || findCardAt(shownCards, dropWorld, active.fromNodeId)?.id
        : null;
    const result = canvasDragResult(active, patch, event, dropTargetId);
    if (!result) return;
    if (result.kind === 'pan') camera.endPan();
    else if (result.kind === 'move') onMoveCard(result.id, { x: result.x, y: result.y });
    else if (result.kind === 'resize') {
      onResizeCard(result.id, { width: result.width, height: result.height });
    } else if (result.kind === 'connect') {
      // `dropWorld` is always set for a connection: where it was let go.
      onConnect(result.fromId, result.fromSide, result.toId, dropWorld ?? { x: 0, y: 0 });
    } else if (dropWorld) onConnectToEmpty(result.fromId, result.fromSide, dropWorld);
  }

  function onKeyDown(event: KeyLike) {
    const target = event.target as HTMLElement;
    if (TYPING.includes(target.tagName)) return;
    if ((event.key === 'Delete' || event.key === 'Backspace') && !disabled) {
      if (selectedEdgeId) {
        event.preventDefault();
        onDeleteEdge(selectedEdgeId);
        setSelectedEdgeId(null);
      } else if (selectedCardId && editingCardId !== selectedCardId) {
        event.preventDefault();
        onDeleteCard(selectedCardId);
        setSelectedCardId(null);
      }
    } else if (event.key === '0') {
      event.preventDefault();
      fitAll();
    }
  }

  return {
    drag,
    /** Whether a drag is under way right now, also before the render that shows it. */
    isDragging: () => dragRef.current !== null,
    /** The card being dragged or resized, where it is shown until the drop commits it. */
    transient,
    spaceHeld,
    selectedCardId,
    setSelectedCardId,
    selectedEdgeId,
    setSelectedEdgeId,
    selectCard,
    selectEdge,
    disabled,
    clientToWorld,
    fitAll,
    pressCard,
    startMove,
    startResize,
    startConnect,
    viewportProps: {
      onPointerDown,
      onPointerMove,
      onPointerUp: (event: PointerLike) => finish(event, false),
      onPointerCancel: (event: PointerLike) => finish(event, true),
      onKeyDown,
    },
  };
}

export type CanvasBoard = ReturnType<typeof useCanvasBoard>;
