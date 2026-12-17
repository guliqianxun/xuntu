import { useCallback, useEffect, useState } from 'react';
import { api } from '../app/api.ts';

/** The user's judgement of a paper and the problems found in it (backend: paper_critique.py). */
/** A grade the user defined: the seal's character, its name, and whether it marks a problem. */
/** `reference_only`: 器, worth keeping to look things up in, never as support for a claim. */
export type VerdictGrade = {
  key: string;
  seal: string;
  label: string;
  negative: boolean;
  reference_only: boolean;
};
/** '' = not classified: a 朱批 can be just ✗ or ？ with a note. */
export type ProblemKind =
  '' | 'factual' | 'method' | 'overclaim' | 'logic' | 'citation' | 'irreproducible';
export type ProblemSeverity = 'wrong' | 'doubtful';

export type PaperProblem = {
  id: string;
  paper_id: string;
  highlight_id: string;
  kind: ProblemKind;
  severity: ProblemSeverity;
  note: string;
  quote: string;
  location: string;
  /** False once the highlight it pointed at was deleted: the quote stays, the jump does not. */
  anchored: boolean;
  created_at: number;
};

export type PaperCritique = {
  verdict: { verdict: string; grade: VerdictGrade; reason: string; updated_at: number } | null;
  problems: PaperProblem[];
};

/** What the paper list carries per paper (null when there is nothing). */
export type CritiqueSummary = {
  verdict: string | null;
  /** The verdict's grade as the server resolved it; a negative one makes a 「问题文献」. */
  grade: VerdictGrade | null;
  reason: string;
  problem_count: number;
};

export const KIND_LABELS: Record<Exclude<ProblemKind, ''>, string> = {
  factual: '事实或数据错误',
  method: '方法缺陷',
  overclaim: '结论夸大',
  logic: '逻辑漏洞',
  citation: '引用不实',
  irreproducible: '不可复现',
};
export const SEVERITY_MARKS: Record<ProblemSeverity, { mark: string; label: string }> = {
  wrong: { mark: '✗', label: '错' },
  doubtful: { mark: '？', label: '疑' },
};

/**
 * Fired after a verdict or problem changes, so open readers reload. `detail.list` is true when
 * what the paper list shows (seal, 朱批 count) changed, so a note edit does not reload the library.
 */
export const CRITIQUE_CHANGED = 'xuntu:critique-changed';
export type CritiqueChangedDetail = { list: boolean };

const changed =
  (list: boolean) =>
  <T>(result: T): T => {
    window.dispatchEvent(
      new CustomEvent<CritiqueChangedDetail>(CRITIQUE_CHANGED, { detail: { list } }),
    );
    return result;
  };

const base = (paperId: string) => `/papers/${encodeURIComponent(paperId)}`;

/** Seal and 判语 are saved separately (the server keeps whichever is omitted). null clears. */
export const saveVerdict = (
  paperId: string,
  patch: { verdict: string | null } | { reason: string },
) =>
  api<PaperCritique>(`${base(paperId)}/verdict`, {
    method: 'PUT',
    body: JSON.stringify(patch),
  }).then(changed('verdict' in patch));

const GRADES_CHANGED = 'xuntu:verdict-grades-changed';

/** Replaces the offered grades; a new one is sent with key ''. Open lists and seals reload. */
export const saveVerdictGrades = (grades: VerdictGrade[]) =>
  api<VerdictGrade[]>('/verdict-grades', {
    method: 'PUT',
    body: JSON.stringify({ grades }),
  }).then((result) => {
    window.dispatchEvent(new Event(GRADES_CHANGED));
    return changed(true)(result);
  });

/** The grades the user offers, in their order ([] until loaded). */
export function useVerdictGrades(): VerdictGrade[] {
  const [grades, setGrades] = useState<VerdictGrade[]>([]);
  useEffect(() => {
    let live = true;
    // A failed load leaves the seal row empty; the verdicts already stamped still show.
    const load = () =>
      api<VerdictGrade[]>('/verdict-grades').then(
        (next) => live && setGrades(next),
        () => undefined,
      );
    void load();
    window.addEventListener(GRADES_CHANGED, load);
    return () => {
      live = false;
      window.removeEventListener(GRADES_CHANGED, load);
    };
  }, []);
  return grades;
}

/**
 * ✗ / ？ from the highlight menu. The server keeps one 朱批 per highlight, so marking it again only
 * switches the mark. Resolves to the problem's id, for focusing its note.
 */
export async function markProblem(
  paperId: string,
  highlightId: string,
  severity: ProblemSeverity,
): Promise<string> {
  const next = await api<PaperCritique>(`${base(paperId)}/problems`, {
    method: 'POST',
    body: JSON.stringify({ highlight_id: highlightId, severity }),
  }).then(changed(true));
  const problem = next.problems.find((item) => item.highlight_id === highlightId);
  if (!problem) throw new Error('朱批没有保存成功，请重试。');
  return problem.id;
}

export const editProblem = (
  paperId: string,
  problemId: string,
  patch: Partial<Pick<PaperProblem, 'kind' | 'severity' | 'note'>>,
) =>
  api<PaperCritique>(`${base(paperId)}/problems/${encodeURIComponent(problemId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  }).then(changed(false));

export const deleteProblem = (paperId: string, problemId: string) =>
  api<PaperCritique>(`${base(paperId)}/problems/${encodeURIComponent(problemId)}`, {
    method: 'DELETE',
  }).then(changed(true));

/** A request to put the cursor in a 朱批's note; `seq` makes re-marking the same one count. */
export type FocusRequest = { id: string; seq: number };

/**
 * The open paper's critique, kept current across every place that edits it, plus `mark` for the
 * highlight menus (resolves once the 朱批 exists and asks the panel to focus its note).
 */
export function useCritique(paperId: string) {
  const [critique, setCritique] = useState<PaperCritique | null>(null);
  const [error, setError] = useState('');
  const [focusRequest, setFocusRequest] = useState<FocusRequest>();
  useEffect(() => {
    let latest = 0;
    const load = () => {
      const request = ++latest;
      api<PaperCritique>(`${base(paperId)}/critique`).then(
        (next) => {
          if (request !== latest) return;
          setCritique(next);
          setError('');
        },
        (failure: Error) => {
          if (request === latest) setError(failure.message);
        },
      );
    };
    load();
    window.addEventListener(CRITIQUE_CHANGED, load);
    return () => {
      latest = -1;
      window.removeEventListener(CRITIQUE_CHANGED, load);
    };
  }, [paperId]);
  const mark = useCallback(
    // `focusNote`: only when the 朱批 list is on screen, so a later visit never grabs the cursor.
    (highlightId: string, severity: ProblemSeverity, focusNote = true) =>
      markProblem(paperId, highlightId, severity).then((id) => {
        if (focusNote) setFocusRequest((previous) => ({ id, seq: (previous?.seq ?? 0) + 1 }));
      }),
    [paperId],
  );
  return { critique, error, mark, focusRequest };
}
