import { useRef, useState } from 'react';
import {
  viewportRect,
  type NativeAnnotation,
  type PdfRect,
  type ViewportTransform,
} from './paper-reader-state';
import { pdfAreaRectangle } from './pdf-area-state';

type HandleKind = 'move' | 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

type DragState = {
  pointerId: number;
  handle: HandleKind;
  originClientX: number;
  originClientY: number;
  initialBox: { left: number; top: number; width: number; height: number };
  currentBox: { left: number; top: number; width: number; height: number };
};

const HANDLES: HandleKind[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
const MIN_BOX_PX = 14;

export function PdfAreaHandles({
  annotation,
  rect,
  viewport,
  editable,
  disabled,
  onResizeRect,
  onEditImage,
  onSendToGuide,
  onSendToCanvas,
}: {
  annotation: NativeAnnotation;
  rect: PdfRect;
  viewport: ViewportTransform;
  editable: boolean;
  disabled: boolean;
  onResizeRect: (annotationId: string, nextRect: PdfRect) => void;
  onEditImage?: (annotation: NativeAnnotation, rect: PdfRect) => void;
  onSendToGuide?: (annotation: NativeAnnotation) => void;
  /** 「送入专题画布…」 (#54). */
  onSendToCanvas?: (from: Element, annotation: NativeAnnotation) => void;
}) {
  const dragRef = useRef<DragState | null>(null);
  const [dragBox, setDragBox] = useState<{
    left: number;
    top: number;
    width: number;
    height: number;
  } | null>(null);

  const baseBox = viewportRect(rect, viewport);
  const box = dragBox || baseBox;

  function computeNextBox(
    handle: HandleKind,
    init: { left: number; top: number; width: number; height: number },
    dx: number,
    dy: number,
  ) {
    let left = init.left;
    let top = init.top;
    let right = init.left + init.width;
    let bottom = init.top + init.height;

    if (handle === 'move') {
      const clampedDx = Math.max(-left, Math.min(viewport.width - right, dx));
      const clampedDy = Math.max(-top, Math.min(viewport.height - bottom, dy));
      return {
        left: left + clampedDx,
        top: top + clampedDy,
        width: init.width,
        height: init.height,
      };
    }

    if (handle.includes('w')) {
      left = Math.max(0, Math.min(right - MIN_BOX_PX, left + dx));
    }
    if (handle.includes('e')) {
      right = Math.min(viewport.width, Math.max(left + MIN_BOX_PX, right + dx));
    }
    if (handle.includes('n')) {
      top = Math.max(0, Math.min(bottom - MIN_BOX_PX, top + dy));
    }
    if (handle.includes('s')) {
      bottom = Math.min(viewport.height, Math.max(top + MIN_BOX_PX, bottom + dy));
    }

    return { left, top, width: right - left, height: bottom - top };
  }

  function startDrag(handle: HandleKind, event: React.PointerEvent<HTMLElement>) {
    if (!editable || disabled || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const state: DragState = {
      pointerId: event.pointerId,
      handle,
      originClientX: event.clientX,
      originClientY: event.clientY,
      initialBox: baseBox,
      currentBox: baseBox,
    };
    dragRef.current = state;
    setDragBox(baseBox);
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function moveDrag(event: React.PointerEvent<HTMLElement>) {
    const state = dragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    const next = computeNextBox(
      state.handle,
      state.initialBox,
      event.clientX - state.originClientX,
      event.clientY - state.originClientY,
    );
    state.currentBox = next;
    setDragBox(next);
  }

  function finishDrag(event: React.PointerEvent<HTMLElement>) {
    const state = dragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    const finalBox = state.currentBox;
    dragRef.current = null;
    setDragBox(null);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    const moved =
      Math.abs(finalBox.left - state.initialBox.left) > 1 ||
      Math.abs(finalBox.top - state.initialBox.top) > 1 ||
      Math.abs(finalBox.width - state.initialBox.width) > 1 ||
      Math.abs(finalBox.height - state.initialBox.height) > 1;
    if (!moved) return;
    const nextPdfRect = pdfAreaRectangle(
      { x: finalBox.left, y: finalBox.top },
      { x: finalBox.left + finalBox.width, y: finalBox.top + finalBox.height },
      { left: 0, top: 0, width: viewport.width, height: viewport.height },
      viewport,
    );
    if (nextPdfRect) {
      onResizeRect(annotation.id, nextPdfRect);
    }
  }

  function cancelDrag() {
    dragRef.current = null;
    setDragBox(null);
  }

  const placeBarBelow = box.top < 36;

  return (
    <div
      className={`pdf-area-handles ${editable ? 'is-editable' : ''} ${dragBox ? 'is-dragging' : ''}`}
      style={{
        left: box.left,
        top: box.top,
        width: box.width,
        height: box.height,
        borderColor: annotation.color,
      }}
      onPointerDown={(event) => {
        if ((event.target as HTMLElement).closest('.pdf-area-action-chip')) return;
        startDrag('move', event);
      }}
      onPointerMove={moveDrag}
      onPointerUp={finishDrag}
      onPointerCancel={cancelDrag}
    >
      <div
        className={`pdf-area-action-chip ${placeBarBelow ? 'is-below' : ''}`}
        role="toolbar"
        aria-label="区域框操作"
        onPointerDown={(event) => {
          event.stopPropagation();
          // Taking the caret from an open note box closes it and deselects the area: these buttons
          // would be gone before the click.
          event.preventDefault();
        }}
        // After the button's own click: now the note box is closed and its words are saved.
        onClick={(event) =>
          (event.target as HTMLElement).closest('button')?.focus({ preventScroll: true })
        }
      >
        {onEditImage && (
          <button
            type="button"
            className="pdf-area-chip-btn is-primary"
            onClick={() => onEditImage(annotation, rect)}
          >
            编辑 / 标注图片
          </button>
        )}
        {onSendToGuide && (
          <button
            type="button"
            className="pdf-area-chip-btn"
            onClick={() => onSendToGuide(annotation)}
          >
            关联到框架
          </button>
        )}
        {onSendToCanvas && (
          <button
            type="button"
            className="pdf-area-chip-btn"
            onClick={(event) => onSendToCanvas(event.currentTarget, annotation)}
          >
            送入专题画布…
          </button>
        )}
      </div>

      {editable &&
        !disabled &&
        HANDLES.map((handle) => (
          <span
            key={handle}
            className={`pdf-area-handle is-${handle}`}
            style={{ borderColor: annotation.color }}
            onPointerDown={(event) => startDrag(handle, event)}
            onPointerMove={moveDrag}
            onPointerUp={finishDrag}
            onPointerCancel={cancelDrag}
          />
        ))}
    </div>
  );
}
