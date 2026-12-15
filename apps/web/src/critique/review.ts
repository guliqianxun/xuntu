import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../app/api.ts';
import type { ReadingSource } from '../guide/reading-guide.ts';
import { CRITIQUE_CHANGED, type CritiqueChangedDetail } from './critique.ts';

/**
 * 审读: a model reads the document against the reader's own checks and proposes 朱批
 * (backend: knowledge/critique_review.py).
 */
/** One thing the reader wants looked for: the tag shown, and a line telling the model what it is. */
export type ReviewCheck = { key: string; label: string; look_for: string };

/** A proposed 朱批, waiting for the reader. Quote and source were copied from the document. */
export type ReviewCandidate = {
  id: string;
  label: string;
  reason: string;
  quote: string;
  location: string;
  source: ReadingSource;
};

type ReviewState = { candidates: ReviewCandidate[] };
type ReviewRun = ReviewState & {
  stats: { units_read: number; units_total: number; found: number };
};

const base = (paperId: string) => `/papers/${encodeURIComponent(paperId)}/review`;

export const loadReviewChecks = () => api<ReviewCheck[]>('/review-checks');

/** Replaces the reader's checks; a new one is sent with key ''. */
export const saveReviewChecks = (checks: ReviewCheck[]) =>
  api<ReviewCheck[]>('/review-checks', { method: 'PUT', body: JSON.stringify({ checks }) });

/** What a finished pass tells the reader: how much was read and how many places were marked. */
export function reviewNotice(stats: ReviewRun['stats']): string {
  const read =
    stats.units_read < stats.units_total
      ? `文档较长，只读了前 ${stats.units_read} / ${stats.units_total} 段`
      : `读了 ${stats.units_read} 段`;
  return stats.found ? `${read}，标出 ${stats.found} 处，等你裁决。` : `${read}，没有标出什么。`;
}

/**
 * The open document's review: the candidates waiting and the three things a reader does with
 * them. `adopt` takes the reader's own way of saving a highlight for the candidate.
 */
export function useReview(paperId: string) {
  const [candidates, setCandidates] = useState<ReviewCandidate[] | null>(null);
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  // A slow pass that returns after the reader opened another document must not land on it.
  const open = useRef(paperId);
  // A candidate's highlight is saved before the candidate is adopted; a retry reuses it.
  const saved = useRef(new Map<string, string>());
  const adopting = useRef(new Set<string>());

  useEffect(() => {
    open.current = paperId;
    saved.current = new Map();
    adopting.current = new Set();
    setCandidates(null);
    setRunning(false);
    setNotice('');
    setError('');
    api<ReviewState>(base(paperId)).then(
      (next) => open.current === paperId && setCandidates(next.candidates),
      (failure: Error) => open.current === paperId && setError(failure.message),
    );
  }, [paperId]);

  const settle = useCallback(
    <T extends ReviewState>(request: Promise<T>) => {
      setError('');
      return request.then(
        (next) => {
          if (open.current === paperId) setCandidates(next.candidates);
          return next;
        },
        (failure: Error) => {
          if (open.current === paperId) setError(failure.message);
          return null;
        },
      );
    },
    [paperId],
  );

  const run = useCallback(async () => {
    setRunning(true);
    setNotice('');
    const next = await settle(api<ReviewRun>(base(paperId), { method: 'POST' }));
    if (open.current !== paperId) return;
    setRunning(false);
    if (next) setNotice(reviewNotice(next.stats));
  }, [paperId, settle]);

  const dismiss = useCallback(
    (candidateId: string) =>
      settle(
        api<ReviewState>(`${base(paperId)}/${encodeURIComponent(candidateId)}`, {
          method: 'DELETE',
        }),
      ),
    [paperId, settle],
  );

  const adopt = useCallback(
    async (
      candidate: ReviewCandidate,
      saveHighlight: (candidate: ReviewCandidate) => Promise<string | null>,
    ) => {
      // A second click while the first is still saving would write a second highlight.
      if (adopting.current.has(candidate.id)) return;
      adopting.current.add(candidate.id);
      setError('');
      try {
        let highlightId = saved.current.get(candidate.id);
        if (!highlightId) {
          // null = the reader could not save one now (busy, or the passage is gone).
          const created = await saveHighlight(candidate);
          if (!created) throw new Error('没能在原文上落下这条高亮，稍后再试。');
          saved.current.set(candidate.id, (highlightId = created));
        }
        const next = await api<ReviewState>(
          `${base(paperId)}/${encodeURIComponent(candidate.id)}/adopt`,
          { method: 'POST', body: JSON.stringify({ highlight_id: highlightId }) },
        );
        if (open.current === paperId) setCandidates(next.candidates);
        window.dispatchEvent(
          new CustomEvent<CritiqueChangedDetail>(CRITIQUE_CHANGED, { detail: { list: true } }),
        );
      } catch (failure) {
        if (open.current === paperId) setError((failure as Error).message);
      } finally {
        adopting.current.delete(candidate.id);
      }
    },
    [paperId],
  );

  return { candidates, running, notice, error, run, dismiss, adopt };
}

export type Review = ReturnType<typeof useReview>;
