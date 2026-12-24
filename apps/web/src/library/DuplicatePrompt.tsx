import { languageTag } from '../app/i18n';

/** How many of each thing the reader made are deleted when the article is replaced. */
type OverwriteLoss = {
  highlights: number;
  comments: number;
  ink: number;
  problems: number;
  verdict: number;
  conversations: number;
  figure_edits: number;
  guide: number;
};

export type DuplicateMatch = {
  id: string;
  title: string;
  filename: string;
  block_count?: number;
  overwrite_loss: OverwriteLoss;
};

/** What replacing the article deletes, in the reader's words; empty when there is nothing. */
export function overwriteWarning(loss: OverwriteLoss): string {
  const lost = [
    loss.highlights && `${loss.highlights} 条高亮`,
    loss.comments && `${loss.comments} 条批注`,
    loss.ink && `${loss.ink} 笔手写笔迹`,
    loss.problems && `${loss.problems} 条朱批`,
    loss.verdict && '1 个整篇判定',
    loss.conversations && `${loss.conversations} 段留下的对话`,
    loss.figure_edits && `${loss.figure_edits} 处图表公式的改动`,
    loss.guide && '阅读指南（含笔记、论点框架和白板）',
  ].filter((part) => typeof part === 'string');
  if (!lost.length) return '';
  const list = new Intl.ListFormat(languageTag(), { type: 'conjunction' }).format(lost);
  return `覆盖会删掉原文章上的这些：${list}。删掉后找不回来。`;
}

export function DuplicatePrompt({
  match,
  busy,
  onKeepBoth,
  onReplace,
  onCancel,
}: {
  match: DuplicateMatch;
  busy: boolean;
  onKeepBoth: () => void;
  onReplace: () => void;
  onCancel: () => void;
}) {
  const warning = overwriteWarning(match.overwrite_loss);
  return (
    <div className="web-duplicate-prompt" role="alert">
      <strong>文献库中已有相同网址的文章：</strong>
      <p className="muted">
        《{match.title}》（{match.filename}
        {match.block_count ? ` · ${match.block_count} 个语义块` : ''}）
      </p>
      {warning && <p className="web-duplicate-loss">{warning}</p>}
      <div className="web-duplicate-actions">
        {/* Focused as it appears: Enter keeps both. Replacing deletes, so it takes a press of its own. */}
        <button
          type="button"
          className="button small primary"
          autoFocus
          disabled={busy}
          onClick={onKeepBoth}
        >
          保留两者
        </button>
        <button type="button" className="button small" disabled={busy} onClick={onReplace}>
          覆盖更新原文章
        </button>
        <button type="button" className="button small" disabled={busy} onClick={onCancel}>
          取消
        </button>
      </div>
    </div>
  );
}
