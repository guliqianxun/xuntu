import { SEVERITY_MARKS, type ProblemSeverity } from '../critique/critique';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import { clampContextMenuPlacement } from './pdf-context-menu-state';
import type { WebContextMenuModel, WebSelectionDraft } from './web-article-selection';
import type { WebHighlight } from './web-article-state';

export function WebSelectionPopover({
  selection,
  busy,
  onCreateHighlight,
  onCopy,
  onTranslate,
  onLookup,
  onCaptureInbox,
  onSendToGuide,
  onDismiss,
  gloss,
}: {
  selection: WebSelectionDraft;
  busy: boolean;
  onCreateHighlight: (color: string, openComment?: boolean) => void;
  onCopy: () => void;
  onTranslate: () => void;
  onLookup: () => void;
  onCaptureInbox: () => void;
  onSendToGuide: () => void;
  onDismiss: () => void;
  /** The translation shown under the buttons. */
  gloss?: ReactNode;
}) {
  return (
    <div
      className="paper-reader-selection web-selection-popover"
      aria-label="当前文字选区"
      style={selection.placement ? { ...selection.placement, bottom: 'auto' } : undefined}
    >
      {selection.lineRange && (
        <span className="selection-pill-meta">
          代码块选区 · L{selection.lineRange[0]}-{selection.lineRange[1]}
        </span>
      )}
      <div className="selection-pill-row">
        <div className="highlight-colors">
          {HIGHLIGHT_COLORS.map(({ label, color }) => (
            <button
              key={color}
              type="button"
              aria-label={`创建${label}高亮`}
              title={`创建${label}高亮${color === HIGHLIGHT_COLORS[0].color ? '（H）' : ''}`}
              style={{ backgroundColor: color }}
              disabled={busy}
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => onCreateHighlight(color)}
            />
          ))}
        </div>
        <span className="selection-pill-divider" aria-hidden="true" />
        <button
          type="button"
          className="selection-pill-btn"
          title="翻译选中的词或句（T）"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onTranslate()}
        >
          译
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="查它在本文和本库里的出处（F）"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onLookup()}
        >
          查
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="高亮并添加批注（Enter）"
          disabled={busy}
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onCreateHighlight(HIGHLIGHT_COLORS[0].color, true)}
        >
          批注
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="复制选中文字"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onCopy()}
        >
          复制
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="收入 L0 原子收件箱"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onCaptureInbox()}
        >
          收入 L0
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="送入右侧梳理面板（右键选区可新建论点）"
          onPointerDown={(event) => event.preventDefault()}
          onClick={() => onSendToGuide()}
        >
          送入梳理
        </button>
        <button
          type="button"
          className="selection-pill-close"
          aria-label="取消选区"
          title="取消选区（Esc）"
          onClick={() => onDismiss()}
        >
          ×
        </button>
      </div>
      {gloss}
    </div>
  );
}

