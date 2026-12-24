import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { askSendToCanvas } from '../app/SendToCanvas';
import { Seal } from './Seal';
import {
  KIND_LABELS,
  SEVERITY_MARKS,
  deleteProblem,
  editProblem,
  saveVerdict,
  useVerdictGrades,
  type FocusRequest,
  type PaperCritique,
  type ProblemKind,
} from './critique';
import { ReviewCandidates } from './ReviewCandidates';
import type { Review, ReviewCandidate } from './review';
import type { ReadingSource } from '../guide/reading-guide';
import './critique.css';

/** Enter finishes a handwritten line (Shift+Enter breaks it); blur saves. */
function finishOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
    event.preventDefault();
    event.currentTarget.blur();
  }
}

/**
 * 朱批: the paper's seal (one of the user's grades) and every ✗ / ？ in it, written in vermilion. Each one
 * jumps back to its highlight; the note is edited in place, no dialog.
 */
export function CritiquePanel({
  paperId,
  critique,
  error: loadError,
  focusRequest,
  onJump,
  review,
  onOpenSource,
  saveHighlight,
}: {
  paperId: string;
  critique: PaperCritique | null;
  error: string;
  /** A 朱批 just marked from the highlight menu: its note gets the cursor. */
  focusRequest?: FocusRequest;
  onJump: (highlightId: string) => void;
  /** 审读: candidates a model proposed, waiting for the reader to adopt or dismiss. */
  review: Review;
  onOpenSource: (source: ReadingSource) => void;
  /** Saves a highlight where the candidate points and resolves to its id (null on failure). */
  saveHighlight: (candidate: ReviewCandidate) => Promise<string | null>;
}) {
  const [error, setError] = useState('');
  /** Each edit clears the last edit's error; a failure shows until the next edit. */
  const run = (edit: Promise<unknown>) => {
    setError('');
    edit.catch((failure: Error) => setError(failure.message));
  };
  const list = useRef<HTMLOListElement>(null);
  const focused = useRef(0);
  useEffect(() => {
    if (!focusRequest || focusRequest.seq === focused.current) return;
    const note = list.current?.querySelector<HTMLTextAreaElement>(
      `textarea[data-problem-id="${CSS.escape(focusRequest.id)}"]`,
    );
    // A new 朱批 renders after the reload that follows it; this effect runs again then.
    if (!note) return;
    focused.current = focusRequest.seq;
    note.focus();
  }, [focusRequest, critique]);

  const verdict = critique?.verdict;
  // A grade no longer offered stays on the document it was stamped on, so it can be lifted.
  const offered = useVerdictGrades();
  const grades =
    verdict && !offered.some((grade) => grade.key === verdict.verdict)
      ? [...offered, verdict.grade]
      : offered;
  const problems = critique?.problems ?? [];
  const waiting = review.candidates?.length ?? 0;
  const shownError = error || review.error || loadError;

  return (
    <section className="critique-panel" aria-label="朱批">
      <header className="critique-panel-head">
        <h4>朱批{problems.length > 0 && <small className="muted"> {problems.length}</small>}</h4>
        <div className="critique-seals" role="group" aria-label="整篇判定">
          {grades.map((grade) => {
            const pressed = verdict?.verdict === grade.key;
            return (
              <button
                key={grade.key}
                type="button"
                className="critique-seal-button"
                aria-pressed={pressed}
                disabled={!critique}
                title={pressed ? `撤销「${grade.label}」` : grade.label}
                onClick={() => run(saveVerdict(paperId, { verdict: pressed ? null : grade.key }))}
              >
                <Seal grade={grade} />
              </button>
            );
          })}
        </div>
      </header>
      {verdict && (
        <textarea
          key={verdict.verdict}
          className="critique-ink"
          aria-label="判语"
          placeholder="判语…"
          rows={1}
          maxLength={500}
          defaultValue={verdict.reason}
          onKeyDown={finishOnEnter}
          onBlur={(event) => {
            const reason = event.currentTarget.value.trim();
            if (reason !== verdict.reason) run(saveVerdict(paperId, { reason }));
          }}
        />
      )}
      {shownError && (
        <p className="error" role="alert">
          {shownError}
        </p>
      )}
      <ReviewCandidates review={review} onOpenSource={onOpenSource} saveHighlight={saveHighlight} />
      {critique && problems.length === 0 && waiting === 0 && (
        <p className="critique-empty">
          在高亮上右键 →「✗ 错」或「？ 疑」，朱笔就落在原文上；或先让模型审读一遍，再逐条裁决。
        </p>
      )}
      <ol ref={list} className="critique-list">
        {problems.map((problem) => {
          const mark = SEVERITY_MARKS[problem.severity];
          return (
            <li key={problem.id} className="critique-item">
              <div className="critique-item-head">
                <button
                  type="button"
                  className="critique-mark"
                  aria-label={`${mark.label}，点击改为${problem.severity === 'wrong' ? '疑' : '错'}`}
                  onClick={() =>
                    run(
                      editProblem(paperId, problem.id, {
                        severity: problem.severity === 'wrong' ? 'doubtful' : 'wrong',
                      }),
                    )
                  }
                >
                  {mark.mark}
                </button>
                <select
                  className="critique-kind"
                  aria-label="问题类型"
                  value={problem.kind}
                  onChange={(event) =>
                    run(
                      editProblem(paperId, problem.id, {
                        kind: event.currentTarget.value as ProblemKind,
                      }),
                    )
                  }
                >
                  <option value="">归类…</option>
                  {Object.entries(KIND_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                {problem.location && <span>{problem.location}</span>}
                <button
                  type="button"
                  className="critique-item-send"
                  title="把这条朱批送入专题画布"
                  onClick={(event) =>
                    askSendToCanvas(event.currentTarget, async () => ({
                      kind: 'problem',
                      paperId,
                      objectId: problem.id,
                    }))
                  }
                >
                  送入专题画布…
                </button>
                <button
                  type="button"
                  className="critique-item-delete"
                  aria-label="删除这条朱批"
                  onClick={() => run(deleteProblem(paperId, problem.id))}
                >
                  ×
                </button>
              </div>
              <button
                type="button"
                className="critique-item-quote"
                disabled={!problem.anchored}
                title={problem.anchored ? '跳到原文' : '原高亮已删除，只保留当时的摘录'}
                onClick={() => onJump(problem.highlight_id)}
              >
                「{problem.quote}」
              </button>
              <textarea
                className="critique-ink"
                data-problem-id={problem.id}
                aria-label="批语"
                placeholder="批语…"
                rows={1}
                maxLength={2000}
                defaultValue={problem.note}
                onKeyDown={finishOnEnter}
                onBlur={(event) => {
                  const note = event.currentTarget.value.trim();
                  if (note !== problem.note) run(editProblem(paperId, problem.id, { note }));
                }}
              />
            </li>
          );
        })}
      </ol>
    </section>
  );
}
