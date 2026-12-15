import { useRef, useState } from 'react';
import type { PdfRect, ViewportTransform } from './paper-reader-state';
import { pdfAreaRectangle, type AreaPoint } from './pdf-area-state';

type Drag = { pointerId: number; start: AreaPoint; end: AreaPoint };
type Props = {
  pageNumber: number;
  viewport: ViewportTransform;
  onSelect: (page: number, rect: PdfRect) => void;
};

/** Pointer capture keeps one drag on its originating PDF page, including releases outside it. */
export function PdfAreaSelector({ pageNumber, viewport, onSelect }: Props) {
  const current = useRef<Drag | null>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  function clear() {
    current.current = null;
    setDrag(null);
  }
  return (
    <div
      className="pdf-area-selector"
      // Other pages' metadata may still be loading, so the parent slot can be an estimate.
      style={{ width: viewport.width, height: viewport.height }}
      aria-hidden="true"
      onPointerDown={(event) => {
        if (event.button !== 0 || current.current) return;
        event.preventDefault();
        event.stopPropagation();
        const bounds = event.currentTarget.getBoundingClientRect();
        const point = { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
        current.current = { pointerId: event.pointerId, start: point, end: point };
        setDrag(current.current);
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        const value = current.current;
        if (!value || value.pointerId !== event.pointerId) return;
        event.preventDefault();
        event.stopPropagation();
        const bounds = event.currentTarget.getBoundingClientRect();
        const end = {
          x: Math.max(0, Math.min(bounds.width, event.clientX - bounds.left)),
          y: Math.max(0, Math.min(bounds.height, event.clientY - bounds.top)),
        };
        current.current = { ...value, end };
        setDrag(current.current);
      }}
      onPointerUp={(event) => {
        event.stopPropagation();
        const value = current.current;
        if (!value || value.pointerId !== event.pointerId) return;
        event.preventDefault();
        const bounds = event.currentTarget.getBoundingClientRect();
        const rect = pdfAreaRectangle(
          value.start,
          { x: event.clientX - bounds.left, y: event.clientY - bounds.top },
          { left: 0, top: 0, width: bounds.width, height: bounds.height },
          viewport,
        );
        clear();
        if (event.currentTarget.hasPointerCapture(event.pointerId))
          event.currentTarget.releasePointerCapture(event.pointerId);
        if (rect) onSelect(pageNumber, rect);
      }}
      onPointerCancel={clear}
      onLostPointerCapture={clear}
    >
      {drag && (
        <div
          className="pdf-area-selection"
          style={{
            left: Math.min(drag.start.x, drag.end.x),
            top: Math.min(drag.start.y, drag.end.y),
            width: Math.abs(drag.end.x - drag.start.x),
            height: Math.abs(drag.end.y - drag.start.y),
          }}
        />
      )}
    </div>
  );
}