export function WebContextMenu({
  menu,
  highlight,
  disabled,
  onCreateHighlight,
  onCopyText,
  onCaptureInbox,
  onSendToGuide,
  onUpdateColor,
  onFocusComment,
  onMarkProblem,
  onDeleteHighlight,
  onDismiss,
}: {
  menu: WebContextMenuModel;
  highlight: WebHighlight | null;
  disabled: boolean;
  onCreateHighlight: (color: string, openComment?: boolean) => void;
  onCopyText: () => void;
  onCaptureInbox: () => void;
  onSendToGuide: (createClaim: boolean) => void;
  onUpdateColor: (id: string, color: string) => void;
  onFocusComment: (id: string) => void;
  onMarkProblem?: (highlight: WebHighlight, severity: ProblemSeverity) => void;
  onDeleteHighlight: (id: string) => void;
  onDismiss: () => void;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const [placement, setPlacement] = useState({ left: menu.point.x, top: menu.point.y });
  const [synthesisOpen, setSynthesisOpen] = useState(false);
  const [flipSubmenuLeft, setFlipSubmenuLeft] = useState(false);

  useEffect(() => {
    setSynthesisOpen(false);
    const bounds = rootRef.current?.getBoundingClientRect();
    if (!bounds) return;
    const next = clampContextMenuPlacement(
      menu.point,
      { width: bounds.width, height: bounds.height },
      { width: window.innerWidth, height: window.innerHeight },
    );
    setPlacement(next);
    setFlipSubmenuLeft(next.left + bounds.width + 176 > window.innerWidth);
    rootRef.current
      ?.querySelector<HTMLButtonElement>('button:not(:disabled)')
      ?.focus({ preventScroll: true });
  }, [menu]);

  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) {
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

  if (menu.kind === 'annotation' && !highlight) return null;

  return (
    <div
      ref={rootRef}
      role="menu"
      aria-label={menu.kind === 'selection' ? '选区右键菜单' : '高亮右键菜单'}
      className="pdf-context-menu"
      style={placement}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div
        className="pdf-context-swatches"
        role="group"
        aria-label={menu.kind === 'selection' ? '创建高亮颜色' : '更改高亮颜色'}
        onPointerEnter={() => setSynthesisOpen(false)}
      >
        {HIGHLIGHT_COLORS.map(({ label, color }) => (
          <button
            key={color}
            type="button"
            className="pdf-context-swatch"
            aria-label={menu.kind === 'selection' ? `创建${label}高亮` : `设为${label}`}
            title={menu.kind === 'selection' ? `创建${label}高亮` : `设为${label}`}
            aria-pressed={menu.kind === 'annotation' && highlight?.color.toLowerCase() === color}
            style={{ backgroundColor: color }}
            disabled={disabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              onDismiss();
              if (menu.kind === 'selection') {
                onCreateHighlight(color);
              } else if (highlight) {
                onUpdateColor(highlight.id, color);
              }
            }}
          />
        ))}
      </div>

      <div className="pdf-context-divider" role="separator" />

      {menu.kind === 'selection' ? (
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
      ) : (
        highlight && (
          <button
            type="button"
            role="menuitem"
            className="pdf-context-item"
            disabled={disabled}
            onPointerEnter={() => setSynthesisOpen(false)}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              onDismiss();
              onFocusComment(highlight.id);
            }}
          >
            <span>编辑批注</span>
          </button>
        )
      )}

      <button
        type="button"
        role="menuitem"
        className="pdf-context-item"
        onPointerEnter={() => setSynthesisOpen(false)}
        onPointerDown={(event) => event.preventDefault()}
        onClick={() => {
          onDismiss();
          onCopyText();
        }}
      >
        <span>{menu.kind === 'selection' ? '复制文字' : '复制高亮文字'}</span>
      </button>

      {menu.kind === 'annotation' &&
        highlight &&
        onMarkProblem &&
        (Object.keys(SEVERITY_MARKS) as ProblemSeverity[]).map((severity) => (
          <button
            key={severity}
            type="button"
            role="menuitem"
            className="pdf-context-item"
            onPointerEnter={() => setSynthesisOpen(false)}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              onDismiss();
              onMarkProblem(highlight, severity);
            }}
          >
            <span>
              <b className="zhu-ink">{SEVERITY_MARKS[severity].mark}</b>{' '}
              {SEVERITY_MARKS[severity].label}
            </span>
          </button>
        ))}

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
            <button
              type="button"
              role="menuitem"
              className="pdf-context-item"
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => {
                onDismiss();
                onCaptureInbox();
              }}
            >
              收入 L0 收件箱
            </button>
            <button
              type="button"
              role="menuitem"
              className="pdf-context-item"
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => {
                onDismiss();
                onSendToGuide(false);
              }}
            >
              关联到框架
            </button>
            <button
              type="button"
              role="menuitem"
              className="pdf-context-item is-accent"
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => {
                onDismiss();
                onSendToGuide(true);
              }}
            >
              {menu.kind === 'selection' ? '新建论点' : '升格为论点'}
            </button>
          </div>
        )}
      </div>

      {menu.kind === 'annotation' && highlight && (
        <>
          <div className="pdf-context-divider" role="separator" />
          <button
            type="button"
            role="menuitem"
            className="pdf-context-item is-danger"
            disabled={disabled}
            onPointerEnter={() => setSynthesisOpen(false)}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() => {
              onDismiss();
              onDeleteHighlight(highlight.id);
            }}
          >
            <span>删除高亮</span>
          </button>
        </>
      )}
    </div>
  );
}
