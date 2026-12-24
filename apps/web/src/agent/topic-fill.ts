/**
 * The proposal card of 寻之填框 (#57): what each excerpt shows, and when 「放进框里」 can be pressed.
 * The payload is what the server stored (`agent/tools_topic_canvas.py`); anything else in it is
 * left out rather than trusted.
 */

export type FillCandidate = {
  id: string;
  paper_id: string;
  paper_title: string;
  page: number | null;
  block_id: string;
  quote: string;
  note: string;
  year_from: number | null;
  year_to: number | null;
};

export type CandidateRow = FillCandidate & { where: string; when: string };

const text = (value: unknown) => (typeof value === 'string' ? value : '');
const whole = (value: unknown) => (Number.isInteger(value) ? (value as number) : null);

/** The excerpts of a fill proposal, as the card lists them. */
export function candidateRows(payload: Record<string, unknown>): CandidateRow[] {
  const raw = Array.isArray(payload.candidates) ? payload.candidates : [];
  return raw.flatMap((item): CandidateRow[] => {
    if (!item || typeof item !== 'object') return [];
    const one = item as Record<string, unknown>;
    if (!text(one.id)) return [];
    const candidate: FillCandidate = {
      id: text(one.id),
      paper_id: text(one.paper_id),
      paper_title: text(one.paper_title),
      page: whole(one.page),
      block_id: text(one.block_id),
      quote: text(one.quote),
      note: text(one.note),
      year_from: whole(one.year_from),
      year_to: whole(one.year_to),
    };
    const from = candidate.year_from;
    const to = candidate.year_to ?? from;
    return [
      {
        ...candidate,
        where:
          candidate.page !== null
            ? `${candidate.paper_title} · p.${candidate.page}`
            : `${candidate.paper_title} · 网页`,
        when:
          from === null
            ? '摘录里没有写明年份：按文献的发表年份放，文献也没有年份就进未落位托盘'
            : from === to
              ? `${from} 年`
              : `${from}–${to} 年`,
      },
    ];
  });
}

/** 「放进框里」: only on this canvas's own page (S17), and only with something ticked. */
export function fillConfirm(
  payload: Record<string, unknown>,
  canvasOnScreen: string | null,
  kept: ReadonlySet<string>,
): { disabled: boolean; label: string; reason: string } {
  const count = candidateRows(payload).filter((row) => kept.has(row.id)).length;
  const label = `放进框里（${count} 条）`;
  if (!canvasOnScreen || canvasOnScreen !== payload.space_id)
    return { disabled: true, label, reason: `回到画布「${text(payload.space_title)}」再放` };
  if (!count) return { disabled: true, label, reason: '一条都没勾' };
  return { disabled: false, label, reason: '' };
}

/** The ids to send with the confirmation; none when every one stays ticked. */
export function keepList(
  payload: Record<string, unknown>,
  kept: ReadonlySet<string>,
): string[] | undefined {
  const rows = candidateRows(payload);
  const chosen = rows.filter((row) => kept.has(row.id)).map((row) => row.id);
  return chosen.length === rows.length ? undefined : chosen;
}
