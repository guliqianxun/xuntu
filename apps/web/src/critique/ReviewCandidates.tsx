import { useState } from 'react';
import type { ReadingSource } from '../guide/reading-guide';
import { ReviewChecksDialog } from './ReviewChecksDialog';
import type { Review, ReviewCandidate } from './review';

/**
 * 审读: let the model read the document against the reader's own tags, then rule on each place
 * it marked. A candidate shows the passage as the document has it; 采纳 turns it into a 朱批,
 * × drops it.
 */
export function ReviewCandidates({
  review,
  onOpenSource,
  saveHighlight,
}: {
  review: Review;
  onOpenSource: (source: ReadingSource) => void;
  /** Saves a highlight where the candidate points and resolves to its id (null when it cannot). */
  saveHighlight: (candidate: ReviewCandidate) => Promise<string | null>;
}) {
  const [editingChecks, setEditingChecks] = useState(false);
  const candidates = review.candidates ?? [];

  return (
    <>
      <div className="critique-review">
        <button
          type="button"
          className="text-button"
          disabled={review.running}
          title="让模型读一遍，把它认为该改的地方标在原文上，由你逐条裁决"
          onClick={() => void review.run()}
        >
          {review.running ? '审读中…' : candidates.length > 0 ? '重新审读' : '审读'}
        </button>
        <button
          type="button"
          className="text-button"
          title="审读时找什么，由你定"
          onClick={() => setEditingChecks(true)}
        >
          标签
        </button>
      </div>
      {editingChecks && <ReviewChecksDialog onClose={() => setEditingChecks(false)} />}
      {review.notice && (
        <p className="critique-review-notice" role="status">
          {review.notice}
        </p>
      )}
      {candidates.length > 0 && (
        <ol className="critique-list" aria-label="待裁决的候选朱批">
          {candidates.map((candidate) => (
            <li key={candidate.id} className="critique-item critique-candidate">
              <div className="critique-item-head">
                <span className="critique-candidate-check">{candidate.label}</span>
                {candidate.location && <span>{candidate.location}</span>}
                <button
                  type="button"
                  className="text-button critique-candidate-adopt"
                  title="认同：在原文落下高亮，记为「？ 疑」朱批，批语可再改"
                  onClick={() => void review.adopt(candidate, saveHighlight)}
                >
                  采纳
                </button>
                <button
                  type="button"
                  className="critique-item-delete"
                  aria-label="忽略这条候选"
                  title="忽略"
                  onClick={() => void review.dismiss(candidate.id)}
                >
                  ×
                </button>
              </div>
              <button
                type="button"
                className="critique-item-quote"
                title="跳到原文"
                onClick={() => onOpenSource(candidate.source)}
              >
                「{candidate.quote}」
              </button>
              <p className="critique-candidate-reason">{candidate.reason}</p>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
