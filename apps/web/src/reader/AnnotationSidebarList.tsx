import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
  type ReactNode,
} from 'react';
import { positionPageLabel } from './pdf-positions.mjs';
import { annotationListItems } from './annotation-list-state';
import type { NativeAnnotation } from './paper-reader-state';
import './annotation-sidebar-list.css';

type Props = {
  /** Already filtered by the reader's visibility policy; never pass the full document. */
  annotations: NativeAnnotation[];
  selectedId: string | null;
  active: boolean;
  busy: boolean;
  onSelect: (annotation: NativeAnnotation) => void;
  onClearSelection: () => void;
  /** What else belongs on one annotation's card, under its 批注. */
  extra?: (annotation: NativeAnnotation) => ReactNode;
};

// Keep the controlled comment focused until click can coordinate its save. Keyboard
// activation still uses the ordinary click handler; pointer-down alone never selects.
function keepEditorFocus(event: PointerEvent<HTMLButtonElement>) {
  if (event.button === 0) event.preventDefault();
}

export function AnnotationSidebarList({
  annotations,
  selectedId,
  active,
  busy,
  onSelect,
  onClearSelection,
  extra,
}: Props) {
  const [query, setQuery] = useState('');
  const list = useRef<HTMLDivElement>(null);
  const all = useMemo(() => annotationListItems(annotations), [annotations]);
  const items = useMemo(() => annotationListItems(annotations, query), [annotations, query]);
  const selectionOutsideResults =
    all.some((item) => item.id === selectedId) && !items.some((item) => item.id === selectedId);
  useLayoutEffect(() => {
    if (!active || !selectedId) return;
    const card = Array.from(
      list.current?.querySelectorAll<HTMLElement>('[data-highlight-id]') || [],
    ).find((item) => item.dataset.highlightId === selectedId);
    card?.scrollIntoView({ block: 'nearest' });
  }, [active, selectedId, query]);
  return (
    <div className="annotation-sidebar-list">
      <div className="annotation-search">
        <label>
          <span className="reader-sr-only">搜索摘录与批注</span>
          <input
            type="search"
            value={query}
            placeholder="搜索摘录或批注…"
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        {query && (
          <button type="button" className="text-button" onClick={() => setQuery('')}>
            清空搜索
          </button>
        )}
      </div>
      <p className="muted annotation-list-count" role="status">
        {query.trim() ? `${items.length} / ${all.length} 条标注` : `${all.length} 条标注`}
        <span title="同页按 PDF 原始坐标排序；旋转页与多栏不代表视觉阅读顺序。"> · 按原文页序</span>
      </p>
      {selectionOutsideResults && (
        <div className="annotation-selection-outside" role="status">
          <p>当前关联的标注不在搜索结果中；下方编辑和笔记关联仍保留。</p>
          <button type="button" className="text-button" onClick={() => setQuery('')}>
            显示选中标注
          </button>
          <button
            type="button"
            className="text-button"
            disabled={busy}
            onPointerDown={keepEditorFocus}
            onClick={onClearSelection}
          >
            取消关联选中
          </button>
        </div>
      )}
      <div className="paper-highlights-list" ref={list}>
        {items.map((annotation) => (
          <article
            key={annotation.id}
            data-highlight-id={annotation.id}
            className={selectedId === annotation.id ? 'selected' : ''}
            style={{ '--mark-color': annotation.color } as CSSProperties}
          >
            <button
              type="button"
              disabled={busy}
              onPointerDown={keepEditorFocus}
              onClick={() => onSelect(annotation)}
            >
              <span>
                p.{positionPageLabel(annotation.position)}
                {annotation.xuntu_text_source ? ' · 机器文字' : ''}
              </span>
              <span className="annotation-list-preview">
                <q>{annotation.type === 'image' ? '原文区域 · 无文字摘录' : annotation.text}</q>
                {annotation.comment && (
                  <span className="annotation-comment-preview">批注：{annotation.comment}</span>
                )}
              </span>
            </button>
            {extra?.(annotation)}
            {selectedId === annotation.id && (
              <button
                type="button"
                className="text-button"
                disabled={busy}
                onPointerDown={keepEditorFocus}
                onClick={onClearSelection}
              >
                取消关联选中
              </button>
            )}
          </article>
        ))}
        {!items.length && (
          <p className="muted">
            {all.length
              ? '没有匹配的标注，请更换关键词或清空搜索。'
              : '尚无标注。在原文上选中文字，就能高亮或写批注。'}
          </p>
        )}
      </div>
    </div>
  );
}
