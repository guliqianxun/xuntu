import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import type { AnnotationHits } from './annotation-hit-state';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import { positionPageLabel } from './pdf-positions.mjs';
import './annotation-hit-picker.css';

/** The context key binds transient hits to the current page, layout and visible sources. */
export function useAnnotationHitPicker(
  contextKey: string,
  active: boolean,
  scrollElement: RefObject<HTMLElement | null>,
) {
  const [opened, setOpened] = useState<(AnnotationHits & { contextKey: string }) | null>(null);
  const current = useRef<typeof opened>(null);
  const context = useRef({ contextKey, active });
  context.current = { contextKey, active };
  const dismiss = useCallback(() => {
    current.current = null;
    setOpened(null);
  }, []);
  useLayoutEffect(() => {
    dismiss();
    return () => {
      current.current = null;
    };
  }, [contextKey, active, dismiss]);
  useEffect(() => {
    const element = scrollElement.current;
    const selectionChanged = () => {
      const selection = window.getSelection();
      if (selection && !selection.isCollapsed && element?.contains(selection.anchorNode)) dismiss();
    };
    element?.addEventListener('scroll', dismiss, { passive: true });
    window.addEventListener('resize', dismiss);
    document.addEventListener('selectionchange', selectionChanged);
    return () => {
      element?.removeEventListener('scroll', dismiss);
      window.removeEventListener('resize', dismiss);
      document.removeEventListener('selectionchange', selectionChanged);
    };
  }, [scrollElement, dismiss]);
  return {
    menu: active && opened?.contextKey === contextKey ? opened : null,
    dismiss,
    show(hits: AnnotationHits) {
      if (!context.current.active || context.current.contextKey !== contextKey) return;
      current.current = { ...hits, contextKey };
      setOpened(current.current);
    },
    choose(id: string, select: (id: string) => void) {
      if (
        !opened ||
        current.current !== opened ||
        !context.current.active ||
        context.current.contextKey !== contextKey ||
        !opened.annotations.some((item) => item.id === id)
      )
        return;
      dismiss();
      select(id);
    },
  };
}

export function AnnotationHitPicker({
  menu,
  selectedId,
  disabled,
  onSelect,
  onDismiss,
}: {
  menu: AnnotationHits;
  selectedId: string | null;
  disabled: boolean;
  onSelect: (id: string) => void;
  onDismiss: () => void;
}) {
  const root = useRef<HTMLElement>(null);
  const [placement, setPlacement] = useState({ left: menu.point.x, top: menu.point.y });
  useLayoutEffect(() => {
    const bounds = root.current?.getBoundingClientRect();
    if (!bounds) return;
    const left = Math.max(8, Math.min(menu.point.x + 8, window.innerWidth - bounds.width - 8));
    const top = Math.max(8, Math.min(menu.point.y + 8, window.innerHeight - bounds.height - 8));
    setPlacement({ left, top });
    root.current
      ?.querySelector<HTMLButtonElement>('[data-hit-choice]:not(:disabled)')
      ?.focus({ preventScroll: true });
  }, [menu]);
  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) onDismiss();
    };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [onDismiss]);
  return (
    <section
      ref={root}
      role="dialog"
      aria-label="选择重叠标注"
      className="annotation-hit-picker"
      style={placement}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          onDismiss();
        }
      }}
    >
      <header>
        <strong>
          此处有 {menu.annotations.length} 条标注 · 第 {menu.page} 页
        </strong>
        <button
          type="button"
          className="text-button"
          aria-label="关闭重叠标注列表"
          onClick={onDismiss}
        >
          ×
        </button>
      </header>
      <p className="muted">选择要查看或编辑的标注。</p>
      {menu.annotations.map((annotation) => (
        <button
          type="button"
          key={annotation.id}
          data-hit-choice={annotation.id}
          className="annotation-hit-choice"
          aria-pressed={selectedId === annotation.id}
          disabled={disabled}
          onPointerDown={(event) => {
            if (event.button === 0) event.preventDefault();
          }}
          onClick={() => onSelect(annotation.id)}
        >
          <span className="annotation-hit-label">
            <span
              className="annotation-hit-color"
              style={{ backgroundColor: annotation.color }}
              aria-hidden="true"
            />
            <span>
              p.{positionPageLabel(annotation.position)} ·{' '}
              {HIGHLIGHT_COLORS.find((item) => item.color === annotation.color)?.label ||
                '自定义颜色'}
            </span>
            {!!annotation.xuntu_text_source && <span>机器文字 · 未核验</span>}
          </span>
          <span className="annotation-hit-excerpt">
            {annotation.type === 'image'
              ? '原文区域 · 无文字摘录'
              : annotation.text || '无文字摘录'}
          </span>
          <span className="annotation-hit-comment">
            {annotation.comment ? `批注：${annotation.comment}` : '无批注'}
          </span>
        </button>
      ))}
    </section>
  );
}
