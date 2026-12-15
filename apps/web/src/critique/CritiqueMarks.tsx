import type { PaperProblem } from './critique';
import type { ReviewCandidate } from './review';
import './critique.css';

const quoted = (id: string) => `"${id.replace(/["\\]/g, '\\$&')}"`;

/**
 * 朱批 on web text: a vermilion wavy line (✗) or dotted line (？) under every highlight that
 * carries a problem. Web marks are tagged `data-web-hl-id` across many block renderers, so one
 * stylesheet reaches them all. (PDF pages draw theirs in PdfPageMarks.)
 *
 * A 审读 candidate is not a mark yet: the block it points at gets a faint wash and a bar in the
 * margin until the reader adopts or dismisses it.
 */
export function CritiqueMarks({
  problems,
  candidates = [],
}: {
  problems: PaperProblem[];
  candidates?: ReviewCandidate[];
}) {
  if (problems.length === 0 && candidates.length === 0) return null;
  const rules = problems.map((problem) => {
    const id = quoted(problem.highlight_id);
    const line = problem.severity === 'wrong' ? 'wavy' : 'dotted';
    return `[data-web-hl-id=${id}]:not(.web-inline-note-card) { text-decoration: underline ${line} var(--zhu) 1.5px; text-underline-offset: 4px; text-decoration-skip-ink: none; }`;
  });
  for (const candidate of candidates) {
    const blockId = candidate.source.webAnchor?.blockId;
    if (blockId)
      rules.push(
        `[data-web-text-block=${quoted(blockId)}] { background: var(--zhu-soft); box-shadow: -3px 0 0 0 var(--zhu); }`,
      );
  }
  return <style>{rules.join('\n')}</style>;
}
