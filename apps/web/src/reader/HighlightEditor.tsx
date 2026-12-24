import type { Ref } from 'react';
import { positionPageLabel } from './pdf-positions.mjs';
import { HIGHLIGHT_COLORS, type HighlightPatch } from './highlight-editor-state';
import type { NativeAnnotation } from './paper-reader-state';

type Props = {
  annotation: NativeAnnotation;
  commentRef?: Ref<HTMLTextAreaElement>;
  /** A save or a read is running. */
  busy: boolean;
  conflict?: boolean;
  readOnlyReason?: string | null;
  deleteDisabledReason?: string | null;
  onChange: (id: string, patch: HighlightPatch) => void;
  onDelete: (id: string) => void;
  onBlur?: () => void;
};

/** The parent owns every comment keystroke, draft recovery and save request. */
export function HighlightEditor({
  annotation,
  commentRef,
  busy,
  conflict = false,
  readOnlyReason,
  deleteDisabledReason,
  onChange,
  onDelete,
  onBlur,
}: Props) {
  const locked = busy || conflict;
  const disabled = locked || !!readOnlyReason;
  const area = annotation.type === 'image';
  const label = area ? '区域标注' : '高亮';
  return (
    <section
      className="highlight-editor"
      aria-label={`编辑当前${label}`}
      onBlur={(event) => {
        // Internal color/delete actions save the latest controlled comment too.
        // Starting a save before their click would disable the intended action.
        // Locked, nothing was typed here: a save now would only cross the one (or the read) running.
        if (!locked && !event.currentTarget.contains(event.relatedTarget)) onBlur?.();
      }}
    >
      <p>
        {area ? '原文区域' : '原文摘录'} · 第 {positionPageLabel(annotation.position)} 页
      </p>
      {area ? (
        <p className="muted">无文字摘录；此标注保存原文区域的位置。</p>
      ) : (
        <blockquote>{annotation.text || '没有文字摘录'}</blockquote>
      )}
      <fieldset disabled={disabled}>
        <legend>{label}颜色</legend>
        <div className="actions">
          {HIGHLIGHT_COLORS.map(({ label: colorLabel, color }) => (
            <button
              key={color}
              type="button"
              aria-label={`改为${colorLabel}${label}`}
              aria-pressed={annotation.color.toLowerCase() === color}
              onClick={() => onChange(annotation.id, { color })}
            >
              <span aria-hidden="true" style={{ color }}>
                ●
              </span>{' '}
              {colorLabel}
            </button>
          ))}
        </div>
      </fieldset>
      <label>
        我的批注
        <textarea
          ref={commentRef}
          aria-label={`当前${label}的批注`}
          rows={3}
          value={annotation.comment || ''}
          // Not `disabled` while saving: that would drop the caret on the page.
          disabled={!!readOnlyReason}
          readOnly={locked}
          aria-busy={busy}
          onChange={(event) => onChange(annotation.id, { comment: event.target.value })}
          placeholder="记录自己的解释或疑问；上方原文保持不变"
        />
      </label>
      <p className="muted">删除{label}不影响已锁定的出处与已保存的笔记。</p>
      {readOnlyReason && <p role="status">{readOnlyReason}</p>}
      {!readOnlyReason && deleteDisabledReason && <p role="status">{deleteDisabledReason}</p>}
      <button
        className="text-button"
        type="button"
        disabled={disabled || !!deleteDisabledReason}
        title="删除当前标注（阅读区内 Delete / Backspace；编辑文字时无效）"
        onClick={() => onDelete(annotation.id)}
      >
        {`删除${label}`}
      </button>
    </section>
  );
}
