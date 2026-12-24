import { SEVERITY_MARKS, type ProblemSeverity } from '../critique/critique';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  HIGHLIGHT_COLORS,
  annotationEditPolicy,
  type HighlightPatch,
} from './highlight-editor-state';
import { clampContextMenuPlacement, type PdfContextMenuModel } from './pdf-context-menu-state';
import type { AnnotationDocument, NativeAnnotation, SelectionExcerpt } from './paper-reader-state';
import './pdf-context-menu.css';

type Props = {
  menu: PdfContextMenuModel;
  document: AnnotationDocument | null;
  disabled: boolean;
  onSelectActiveAnnotation: (id: string) => void;
  onCreateHighlight: (color: string, openComment?: boolean) => void;
  onUpdateHighlightRange: (targetId: string, excerpt: SelectionExcerpt) => void;
  onClaimSelection: () => void;
  onCopySelectionText: (text: string) => void;
  onPatchAnnotation: (id: string, patch: HighlightPatch) => void;
  onLinkAnnotation: (annotation: NativeAnnotation) => void;
  onClaimAnnotation: (annotation: NativeAnnotation) => void;
  onFocusAnnotationComment: (annotation: NativeAnnotation) => void;
  /** 朱批: ✗ 错 / ？ 疑 straight onto the highlight. */
  onMarkProblem?: (annotation: NativeAnnotation, severity: ProblemSeverity) => void;
  onDeleteAnnotation: (id: string) => void;
  /** 「送入专题画布…」 (#54): a selection is kept as a highlight first. */
  onSendToCanvas?: (at: { x: number; y: number }, annotation: NativeAnnotation | null) => void;
  onDismiss: () => void;
};

