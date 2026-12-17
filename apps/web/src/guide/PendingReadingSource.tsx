import { useRef, useState } from 'react';
import type { ReadingSource } from './reading-guide';
import { ReaderIcon } from '../reader/ReaderIcon';

type Point = { x: number; y: number };
type Props = {
  sources: ReadingSource[];
  disabled: boolean;
  placing: boolean;
  onPlace: () => void;
  onDragPoint: (point: Point | null) => void;
  onDrop: (point: Point, sources: ReadingSource[]) => void;
};
export function PendingReadingSource({
  sources,
  disabled,
  placing,
  onPlace,
  onDragPoint,
  onDrop,
}: Props) {
  const drag = useRef<{
    start: Point;
    sources: ReadingSource[];
    moved: boolean;
    pointerId: number;
  } | null>(null);
  const [ghost, setGhost] = useState<Point | null>(null);
  if (!sources.length) return null;
  const pages = [...new Set(sources.map((s) => s.page))].join('、');
  const kind = { text: '摘录', figure: '图', table: '表', equation: '公式', page: '原文' }[
    sources[0].kind || 'text'
  ];
  function cancel() {
    drag.current = null;
    setGhost(null);
    onDragPoint(null);
  }
  return (
    <article
      className={`pending-source-card ${placing ? 'is-placing' : ''} ${ghost ? 'is-dragging' : ''}`}
      tabIndex={disabled ? -1 : 0}
      aria-label="待归入的原文卡片"
      aria-description="拖到空白画布新增节点，拖到已有节点追加原文。也可按回车后选择位置。"
      title="拖入画布或节点"
      onPointerDown={(event) => {
        if (disabled || event.button !== 0 || (event.target as Element).closest('button')) return;
        event.preventDefault();
        event.currentTarget.focus();
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = {
          start: { x: event.clientX, y: event.clientY },
          sources: structuredClone(sources),
          moved: false,
          pointerId: event.pointerId,
        };
      }}
      onPointerMove={(event) => {
        const current = drag.current;
        if (!current) return;
        const point = { x: event.clientX, y: event.clientY };
        if (Math.abs(point.x - current.start.x) + Math.abs(point.y - current.start.y) > 5)
          current.moved = true;
        if (current.moved) {
          setGhost(point);
          onDragPoint(point);
        }
      }}
      onPointerUp={(event) => {
        const current = drag.current;
        if (!current) return;
        cancel();
        event.currentTarget.releasePointerCapture(event.pointerId);
        if (current.moved) onDrop({ x: event.clientX, y: event.clientY }, current.sources);
      }}
      onPointerCancel={cancel}
      onLostPointerCapture={cancel}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && drag.current) {
          event.preventDefault();
          event.stopPropagation();
          const id = drag.current.pointerId;
          cancel();
          event.currentTarget.releasePointerCapture(id);
          return;
        }
        if (event.target === event.currentTarget && ['Enter', ' '].includes(event.key)) {
          event.preventDefault();
          onPlace();
        }
      }}
    >
      <span className="pending-source-grip">
        <ReaderIcon name="hand" />
      </span>
      <div>
        <strong>
          待关联 · 第 {pages} 页 · {kind}
          {sources.length > 1 ? ` · ${sources.length} 段` : ''}
        </strong>
        <p>
          {sources
            .map((s) => s.quote || '')
            .filter(Boolean)
            .join(' ') || '原文选区'}
        </p>
      </div>
      <button
        className="reader-icon-button"
        disabled={disabled}
        aria-pressed={placing}
        aria-label={placing ? '取消放置原文' : '放置待归入的原文'}
        title={placing ? '取消放置' : '放入画布'}
        onClick={onPlace}
      >
        <ReaderIcon name={placing ? 'close' : 'plus'} />
      </button>
      {ghost && (
        <span className="pending-source-ghost" style={{ left: ghost.x + 12, top: ghost.y + 12 }}>
          第 {pages} 页 · {kind}
        </span>
      )}
    </article>
  );
}
