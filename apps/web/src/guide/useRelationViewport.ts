import { useLayoutEffect, useRef, useState } from 'react';
import { clampGraphZoom, graphPointAt, graphScrollAt } from './relation-viewport';

type Point = { x: number; y: number };
export function useRelationViewport(
  width: number,
  height: number,
  expanded: boolean,
  focus: Point,
) {
  const [element, setElement] = useState<HTMLDivElement | null>(null);
  const [zoom, setZoom] = useState(0.4);
  const [autoFit, setAutoFit] = useState(true);
  const current = useRef({ width, height, focus, zoom, autoFit });
  current.current = { width, height, focus, zoom, autoFit };
  const pending = useRef<{ point: Point; x: number; y: number } | null>(null);

  function changeZoom(value: number, cursor?: Point) {
    if (!element) return;
    const x = cursor?.x ?? element.clientWidth / 2,
      y = cursor?.y ?? element.clientHeight / 2;
    const next = clampGraphZoom(value);
    pending.current =
      next === current.current.zoom
        ? null
        : {
            point: graphPointAt(
              current.current.zoom,
              width,
              element.clientWidth,
              element.scrollLeft,
              element.scrollTop,
              x,
              y,
            ),
            x,
            y,
          };
    current.current.zoom = next;
    current.current.autoFit = false;
    setAutoFit(false);
    setZoom(next);
  }
  function fit() {
    if (!element) return;
    pending.current = null;
    current.current.autoFit = true;
    setAutoFit(true);
    if (!element.clientWidth || !element.clientHeight) return;
    const next = clampGraphZoom(
      Math.min(
        1,
        (element.clientWidth - 20) / current.current.width,
        (element.clientHeight - 20) / current.current.height,
      ),
    );
    current.current.zoom = next;
    current.current.autoFit = true;
    setAutoFit(true);
    setZoom(next);
    element.scrollTo({ left: 0, top: 0 });
  }
  function center(point: Point) {
    if (!element) return;
    element.scrollTo(
      graphScrollAt(
        point,
        current.current.zoom,
        width,
        height,
        element.clientWidth,
        element.clientHeight,
        element.clientWidth / 2,
        element.clientHeight / 2,
      ),
    );
  }
  useLayoutEffect(() => {
    if (!element) return;
    const anchor = pending.current;
    if (anchor) {
      element.scrollTo(
        graphScrollAt(
          anchor.point,
          zoom,
          width,
          height,
          element.clientWidth,
          element.clientHeight,
          anchor.x,
          anchor.y,
        ),
      );
      pending.current = null;
    }
  }, [zoom, element, width, height]);
  useLayoutEffect(() => {
    if (!element) return;
    // Opening the large editor makes node text readable immediately; the sidebar starts fitted.
    if (expanded) {
      pending.current = {
        point: current.current.focus,
        x: element.clientWidth / 2,
        y: element.clientHeight / 2,
      };
      current.current.zoom = 1;
      current.current.autoFit = false;
      setZoom(1);
      setAutoFit(false);
      element.scrollTo(
        graphScrollAt(
          current.current.focus,
          1,
          width,
          height,
          element.clientWidth,
          element.clientHeight,
          element.clientWidth / 2,
          element.clientHeight / 2,
        ),
      );
    } else fit();
    const observer = new ResizeObserver(() => {
      if (current.current.autoFit) fit();
    });
    observer.observe(element);
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fit reads live state through a ref; re-observing on every render would leak observers
  }, [element, expanded]);
  useLayoutEffect(() => {
    if (current.current.autoFit) fit();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- refit only when the canvas size changes
  }, [width, height]);
  useLayoutEffect(() => {
    if (!element) return;
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const bounds = element.getBoundingClientRect();
      const delta =
        event.deltaY *
        (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? element.clientHeight : 1);
      changeZoom(current.current.zoom * Math.exp(-delta * 0.002), {
        x: event.clientX - bounds.left,
        y: event.clientY - bounds.top,
      });
    };
    element.addEventListener('wheel', wheel, { passive: false });
    return () => element.removeEventListener('wheel', wheel);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- changeZoom reads live state through a ref; rebinding the wheel listener every render is wasted work
  }, [element, width, height]);
  return { element, setElement, zoom, autoFit, changeZoom, fit, center };
}
