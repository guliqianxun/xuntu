import { useRef, useState, type ReactNode } from 'react';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import type { SelectionExcerpt } from './paper-reader-state';

/** Floating action pill for the live text selection in the PDF pane. */
export function PdfSelectionPill({
  excerpt,
  selectionPlacement,
  disabled,
  canUpdateRange,
  onCreateHighlight,
  onComment,
  onUpdateRange,
  onCopy,
  onTranslate,
  onLookup,
  onDismiss,
  gloss,
}: {
  excerpt: SelectionExcerpt[];
  selectionPlacement: { left: number; top: number } | null;
  disabled: boolean;
  canUpdateRange: boolean;
  onCreateHighlight: (color: string) => void;
  onComment: () => void;
  onUpdateRange: () => void;
  onCopy: () => void;
  onTranslate: () => void;
  onLookup: () => void;
  onDismiss: () => void;
  /** 分开: the translation shown under the buttons. */
  gloss?: ReactNode;
}) {
  return (
    <div
      className="paper-reader-selection"
      aria-label="当前文字选区"
      style={selectionPlacement ? { ...selectionPlacement, bottom: 'auto' } : undefined}
    >
      {(excerpt.length > 1 || excerpt[0].xuntu_text_source) && (
        <span className="selection-pill-meta">
          {excerpt.length > 1
            ? `跨页选区 · ${excerpt.length} 段（将保存为 ${excerpt.length} 条标注）`
            : '机器文字选区 · 未核验'}
        </span>
      )}
      <div className="selection-pill-row">
        <div className="highlight-colors">
          {HIGHLIGHT_COLORS.map(({ label, color }, index) => (
            <button
              key={color}
              type="button"
              aria-label={`创建${label}高亮`}
              title={`创建${label}高亮（${index === 0 ? 'H / 1' : String(index + 1)}）`}
              style={{ backgroundColor: color }}
              disabled={disabled}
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
          onClick={onTranslate}
        >
          译
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="查它在本文和本库里的出处（F）"
          onPointerDown={(event) => event.preventDefault()}
          onClick={onLookup}
        >
          查
        </button>
        <button
          type="button"
          className="selection-pill-btn"
          title="高亮并添加批注（Enter）"
          disabled={disabled}
          onPointerDown={(event) => event.preventDefault()}
          onClick={onComment}
        >
          {excerpt.length > 1 ? '首条批注' : '批注'}
        </button>
        {canUpdateRange && (
          <button
            type="button"
            className="selection-pill-btn is-accent"
            title="将当前选中的高亮更新为此选区范围"
            disabled={disabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={onUpdateRange}
          >
            更新范围
          </button>
        )}
        <button
          type="button"
          className="selection-pill-btn"
          title="复制选中文字"
          onPointerDown={(event) => event.preventDefault()}
          onClick={onCopy}
        >
          复制
        </button>
        <button
          type="button"
          className="selection-pill-close"
          aria-label="取消选区"
          title="取消选区（Esc）"
          onClick={onDismiss}
        >
          ×
        </button>
      </div>
      {gloss}
    </div>
  );
}

/**
 * The note on a highlight, written under the text it is about while the sidebar is not showing the
 * notes. Leaving the box saves, Esc puts the old note back: the same keys as in web articles.
 */
export function PdfNoteBox({
  placement,
  comment,
  onDraft,
  onClose,
}: {
  placement: { left: number; top: number } | null;
  comment: string;
  /** Every keystroke, so a closed tab does not lose the note. */
  onDraft: (comment: string) => void;
  /** `byKey`: closed from the keyboard, so the page takes the focus back. */
  onClose: (comment: string, byKey: boolean) => void;
}) {
  const [before] = useState(comment);
  const [text, setText] = useState(comment);
  const closed = useRef(false);
  function close(result: string, byKey: boolean) {
    // Closing from the keyboard also takes the focus away, which must not save a second time.
    if (closed.current) return;
    closed.current = true;
    onClose(result, byKey);
  }
  return (
    <div
      className="paper-reader-selection paper-reader-note"
      style={placement ? { ...placement, bottom: 'auto' } : undefined}
    >
      <textarea
        autoFocus
        rows={3}
        aria-label="这条高亮的批注"
        placeholder="写下你的批注…（Ctrl/⌘ + Enter 保存，Esc 取消）"
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          onDraft(event.target.value);
        }}
        onKeyDown={(event) => {
          const save = event.key === 'Enter' && (event.ctrlKey || event.metaKey);
          if (event.nativeEvent.isComposing || (!save && event.key !== 'Escape')) return;
          event.preventDefault();
          event.stopPropagation();
          close(save ? text : before, true);
        }}
        onBlur={() => close(text, false)}
      />
    </div>
  );
}

/** The same selection mirrored in the annotations tab of the sidebar. */
export function SelectionExcerptCard({
  excerpt,
  saveDisabled,
  updateDisabled,
  canUpdateRange,
  onSave,
  onUpdateRange,
  onDismiss,
}: {
  excerpt: SelectionExcerpt[];
  saveDisabled: boolean;
  updateDisabled: boolean;
  canUpdateRange: boolean;
  onSave: () => void;
  onUpdateRange: () => void;
  onDismiss: () => void;
}) {
  return (
    <div className="selection-excerpt">
      <p className="selection-excerpt-preview" title={excerpt.map((part) => part.text).join('\n')}>
        {excerpt.map((part) => part.text).join(' ')}
      </p>
      <div className="selection-excerpt-actions">
        <button
          type="button"
          className="button small primary"
          disabled={saveDisabled}
          onPointerDown={(event) => event.preventDefault()}
          onClick={onSave}
        >
          保存高亮
        </button>
        {canUpdateRange && (
          <button
            type="button"
            className="text-button"
            disabled={updateDisabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={onUpdateRange}
          >
            更新范围
          </button>
        )}
        <button type="button" className="text-button" onClick={onDismiss}>
          取消
        </button>
      </div>
    </div>
  );
}
