import { useEffect, useState } from 'react';
import { ModalDialog } from '../ui';
import { loadReviewChecks, saveReviewChecks, type ReviewCheck } from './review';
import '../ui/library-dialog.css';

/** A row being edited; `id` only keys the row, a new check is sent with key ''. */
type Draft = ReviewCheck & { id: string };

/** The reader's own checks: a short tag, and a line telling the model what to look for. */
export function ReviewChecksDialog({ onClose }: { onClose: () => void }) {
  const [drafts, setDrafts] = useState<Draft[] | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    loadReviewChecks().then(
      (checks) => live && setDrafts(checks.map((check) => ({ ...check, id: check.key }))),
      (failure: Error) => live && setError(failure.message),
    );
    return () => {
      live = false;
    };
  }, []);
  const edit = (id: string, change: Partial<ReviewCheck>) =>
    setDrafts((rows) => rows && rows.map((row) => (row.id === id ? { ...row, ...change } : row)));
  const ready = !!drafts && drafts.length > 0 && drafts.every((row) => row.label.trim());

  async function save() {
    if (!drafts) return;
    setBusy(true);
    setError('');
    try {
      await saveReviewChecks(
        drafts.map(({ key, label, look_for }) => ({
          key,
          label: label.trim(),
          look_for: look_for.trim(),
        })),
      );
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <ModalDialog title="审读标签" busy={busy} onClose={onClose} className="library-dialog">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <p className="muted">
          审读时模型按这些标签找地方。名字自己起；后面那句告诉它找什么，写得越具体标得越准。
        </p>
        <ul className="verdict-grade-rows review-check-rows">
          {drafts?.map((row) => (
            <li key={row.id}>
              <input
                aria-label="标签"
                placeholder="标签"
                required
                maxLength={12}
                value={row.label}
                disabled={busy}
                onChange={(event) => edit(row.id, { label: event.target.value })}
              />
              <input
                aria-label={`「${row.label || '新标签'}」找什么`}
                placeholder="找什么（一句话）"
                maxLength={200}
                value={row.look_for}
                disabled={busy}
                onChange={(event) => edit(row.id, { look_for: event.target.value })}
              />
              <button
                type="button"
                className="button"
                aria-label={`删除标签「${row.label}」`}
                disabled={busy || drafts.length === 1}
                onClick={() =>
                  setDrafts((rows) => rows && rows.filter((item) => item.id !== row.id))
                }
              >
                ×
              </button>
            </li>
          ))}
        </ul>
        {drafts && drafts.length < 10 && (
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() =>
              setDrafts(
                (rows) =>
                  rows && [...rows, { id: crypto.randomUUID(), key: '', label: '', look_for: '' }],
              )
            }
          >
            ＋ 添加标签
          </button>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <footer>
          <button className="button" type="button" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button className="button primary" disabled={busy || !ready}>
            {busy ? '保存中…' : '保存'}
          </button>
        </footer>
      </form>
    </ModalDialog>
  );
}
