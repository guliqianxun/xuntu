import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  fitCanvasBounds,
  screenToWorld,
  type CanvasBox,
  type CanvasPoint,
} from '../ui/canvas-geometry';
import type { CanvasBoard } from '../ui/useCanvasBoard';
import { useCanvasCamera } from '../ui/useCanvasCamera';
import { firstView, keepPlace, keepViewport, recallViewport, takePlace } from './canvas-place';
import type { LensView } from './lens';
import type { TopicContent } from './topic-canvas';

/** Where the reader is on a canvas (canvas-place.ts keeps it): the camera, and views to go to. */
export function useCanvasPlace(spaceId: string) {
  const [place] = useState(() => takePlace(spaceId));
  const recalled = useRef(recallViewport(spaceId));
  const camera = useCanvasCamera(
    () => recalled.current ?? { panX: 48, panY: 48, zoom: 1 },
    (viewport) => keepViewport(spaceId, viewport),
  );

  /** The view moved onto these boxes, all of them in it, no closer than `maxZoom`. */
  function show(boxes: CanvasBox[], maxZoom: number) {
    const el = camera.elementRef.current;
    const next = fitCanvasBounds(
      boxes,
      el?.clientWidth || 900,
      el?.clientHeight || 600,
      56,
      maxZoom,
    );
    camera.show(next);
    keepViewport(spaceId, next);
  }

  /** The middle of what is in view. */
  function centre(): CanvasPoint {
    const el = camera.elementRef.current;
    return screenToWorld(
      { x: (el?.clientWidth || 800) / 2, y: (el?.clientHeight || 600) / 2 },
      camera.viewportRef.current,
    );
  }

  return { spaceId, place, recalled, camera, show, centre };
}

/** On a canvas opened: the place left on the way to a paper, or the first view. On leaving: kept. */
export function useWayBack(
  { spaceId, place, recalled, camera }: ReturnType<typeof useCanvasPlace>,
  board: CanvasBoard,
  content: TopicContent | null,
  view: LensView,
  narrow: boolean,
  fullscreen: boolean,
) {
  // The place on the way back: once the canvas is here, select what was selected.
  const restored = useRef(false);
  useLayoutEffect(() => {
    if (restored.current || !content) return;
    restored.current = true;
    if (place?.selected) board.setSelectedCardId(place.selected);
    if (!recalled.current) {
      const el = camera.elementRef.current;
      const size = [el?.clientWidth || 900, el?.clientHeight || 600] as const;
      camera.show(firstView(content.frames, view.placed.values(), narrow, ...size));
    }
  }, [board, camera, content, view, narrow, place, recalled]);

  const leaving = useRef({ selected: board.selectedCardId, fullscreen });
  leaving.current = { selected: board.selectedCardId, fullscreen };
  useEffect(() => () => keepPlace(spaceId, leaving.current), [spaceId]);
}
