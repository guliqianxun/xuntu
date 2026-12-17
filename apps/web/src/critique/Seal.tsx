import type { VerdictGrade } from './critique';
import './critique.css';

/**
 * A small seal for a judged document: a problem grade in vermilion, a tool in plain ink, any other
 * in the accent ink.
 */
export function Seal({ grade, reason }: { grade: VerdictGrade; reason?: string }) {
  const kind = grade.negative ? '' : grade.reference_only ? ' is-tool' : ' is-good';
  return (
    <span
      className={`critique-seal${kind}`}
      title={`${grade.label}${reason ? `：${reason}` : ''}`}
      aria-label={grade.label}
    >
      {grade.seal}
    </span>
  );
}