export function PdfContextMenu({
  menu,
  document: annotationDoc,
  disabled,
  onSelectActiveAnnotation,
  onCreateHighlight,
  onUpdateHighlightRange,
  onClaimSelection,
  onCopySelectionText,
  onPatchAnnotation,
  onLinkAnnotation,
  onClaimAnnotation,
  onFocusAnnotationComment,
  onMarkProblem,
  onDeleteAnnotation,
  onSendToCanvas,
  onDismiss,
}: Props) {
  const root = useRef<HTMLDivElement>(null);
  const [placement, setPlacement] = useState({ left: menu.point.x, top: menu.point.y });

  useLayoutEffect(() => {
    const bounds = root.current?.getBoundingClientRect();
    if (!bounds) return;
    const next = clampContextMenuPlacement(
      menu.point,
      { width: bounds.width, height: bounds.height },
      { width: window.innerWidth, height: window.innerHeight },
    );
    setPlacement(next);
    root.current
      ?.querySelector<HTMLButtonElement>('button:not(:disabled)')
      ?.focus({ preventScroll: true });
  }, [menu]);

  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) {
        onDismiss();
      }
    };
    const keyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onDismiss();
      }
    };
    window.document.addEventListener('pointerdown', outside);
    window.document.addEventListener('keydown', keyDown, true);
    return () => {
      window.document.removeEventListener('pointerdown', outside);
      window.document.removeEventListener('keydown', keyDown, true);
    };
  }, [onDismiss]);

  if (menu.kind === 'selection') {
    const fullText = menu.excerpts.map((part) => part.text).join('\n');
    const hasSpecialNotice =
      menu.excerpts.length > 1 || Boolean(menu.excerpts[0]?.xuntu_text_source);
    return (
      <div
        ref={root}
        role="menu"
        aria-label="PDF 选区右键菜单"
        className="pdf-context-menu"
        style={placement}
        onContextMenu={(event) => event.preventDefault()}
      >
        {hasSpecialNotice && (
          <div className="pdf-context-badge">
            {menu.excerpts.length > 1
              ? `跨页选区 · ${menu.excerpts.length} 段`
              : '机器文字选区 · 未核验'}
          </div>
        )}

        <div className="pdf-context-swatches" role="group" aria-label="创建高亮颜色">
          {HIGHLIGHT_COLORS.map(({ label, color }) => (
            <button
              key={color}
              type="button"
              className="pdf-context-swatch"
              aria-label={`创建${label}高亮`}
              title={`创建${label}高亮`}
              style={{ backgroundColor: color }}
              disabled={disabled}
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => {
                onDismiss();
                onCreateHighlight(color);
              }}
            />
          ))}
        </div>

        <div className="pdf-context-divider" role="separator" />

        {menu.rangeUpdate && (
          <button
            type="button"
            role="menuitem"
            className="pdf-context-item is-accent"
            disabled={disabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              const targetId = menu.rangeUpdate!.annotation.id;
              const excerpt = menu.excerpts[0];
              onDismiss();
              onUpdateHighlightRange(targetId, excerpt);
            }}
          >
            {menu.rangeUpdate.label}
          </button>
        )}

        <button
          type="button"
          role="menuitem"
          className="pdf-context-item"
          disabled={disabled}
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => {
            onDismiss();
            onCreateHighlight(HIGHLIGHT_COLORS[0].color, true);
          }}
        >
          <span>高亮并批注</span>
          <kbd>Enter</kbd>
        </button>

        <button
          type="button"
          role="menuitem"
          className="pdf-context-item"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => {
            onDismiss();
            onCopySelectionText(fullText);
          }}
        >
          <span>复制文字</span>
        </button>

        <div className="pdf-context-divider" role="separator" />

        <button
          type="button"
          role="menuitem"
          className="pdf-context-item"
          title="高亮这段原文，并以它为依据新建论点"
          disabled={disabled}
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => {
            onDismiss();
            onClaimSelection();
          }}
        >
          <span>新建论点</span>
        </button>
        {onSendToCanvas && (
          <button
            type="button"
            role="menuitem"
            className="pdf-context-item"
            title="高亮这段原文，再把这条高亮送入专题画布"
            disabled={disabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              onSendToCanvas({ x: placement.left, y: placement.top }, null);
              onDismiss();
            }}
          >
            <span>送入专题画布…</span>
          </button>
        )}
      </div>
    );
  }

  const target = menu.annotations.find((item) => item.id === menu.activeId) || menu.annotations[0];
  const policy = annotationDoc ? annotationEditPolicy(annotationDoc, target.id) : null;
  const editable = !disabled && !policy?.readOnlyReason;
  const deletable = editable && !policy?.deleteDisabledReason;
  const isArea = target.type === 'image';
  const kindLabel = isArea ? '区域标注' : '高亮';
  const quoteText = (target.text || '').trim();

  return (
    <div
      ref={root}
      role="menu"
      aria-label={`编辑${kindLabel}右键菜单`}
      className="pdf-context-menu"
      style={placement}
      onContextMenu={(event) => event.preventDefault()}
    >
      {menu.annotations.length > 1 && (
        <div className="pdf-context-overlap-tabs" role="group" aria-label="切换重叠标注">
          {menu.annotations.map((item, idx) => (
            <button
              key={item.id}
              type="button"
              aria-pressed={item.id === target.id}
              onClick={() => onSelectActiveAnnotation(item.id)}
            >
              标注 {idx + 1}
            </button>
          ))}
        </div>
      )}

      <div className="pdf-context-swatches" role="group" aria-label="修改标注颜色">
        {HIGHLIGHT_COLORS.map(({ label, color }) => (
          <button
            key={color}
            type="button"
            className="pdf-context-swatch"
            aria-label={`改为${label}`}
            aria-pressed={target.color.toLowerCase() === color}
            title={`改为${label}`}
            style={{ backgroundColor: color }}
            disabled={!editable}
            onClick={() => {
              onDismiss();
              onPatchAnnotation(target.id, { color });
            }}
          />
        ))}
      </div>

      <div className="pdf-context-divider" role="separator" />

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item"
        disabled={!editable}
        onClick={() => {
          onDismiss();
          onFocusAnnotationComment(target);
        }}
      >
        <span>{target.comment ? '编辑批注' : '添加批注'}</span>
      </button>

      {quoteText && (
        <button
          type="button"
          role="menuitem"
          className="pdf-context-item"
          onClick={() => {
            onDismiss();
            onCopySelectionText(quoteText);
          }}
        >
          <span>复制摘录文字</span>
        </button>
      )}

      {onMarkProblem &&
        (Object.keys(SEVERITY_MARKS) as ProblemSeverity[]).map((severity) => (
          <button
            key={severity}
            type="button"
            role="menuitem"
            className="pdf-context-item"
            onClick={() => {
              onDismiss();
              onMarkProblem(target, severity);
            }}
          >
            <span>
              <b className="zhu-ink">{SEVERITY_MARKS[severity].mark}</b>{' '}
              {SEVERITY_MARKS[severity].label}
            </span>
          </button>
        ))}

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item"
        onClick={() => {
          onDismiss();
          onLinkAnnotation(target);
        }}
      >
        <span>关联到框架</span>
      </button>

      {onSendToCanvas && (
        <button
          type="button"
          role="menuitem"
          className="pdf-context-item"
          onClick={() => {
            onSendToCanvas({ x: placement.left, y: placement.top }, target);
            onDismiss();
          }}
        >
          <span>送入专题画布…</span>
        </button>
      )}

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item"
        onClick={() => {
          onDismiss();
          onClaimAnnotation(target);
        }}
      >
        <span>升格为论点</span>
      </button>

      <div className="pdf-context-divider" role="separator" />

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item is-danger"
        disabled={!deletable}
        title={policy?.deleteDisabledReason || `删除此${kindLabel}（不影响已锁定的出处）`}
        onClick={() => {
          onDismiss();
          onDeleteAnnotation(target.id);
        }}
      >
        <span>删除{kindLabel}</span>
        <kbd>Del</kbd>
      </button>
    </div>
  );
}
