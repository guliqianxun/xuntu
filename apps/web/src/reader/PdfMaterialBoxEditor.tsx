import { useEffect, useRef, useState } from 'react';
import { viewportRect, type PdfRect, type ViewportTransform } from './paper-reader-state';
import { pdfAreaRectangle } from './pdf-area-state';

type HandleKind = 'move' | 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';
type BoxPixels = { left: number; top: number; width: number; height: number };

type DragState = {
  pointerId: number;
  handle: HandleKind;
  originClientX: number;
  originClientY: number;
  initialBox: BoxPixels;
  currentBox: BoxPixels;
};

const HANDLES: HandleKind[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
const MIN_BOX_PX = 14;

function rectsDiffer(a: PdfRect | null, b: PdfRect | null): boolean {
  if (!a || !b) return false;
  return a.some((val, idx) => Math.abs(val - b[idx]) > 0.5);
}

function computeNextBox(
  handle: HandleKind,
  init: BoxPixels,
  dx: number,
  dy: number,
  viewportWidth: number,
  viewportHeight: number,
): BoxPixels {
  let left = init.left;
  let top = init.top;
  let right = init.left + init.width;
  let bottom = init.top + init.height;

  if (handle === 'move') {
    const clampedDx = Math.max(-left, Math.min(viewportWidth - right, dx));
    const clampedDy = Math.max(-top, Math.min(viewportHeight - bottom, dy));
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
    right = Math.min(viewportWidth, Math.max(left + MIN_BOX_PX, right + dx));
  }
  if (handle.includes('n')) {
    top = Math.max(0, Math.min(bottom - MIN_BOX_PX, top + dy));
  }
  if (handle.includes('s')) {
    bottom = Math.min(viewportHeight, Math.max(top + MIN_BOX_PX, bottom + dy));
  }

  return { left, top, width: right - left, height: bottom - top };
}

export function PdfMaterialBoxEditor({
  label,
  rect,
  initialRect,
  viewport,
  refining = false,
  saving = false,
  onChangeRect,
  onFinish,
  onAiRefine,
  onStartRedraw,
  onResetRect,
  onCancel,
}: {
  label: string;
  rect: PdfRect;
  initialRect: PdfRect | null;
  viewport: ViewportTransform;
  refining?: boolean;
  saving?: boolean;
  onChangeRect: (nextRect: PdfRect) => void;
  onFinish: () => void;
  onAiRefine?: () => void;
  onStartRedraw: () => void;
  onResetRect?: () => void;
  onCancel: () => void;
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
  const busy = refining || saving;
  const modified = rectsDiffer(rect, initialRect);

  useEffect(() => {
    dragRef.current = null;
    setDragBox(null);
  }, [rect, viewport.width, viewport.height, busy]);

  function startDrag(handle: HandleKind, event: React.PointerEvent<HTMLElement>) {
    if (busy || event.button !== 0) return;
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
      viewport.width,
      viewport.height,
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
      onChangeRect(nextPdfRect);
    }
  }

  function cancelDrag() {
    dragRef.current = null;
    setDragBox(null);
  }

  function handleKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      onCancel();
      return;
    }
    if (busy) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      event.stopPropagation();
      onFinish();
      return;
    }
    const step = event.shiftKey ? 12 : 2;
    let dxPx = 0;
    let dyPx = 0;
    if (event.key === 'ArrowLeft') dxPx = -step;
    else if (event.key === 'ArrowRight') dxPx = step;
    else if (event.key === 'ArrowUp') dyPx = -step;
    else if (event.key === 'ArrowDown') dyPx = step;
    else return;
    event.preventDefault();
    event.stopPropagation();
    const movedBox = computeNextBox('move', baseBox, dxPx, dyPx, viewport.width, viewport.height);
    if (movedBox.left === baseBox.left && movedBox.top === baseBox.top) return;
    const nextPdfRect = pdfAreaRectangle(
      { x: movedBox.left, y: movedBox.top },
      { x: movedBox.left + movedBox.width, y: movedBox.top + movedBox.height },
      { left: 0, top: 0, width: viewport.width, height: viewport.height },
      viewport,
    );
    if (nextPdfRect) {
      onChangeRect(nextPdfRect);
    }
  }

  const placeBarBelow = box.top < 44;
  const alignBarRight = box.left > viewport.width * 0.45 && viewport.width - box.left < 320;

  return (
    <div
      className={`pdf-area-handles is-editable is-material-box ${dragBox ? 'is-dragging' : ''} ${refining ? 'is-refining' : ''}`}
      tabIndex={0}
      role="region"
      aria-label={`调整 ${label} 框选区域（方向键微调，Enter 完成，Esc 取消）`}
      style={{
        left: box.left,
        top: box.top,
        width: box.width,
        height: box.height,
        borderColor: 'var(--accent-solid, #1d6b53)',
      }}
      onKeyDown={handleKeyDown}
      onPointerDown={(event) => {
        if ((event.target as HTMLElement).closest('.pdf-area-action-chip')) return;
        event.currentTarget.focus({ preventScroll: true });
        startDrag('move', event);
      }}
      onPointerMove={moveDrag}
      onPointerUp={finishDrag}
      onPointerCancel={cancelDrag}
    >
      <div
        className={`pdf-area-action-chip is-material-toolbar ${placeBarBelow ? 'is-below' : ''} ${alignBarRight ? 'is-align-right' : ''}`}
        role="toolbar"
        aria-label="框选区域调整工具"
        onPointerDown={(event) => event.stopPropagation()}
      >
        <span className="pdf-area-chip-label">{label}</span>
        <button
          type="button"
          className="pdf-area-chip-btn is-primary"
          disabled={busy}
          onClick={onFinish}
        >
          完成
        </button>
        {onAiRefine && (
          <button
            type="button"
            className="pdf-area-chip-btn is-ai"
            disabled={busy}
            title="调用 PDF 锚点与 VLM 视觉校验自动贴合图表边界"
            onClick={onAiRefine}
          >
            {refining ? 'AI 校准中…' : '✨ AI 校准'}
          </button>
        )}
        <button
          type="button"
          className="pdf-area-chip-btn"
          disabled={busy}
          title="清除当前框，直接在页面重新拖拽绘制"
          onClick={onStartRedraw}
        >
          重画新框
        </button>
        {modified && onResetRect && (
          <button
            type="button"
            className="pdf-area-chip-btn"
            disabled={busy}
            title="还原调整前框选位置"
            onClick={onResetRect}
          >
            还原
          </button>
        )}
        <button type="button" className="pdf-area-chip-btn" disabled={busy} onClick={onCancel}>
          取消
        </button>
      </div>

      {!busy &&
        HANDLES.map((handle) => (
          <span
            key={handle}
            className={`pdf-area-handle is-${handle}`}
            style={{ borderColor: 'var(--accent-solid, #1d6b53)' }}
            onPointerDown={(event) => startDrag(handle, event)}
            onPointerMove={moveDrag}
            onPointerUp={finishDrag}
            onPointerCancel={cancelDrag}
          />
        ))}
    </div>
  );
}
