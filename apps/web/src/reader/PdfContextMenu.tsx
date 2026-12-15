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
  onLinkSelectionToGuide: (createClaim?: boolean) => void;
  onCaptureSelectionToInbox?: () => void;
  onCopySelectionText: (text: string) => void;
  onPatchAnnotation: (id: string, patch: HighlightPatch) => void;
  onLinkAnnotationToGuide: (annotation: NativeAnnotation, createClaim?: boolean) => void;
  onCaptureAnnotationToInbox?: (annotation: NativeAnnotation) => void;
  onFocusAnnotationComment: (annotation: NativeAnnotation) => void;
  /** 朱批: ✗ 错 / ？ 疑 straight onto the highlight. */
  onMarkProblem?: (annotation: NativeAnnotation, severity: ProblemSeverity) => void;
  onDeleteAnnotation: (id: string) => void;
  onDismiss: () => void;
};

export function PdfContextMenu({
  menu,
  document: annotationDoc,
  disabled,
  onSelectActiveAnnotation,
  onCreateHighlight,
  onUpdateHighlightRange,
  onLinkSelectionToGuide,
  onCaptureSelectionToInbox,
  onCopySelectionText,
  onPatchAnnotation,
  onLinkAnnotationToGuide,
  onCaptureAnnotationToInbox,
  onFocusAnnotationComment,
  onMarkProblem,
  onDeleteAnnotation,
  onDismiss,
}: Props) {
  const root = useRef<HTMLDivElement>(null);
  const [placement, setPlacement] = useState({ left: menu.point.x, top: menu.point.y });
  const [synthesisOpen, setSynthesisOpen] = useState(false);
  const [flipSubmenuLeft, setFlipSubmenuLeft] = useState(false);

  useLayoutEffect(() => {
    const bounds = root.current?.getBoundingClientRect();
    if (!bounds) return;
    const next = clampContextMenuPlacement(
      menu.point,
      { width: bounds.width, height: bounds.height },
      { width: window.innerWidth, height: window.innerHeight },
    );
    setPlacement(next);
    setFlipSubmenuLeft(next.left + bounds.width + 176 > window.innerWidth);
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

        <div
          className="pdf-context-swatches"
          role="group"
          aria-label="创建高亮颜色"
          onPointerEnter={() => setSynthesisOpen(false)}
        >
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
            onPointerEnter={() => setSynthesisOpen(false)}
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
          onPointerEnter={() => setSynthesisOpen(false)}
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
          onPointerEnter={() => setSynthesisOpen(false)}
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => {
            onDismiss();
            onCopySelectionText(fullText);
          }}
        >
          <span>复制文字</span>
        </button>

        <div className="pdf-context-divider" role="separator" />

        <div className="pdf-context-submenu-anchor" onPointerEnter={() => setSynthesisOpen(true)}>
          <button
            type="button"
            role="menuitem"
            aria-haspopup="menu"
            aria-expanded={synthesisOpen}
            className={`pdf-context-item ${synthesisOpen ? 'is-open' : ''}`}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => setSynthesisOpen((value) => !value)}
          >
            <span>送入梳理</span>
            <span className="pdf-context-chevron" aria-hidden="true">
              ▸
            </span>
          </button>
          {synthesisOpen && (
            <div
              role="menu"
              aria-label="梳理操作"
              className={`pdf-context-submenu ${flipSubmenuLeft ? 'is-flip-left' : ''}`}
            >
              {onCaptureSelectionToInbox && (
                <button
                  type="button"
                  role="menuitem"
                  className="pdf-context-item"
                  onPointerDown={(event) => event.preventDefault()}
                  onClick={() => {
                    onDismiss();
                    onCaptureSelectionToInbox();
                  }}
                >
                  收入 L0 收件箱
                </button>
              )}
              <button
                type="button"
                role="menuitem"
                className="pdf-context-item"
                onPointerDown={(event) => event.preventDefault()}
                onClick={() => {
                  onDismiss();
                  onLinkSelectionToGuide(false);
                }}
              >
                送入待关联原文
              </button>
              <button
                type="button"
                role="menuitem"
                className="pdf-context-item"
                onPointerDown={(event) => event.preventDefault()}
                onClick={() => {
                  onDismiss();
                  onLinkSelectionToGuide(true);
                }}
              >
                新建论点并关联
              </button>
            </div>
          )}
        </div>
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
        <div
          className="pdf-context-overlap-tabs"
          role="group"
          aria-label="切换重叠标注"
          onPointerEnter={() => setSynthesisOpen(false)}
        >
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

      <div
        className="pdf-context-swatches"
        role="group"
        aria-label="修改标注颜色"
        onPointerEnter={() => setSynthesisOpen(false)}
      >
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
        onPointerEnter={() => setSynthesisOpen(false)}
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
          onPointerEnter={() => setSynthesisOpen(false)}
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
            onPointerEnter={() => setSynthesisOpen(false)}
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

      <div className="pdf-context-submenu-anchor" onPointerEnter={() => setSynthesisOpen(true)}>
        <button
          type="button"
          role="menuitem"
          aria-haspopup="menu"
          aria-expanded={synthesisOpen}
          className={`pdf-context-item ${synthesisOpen ? 'is-open' : ''}`}
          onClick={() => setSynthesisOpen((value) => !value)}
        >
          <span>送入梳理</span>
          <span className="pdf-context-chevron" aria-hidden="true">
            ▸
          </span>
        </button>
        {synthesisOpen && (
          <div
            role="menu"
            aria-label="标注梳理操作"
            className={`pdf-context-submenu ${flipSubmenuLeft ? 'is-flip-left' : ''}`}
          >
            {onCaptureAnnotationToInbox && (
              <button
                type="button"
                role="menuitem"
                className="pdf-context-item"
                onClick={() => {
                  onDismiss();
                  onCaptureAnnotationToInbox(target);
                }}
              >
                收入 L0 收件箱
              </button>
            )}
            <button
              type="button"
              role="menuitem"
              className="pdf-context-item"
              onClick={() => {
                onDismiss();
                onLinkAnnotationToGuide(target, false);
              }}
            >
              关联到梳理框架
            </button>
            <button
              type="button"
              role="menuitem"
              className="pdf-context-item"
              onClick={() => {
                onDismiss();
                onLinkAnnotationToGuide(target, true);
              }}
            >
              升格为新论点
            </button>
          </div>
        )}
      </div>

      <div className="pdf-context-divider" role="separator" />

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item is-danger"
        disabled={!deletable}
        title={policy?.deleteDisabledReason || `删除此${kindLabel}（不影响已锁定的证据锚点）`}
        onPointerEnter={() => setSynthesisOpen(false)}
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
