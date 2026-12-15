import type { VerdictGrade } from './critique';
import './critique.css';

/** A small seal for a judged document: a problem grade in vermilion, any other in the accent ink. */
export function Seal({ grade, reason }: { grade: VerdictGrade; reason?: string }) {
  return (
    <span
      className={`critique-seal${grade.negative ? '' : ' is-good'}`}
      title={`${grade.label}${reason ? `：${reason}` : ''}`}
      aria-label={grade.label}
    >
      {grade.seal}
    </span>
  );
}
