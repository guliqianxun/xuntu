import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { MAX_KIND_CHARS } from './topic-canvas';

/**
 * What the reader typed in a field and has not saved yet, null while there is none; the field
 * shows it while there is, else the value on the canvas now. The rule every field on the canvas
 * page follows (#53; maintainer's call of 2026-12-21, after four review rounds of MR !47: no
 * draft that follows the canvas):
 *   - typing changes only the field: not the canvas, not the undo steps, nothing is sent;
 *   - Enter (where it is not a new line), leaving the field (the canvas leaves it as the page
 *     closes), the page going out of sight and the field going away save it once, as `keep` turns it into a value (null: nothing to save), and
 *     only when that differs from the value there is now;
 *   - Escape drops it.
 * Nothing is copied from the canvas into the field: an untouched field has nothing of its own.
 * A save as the page goes reaches the canvas's leaving chain like any other change.
 */
export function useDraft(
  value: string,
  onCommit: (next: string) => void,
  keep: (draft: string) => string | null = (draft) => draft,
) {
  const [draft, setDraft] = useState<string | null>(null);
  const latest = useRef({ draft, value, onCommit, keep });
  latest.current = { draft, value, onCommit, keep };
  const set = (next: string | null) => {
    latest.current.draft = next; // a second commit before the next render finds nothing
    setDraft(next);
  };
  // Reads only `latest` and `setDraft`: the first render's copy is as good as any.
  const commit = () => {
    const { draft: typed, value: there, onCommit: save, keep: shape } = latest.current;
    if (typed === null) return;
    set(null);
    const next = shape(typed);
    if (next !== null && next !== there) save(next);
  };
  useEffect(() => {
    // Out of sight: another tab, another window. (Closing or reloading, `app/saving.ts` takes
    // the focus off the field before it sends what is not saved.)
    const hidden = () => document.visibilityState === 'hidden' && commit();
    document.addEventListener('visibilitychange', hidden);
    return () => {
      document.removeEventListener('visibilitychange', hidden);
      commit();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- see `commit`
  }, []);

  return {
    shown: draft ?? value,
    type: set,
    commit,
    drop: () => set(null),
  };
}

type FieldProps = {
  value: string;
  onCommit: (next: string) => void;
  /** The field is done (it closes itself where the owner shows it only while editing). */
  onClose?: () => void;
};

/**
 * Enter (or Ctrl / ⌘ + Enter where Enter is a new line) saves by leaving the field, except the
 * Enter that picks a word in an input method. Escape drops what was typed, except in a note's
 * text, where it saves and leaves like Ctrl / ⌘ + Enter: a note's text is not thrown away.
 */
function keys(draft: ReturnType<typeof useDraft>, onClose?: () => void, multiline = false) {
  return (event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter' && (!multiline || event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      event.currentTarget.blur();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (multiline) return event.currentTarget.blur();
      draft.drop();
      onClose?.();
    }
  };
}

const trimmed = (draft: string) => draft.trim();

/** The canvas's title in the page header: never empty, at most 200 characters. */
export function CanvasTitleField({ value, onCommit }: FieldProps) {
  const draft = useDraft(value, onCommit, (d) => d.trim().slice(0, 200) || null);
  return (
    <input
      className="topic-canvas-title-input"
      aria-label="画布标题"
      placeholder="画布标题"
      value={draft.shown}
      maxLength={200}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={draft.commit}
      onKeyDown={keys(draft)}
    />
  );
}

/** The two rename fields below share it as a hook (their hooks are its hooks). */
function useRenameField({ value, onCommit, onClose, label }: FieldProps & { label: string }) {
  const draft = useDraft(value, onCommit, trimmed);
  return (
    <input
      autoFocus
      aria-label={label}
      className="topic-card-title-input"
      value={draft.shown}
      maxLength={200}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={() => {
        draft.commit();
        onClose?.();
      }}
      onKeyDown={keys(draft, onClose)}
    />
  );
}

/** A note's title, while it is being renamed. */
export function NoteTitleField(props: FieldProps) {
  return useRenameField({ ...props, label: '便签标题' });
}

/** A frame's title, while it is being renamed. */
export function FrameTitleField(props: FieldProps) {
  return useRenameField({ ...props, label: '框的标题' });
}

/** A note's text, while it is being edited: Markdown, at most 20 000 characters. */
export function NoteBodyField({ value, onCommit, onClose }: FieldProps) {
  const draft = useDraft(value, onCommit, (d) => d.slice(0, 20000));
  return (
    <textarea
      autoFocus
      className="topic-card-editor"
      aria-label="便签内容"
      placeholder="写点什么，支持 Markdown 与公式 $...$（Ctrl / ⌘ + Enter 或 Esc 完成）"
      value={draft.shown}
      maxLength={20000}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={() => {
        draft.commit();
        onClose?.();
      }}
      onKeyDown={keys(draft, onClose, true)}
    />
  );
}

/** A line's label, in the line's editor. */
export function EdgeLabelField({ value, onCommit }: FieldProps) {
  const draft = useDraft(value, onCommit);
  return (
    <input
      aria-label="连线标签"
      placeholder="补充标签…"
      value={draft.shown}
      maxLength={200}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={draft.commit}
      onKeyDown={keys(draft)}
    />
  );
}

/** A kind of line the reader writes; `value` is the line's kind when it is the reader's own. */
export function OwnKindField({ value, onCommit, onClose }: FieldProps) {
  // What cannot be seen does not go in (S12): the server refuses all of Unicode's category C, the
  // zero-width joiner of an emoji too.
  const draft = useDraft(value, onCommit, (d) => d.replace(/\p{C}/gu, '').trim() || null);
  return (
    <input
      autoFocus
      className="topic-own-kind"
      aria-label="自己写的连线类型"
      placeholder={`自己写一个（不超过 ${MAX_KIND_CHARS} 个字）`}
      maxLength={MAX_KIND_CHARS}
      value={draft.shown}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={() => {
        draft.commit();
        onClose?.();
      }}
      onKeyDown={keys(draft, onClose)}
    />
  );
}
