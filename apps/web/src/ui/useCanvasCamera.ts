import { useCallback, useEffect, useRef, useState } from 'react';
import { clampCanvasPan, zoomAtScreenPoint, type CanvasViewport } from './canvas-geometry';

const SETTLE_MS = 320;

/**
 * The camera every canvas shares: where it looks and how it is moved. The wheel pans; Ctrl / ⌘ +
 * wheel and two fingers zoom at the pointer; a drag is handed in by the canvas, which knows what
 * was pressed: `startPan`, `movePan`, `endPan`. `onSettle` hears about each of these movements
 * once, when it has come to rest. `show` is for the canvas's own views and is not reported.
 */
export function useCanvasCamera(
  initial: () => CanvasViewport,
  onSettle: (viewport: CanvasViewport) => void,
) {
  const elementRef = useRef<HTMLDivElement>(null);
  const [viewport, setViewport] = useState(initial);
  const viewportRef = useRef(viewport);
  viewportRef.current = viewport;
  const onSettleRef = useRef(onSettle);
  onSettleRef.current = onSettle;
  const settleTimer = useRef<number | null>(null);
  const panRef = useRef<{ x: number; y: number; from: CanvasViewport } | null>(null);
  const pinchRef = useRef<{ x: number; y: number; distance: number } | null>(null);

  const show = useCallback((next: CanvasViewport) => {
    viewportRef.current = next;
    setViewport(next);
  }, []);

  /** Report a wheel movement now instead of when it rests. */
  const flush = useCallback(() => {
    if (settleTimer.current === null) return;
    window.clearTimeout(settleTimer.current);
    settleTimer.current = null;
    onSettleRef.current(viewportRef.current);
  }, []);

  useEffect(() => {
    const el = elementRef.current;
    if (!el) return;
    const settleSoon = () => {
      if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
      settleTimer.current = window.setTimeout(() => {
        settleTimer.current = null;
        onSettleRef.current(viewportRef.current);
      }, SETTLE_MS);
    };
    const onWheel = (event: WheelEvent) => {
      const zooming = event.ctrlKey || event.metaKey;
      // What scrolls by itself inside the canvas keeps its own wheel.
      const target = event.target as HTMLElement | null;
      if (!zooming && target?.closest('textarea, [data-canvas-own-wheel]')) return;
      event.preventDefault();
      const current = viewportRef.current;
      const rect = el.getBoundingClientRect();
      show(
        zooming
          ? zoomAtScreenPoint(current, current.zoom * Math.exp(-event.deltaY * 0.0022), {
              x: event.clientX - rect.left,
              y: event.clientY - rect.top,
            })
          : {
              panX: clampCanvasPan(current.panX - event.deltaX),
              panY: clampCanvasPan(current.panY - event.deltaY),
              zoom: current.zoom,
            },
      );
      settleSoon();
    };
    const onTouchMove = (event: TouchEvent) => {
      if (event.touches.length !== 2) return;
      event.preventDefault();
      const rect = el.getBoundingClientRect();
      const [a, b] = [event.touches[0], event.touches[1]];
      const next = {
        x: (a.clientX + b.clientX) / 2 - rect.left,
        y: (a.clientY + b.clientY) / 2 - rect.top,
        distance: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY),
      };
      const last = pinchRef.current;
      pinchRef.current = next;
      // The finger left behind must not drag from where the pinch began.
      panRef.current = null;
      if (!last?.distance) return;
      const current = viewportRef.current;
      const zoomed = zoomAtScreenPoint(
        current,
        current.zoom * (next.distance / last.distance),
        last,
      );
      show({
        panX: clampCanvasPan(zoomed.panX + next.x - last.x),
        panY: clampCanvasPan(zoomed.panY + next.y - last.y),
        zoom: zoomed.zoom,
      });
      settleSoon();
    };
    const onTouchEnd = (event: TouchEvent) => {
      if (event.touches.length < 2) pinchRef.current = null;
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    el.addEventListener('touchmove', onTouchMove, { passive: false });
    el.addEventListener('touchend', onTouchEnd);
    el.addEventListener('touchcancel', onTouchEnd);
    return () => {
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('touchmove', onTouchMove);
      el.removeEventListener('touchend', onTouchEnd);
      el.removeEventListener('touchcancel', onTouchEnd);
      if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
      settleTimer.current = null;
    };
  }, [show]);

  const startPan = useCallback((event: { clientX: number; clientY: number }) => {
    panRef.current = { x: event.clientX, y: event.clientY, from: viewportRef.current };
  }, []);
  const endPan = useCallback(() => {
    panRef.current = null;
    onSettleRef.current(viewportRef.current);
  }, []);
  const movePan = useCallback(
    (event: { clientX: number; clientY: number }) => {
      const pan = panRef.current;
      if (!pan || pinchRef.current) return;
      show({
        panX: clampCanvasPan(pan.from.panX + event.clientX - pan.x),
        panY: clampCanvasPan(pan.from.panY + event.clientY - pan.y),
        zoom: viewportRef.current.zoom,
      });
    },
    [show],
  );
  /** One step in or out, at the middle of the canvas. */
  const zoomBy = useCallback(
    (multiplier: number) => {
      const el = elementRef.current;
      const next = zoomAtScreenPoint(viewportRef.current, viewportRef.current.zoom * multiplier, {
        x: (el?.clientWidth || 800) / 2,
        y: (el?.clientHeight || 560) / 2,
      });
      show(next);
      onSettleRef.current(next);
    },
    [show],
  );
  const isPinching = useCallback(() => pinchRef.current !== null, []);
  const isSettling = useCallback(() => settleTimer.current !== null, []);

  return {
    elementRef,
    viewport,
    viewportRef,
    show,
    flush,
    startPan,
    movePan,
    endPan,
    zoomBy,
    isPinching,
    isSettling,
  };
}
