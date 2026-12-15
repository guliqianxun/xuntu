import { useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import {
  readReaderSplit,
  readerSplitAtPointer,
  readerSplitGeometry,
  saveReaderSplit,
} from './reader-split';
import './reader-split.css';

type Props = {
  open: boolean;
  panelId: string;
  onClose?: () => void;
  children: [ReactNode, ReactNode];
};

export function ReaderSplitLayout({ open, panelId, onClose, children }: Props) {
  const [initial] = useState(readReaderSplit);
  const [ratio, setRatio] = useState(initial.ratio);
  const [unavailable, setUnavailable] = useState(initial.unavailable);
  const [width, setWidth] = useState(0);
  const [dragging, setDragging] = useState(false);
  const columns = useRef<HTMLDivElement>(null);
  const drag = useRef<{ pointerId: number; original: number; offset: number } | null>(null);
  const liveRatio = useRef(ratio);
  const geometry = readerSplitGeometry(width, ratio);
  const sidebarPercent = Math.round(geometry.ratio * 100);

  useLayoutEffect(() => {
    if (!columns.current) return;
    const measure = () => setWidth(columns.current?.getBoundingClientRect().width || 0);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(columns.current);
    return () => observer.disconnect();
  }, []);

  function change(next: number, persist = false) {
    liveRatio.current = next;
    setRatio(next);
    if (persist) setUnavailable(!saveReaderSplit(next));
  }
  function cancel() {
    if (!drag.current) return;
    change(drag.current.original);
    drag.current = null;
    setDragging(false);
  }
  function pointerRatio(clientX: number) {
    const bounds = columns.current!.getBoundingClientRect();
    return readerSplitAtPointer(bounds.width, bounds.left, clientX - (drag.current?.offset || 0));
  }

  return (
    <div
      ref={columns}
      className={`paper-reader-columns reader-split ${open ? 'notes-open' : ''} ${dragging ? 'is-resizing' : ''}`}
      style={
        width
          ? ({ '--reader-sidebar-width': `${geometry.sidebarWidth}px` } as CSSProperties)
          : undefined
      }
    >
      {children[0]}
      <div
        className="reader-split-handle"
        hidden={!open}
        role="separator"
        tabIndex={0}
        aria-label="调整原文与阅读侧栏宽度"
        aria-orientation="vertical"
        aria-controls={panelId}
        aria-valuemin={Math.round(geometry.min * 100)}
        aria-valuemax={Math.round(geometry.max * 100)}
        aria-valuenow={sidebarPercent}
        aria-valuetext={`原文 ${100 - sidebarPercent}%，阅读侧栏 ${sidebarPercent}%`}
        title="拖动调整宽度；双击均分；← 扩大侧栏，→ 缩小侧栏；Shift 加速；Esc 取消拖动"
        onPointerDown={(event) => {
          if (event.button !== 0 || !event.isPrimary || drag.current) return;
          event.preventDefault();
          event.currentTarget.focus({ preventScroll: true });
          const bounds = event.currentTarget.getBoundingClientRect();
          drag.current = {
            pointerId: event.pointerId,
            original: liveRatio.current,
            offset: event.clientX - bounds.left - bounds.width / 2,
          };
          event.currentTarget.setPointerCapture(event.pointerId);
          setDragging(true);
        }}
        onPointerMove={(event) => {
          if (drag.current?.pointerId !== event.pointerId) return;
          change(pointerRatio(event.clientX));
        }}
        onPointerUp={(event) => {
          if (drag.current?.pointerId !== event.pointerId) return;
          const next = pointerRatio(event.clientX);
          drag.current = null;
          setDragging(false);
          change(next, true);
          event.currentTarget.releasePointerCapture(event.pointerId);
        }}
        onPointerCancel={cancel}
        onLostPointerCapture={cancel}
        onDoubleClick={() => change(readerSplitGeometry(width, 0.5).ratio, true)}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && drag.current) {
            event.preventDefault();
            event.stopPropagation();
            const id = drag.current.pointerId;
            cancel();
            if (event.currentTarget.hasPointerCapture(id))
              event.currentTarget.releasePointerCapture(id);
            return;
          }
          if (event.altKey || event.ctrlKey || event.metaKey || drag.current) return;
          const step = (event.shiftKey ? 50 : 10) / geometry.available;
          const next =
            event.key === 'ArrowLeft'
              ? geometry.ratio + step
              : event.key === 'ArrowRight'
                ? geometry.ratio - step
                : event.key === 'Home'
                  ? geometry.min
                  : event.key === 'End'
                    ? geometry.max
                    : event.key === 'Enter'
                      ? 0.5
                      : null;
          if (next === null) return;
          event.preventDefault();
          event.stopPropagation();
          change(readerSplitGeometry(width, next).ratio, true);
        }}
      >
        <span className="reader-split-grip" aria-hidden="true" />
        <span className="reader-split-tooltip" aria-hidden="true">
          {dragging
            ? `原文 ${100 - sidebarPercent}% · 侧栏 ${sidebarPercent}%`
            : '拖动调整 · 双击均分'}
        </span>
      </div>
      {onClose && (
        <div
          className="reader-mobile-backdrop"
          hidden={!open}
          aria-hidden="true"
          onClick={onClose}
        />
      )}
      {children[1]}
      {open && unavailable && (
        <small className="reader-split-notice" role="status">
          本次比例可调整，但此浏览器无法记住布局。
        </small>
      )}
    </div>
  );
}
