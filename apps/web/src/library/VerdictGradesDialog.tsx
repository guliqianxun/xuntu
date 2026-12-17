import { useState } from 'react';
import { saveVerdictGrades, type VerdictGrade } from '../critique/critique';
import { LibraryDialog } from './LibraryDialog';

/** A row being edited; `id` only keys the row, a new grade is sent with key ''. */
type Draft = VerdictGrade & { id: string };

const natureOf = (grade: VerdictGrade) =>
  grade.negative ? 'problem' : grade.reference_only ? 'tool' : 'grade';

/** The user's own grades: the seal's character, its name, and what it does to the document. */
export function VerdictGradesDialog({
  grades,
  onClose,
}: {
  grades: VerdictGrade[];
  onClose: () => void;
}) {
  const [drafts, setDrafts] = useState<Draft[]>(() =>
    grades.map((grade) => ({ ...grade, id: grade.key })),
  );
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const edit = (id: string, change: Partial<VerdictGrade>) =>
    setDrafts((rows) => rows.map((row) => (row.id === id ? { ...row, ...change } : row)));
  const ready = drafts.length > 0 && drafts.every((row) => row.seal.trim() && row.label.trim());

  async function save() {
    setBusy(true);
    setError('');
    try {
      await saveVerdictGrades(
        drafts.map(({ key, seal, label, negative, reference_only }) => ({
          key,
          seal: seal.trim(),
          label: label.trim(),
          negative,
          reference_only,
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
    <LibraryDialog title="判定等级" busy={busy} onClose={onClose}>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <p className="muted">
          印章一个字，名称自己起。算作「问题」的等级会让文档进入「问题文献」，寻之检索与多篇对比默认略过；
          算作「工具」的仍能搜到，但寻之只拿它查用，不当论据。
        </p>
        <ul className="verdict-grade-rows">
          {drafts.map((row) => (
            <li key={row.id}>
              <input
                className="verdict-grade-seal"
                aria-label="印章字"
                required
                maxLength={1}
                value={row.seal}
                disabled={busy}
                onChange={(event) => edit(row.id, { seal: event.target.value })}
              />
              <input
                aria-label="等级名称"
                placeholder="名称"
                required
                maxLength={12}
                value={row.label}
                disabled={busy}
                onChange={(event) => edit(row.id, { label: event.target.value })}
              />
              <select
                aria-label="等级性质"
                value={natureOf(row)}
                disabled={busy}
                onChange={(event) =>
                  edit(row.id, {
                    negative: event.target.value === 'problem',
                    reference_only: event.target.value === 'tool',
                  })
                }
              >
                <option value="grade">评价</option>
                <option value="tool">工具</option>
                <option value="problem">问题</option>
              </select>
              <button
                type="button"
                className="button"
                aria-label={`删除等级「${row.label || row.seal}」`}
                disabled={busy || drafts.length === 1}
                onClick={() => setDrafts((rows) => rows.filter((item) => item.id !== row.id))}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
        {drafts.length < 8 && (
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() =>
              setDrafts((rows) => [
                ...rows,
                {
                  id: crypto.randomUUID(),
                  key: '',
                  seal: '',
                  label: '',
                  negative: false,
                  reference_only: false,
                },
              ])
            }
          >
            ＋ 添加等级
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
    </LibraryDialog>
  );
}
