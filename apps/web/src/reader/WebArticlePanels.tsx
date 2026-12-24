import { useMemo, useState, type ReactNode } from 'react';
import type { ReadingTab } from '../guide/reading-guide';
import { hasInlineMath, InlineMathText } from '../ui/MathView';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import { OutlineMarks } from './PdfOutlinePanel';
import type { WebHighlight, WebOutlineEntry } from './web-article-state';

/** Sidebar「章节」tab: heading outline with the reader's highlights under their section. */
export function WebOutlinePanel({
  outlineEntries,
  currentSectionIdx,
  onJump,
  onJumpMark,
}: {
  outlineEntries: WebOutlineEntry[];
  currentSectionIdx: number;
  onJump: (idx: number, blockId: string) => void;
  onJumpMark: (hl: WebHighlight) => void;
}) {
  return (
    <nav className="pdf-outline-panel" aria-label="网页文章目录">
      {outlineEntries.length > 0 ? (
        <ul className="pdf-outline-list">
          {outlineEntries.map((entry, idx) => {
            const indent = 8 + Math.min(Math.max(0, entry.level - 1), 3) * 14;
            return (
              <li key={entry.blockId} className="pdf-outline-item">
                <div
                  className={`pdf-outline-row ${idx === currentSectionIdx ? 'is-current' : ''}`}
                  style={{ paddingLeft: `${indent}px` }}
                >
                  <span className="pdf-outline-bullet" aria-hidden="true">
                    ·
                  </span>
                  <button
                    type="button"
                    className="pdf-outline-jump"
                    onClick={() => onJump(idx, entry.blockId)}
                  >
                    <span className="pdf-outline-title">{entry.title}</span>
                    <span className="pdf-outline-badges">
                      {entry.highlightCount > 0 && (
                        <span className="pdf-outline-mark-pill">{entry.highlightCount}</span>
                      )}
                      <span className="pdf-outline-page">{entry.blockId}</span>
                    </span>
                  </button>
                </div>
                <OutlineMarks
                  indent={indent + 20}
                  marks={entry.marks.map((hl) => ({ ...hl, comment: hl.comment.trim() }))}
                  onJump={(id) => {
                    const target = entry.marks.find((hl) => hl.id === id);
                    if (target) onJumpMark(target);
                  }}
                />
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="muted pdf-outline-empty">本文档未包含分节标题。</p>
      )}
    </nav>
  );
}

/** Sidebar「所有标注」tab: filter chips, highlight cards with comment editing, synthesis bridge. */
export function WebHighlightsPanel({
  highlights,
  selectedHlId,
  busy,
  renderMath,
  commentRefs,
  onSelectHighlight,
  onJump,
  onUpdateColor,
  onCommentChange,
  onCommentBlur,
  onSendToGuide,
  onSendToCanvas,
  onDelete,
  extra,
}: {
  highlights: WebHighlight[];
  selectedHlId: string | null;
  busy: boolean;
  renderMath: boolean;
  commentRefs: { current: Map<string, HTMLTextAreaElement> };
  onSelectHighlight: (id: string) => void;
  onJump: (hl: WebHighlight) => void;
  onUpdateColor: (id: string, color: string) => void;
  onCommentChange: (id: string, comment: string) => void;
  onCommentBlur: (hl: WebHighlight) => void;
  onSendToGuide: (hl: WebHighlight, tab: ReadingTab, autoCreateClaim?: boolean) => void;
  /** 「送入专题画布…」 (#54). */
  onSendToCanvas?: (from: Element, hl: WebHighlight) => void;
  onDelete: (id: string) => void;
  /** What else belongs on one highlight's card, under its 批注. */
  extra?: (hl: WebHighlight) => ReactNode;
}) {
  const [markFilter, setMarkFilter] = useState<'all' | 'commented' | 'code' | string>('all');
  const filteredHighlights = useMemo(() => {
    if (markFilter === 'all') return highlights;
    if (markFilter === 'commented')
      return highlights.filter((item) => Boolean(item.comment.trim()));
    if (markFilter === 'code') return highlights.filter((item) => Boolean(item.lineRange));
    return highlights.filter((item) => item.color.toLowerCase() === markFilter);
  }, [highlights, markFilter]);

  const selectedHighlight = useMemo(
    () => highlights.find((item) => item.id === selectedHlId) || null,
    [highlights, selectedHlId],
  );

  return (
    <section aria-label="文档高亮与批注">
      {highlights.length > 0 && (
        <div className="annotations-filter-bar" role="group" aria-label="按类型或颜色筛选标注">
          <button
            type="button"
            className="annotations-filter-chip"
            aria-pressed={markFilter === 'all'}
            onClick={() => setMarkFilter('all')}
          >
            全部 {highlights.length}
          </button>
          {HIGHLIGHT_COLORS.map(({ label, color }) => {
            const count = highlights.filter((item) => item.color.toLowerCase() === color).length;
            if (!count) return null;
            return (
              <button
                key={color}
                type="button"
                className="annotations-filter-chip"
                aria-pressed={markFilter === color}
                title={`筛选${label}高亮`}
                onClick={() => setMarkFilter(markFilter === color ? 'all' : color)}
              >
                <span
                  className="annotations-color-dot"
                  style={{ backgroundColor: color }}
                  aria-hidden="true"
                />
                {count}
              </button>
            );
          })}
          {highlights.some((item) => Boolean(item.comment.trim())) && (
            <button
              type="button"
              className="annotations-filter-chip"
              aria-pressed={markFilter === 'commented'}
              onClick={() => setMarkFilter(markFilter === 'commented' ? 'all' : 'commented')}
            >
              有批注
            </button>
          )}
          {highlights.some((item) => Boolean(item.lineRange)) && (
            <button
              type="button"
              className="annotations-filter-chip"
              aria-pressed={markFilter === 'code'}
              onClick={() => setMarkFilter(markFilter === 'code' ? 'all' : 'code')}
            >
              代码块
            </button>
          )}
        </div>
      )}

      <div className="web-highlight-list">
        {filteredHighlights.length === 0 ? (
          <p className="muted">
            {highlights.length === 0
              ? '选中正文段落或点击代码块行号，即可创建高亮与批注（快捷键 H 高亮，Enter 批注）。'
              : '当前筛选条件下暂无匹配的高亮记录。'}
          </p>
        ) : (
          filteredHighlights.map((hl) => (
            <article
              key={hl.id}
              className={`web-highlight-card ${selectedHlId === hl.id ? 'is-selected' : ''}`}
              style={{ borderLeftColor: hl.color }}
              onClick={() => onSelectHighlight(hl.id)}
            >
              <div className="web-highlight-card-head">
                <button
                  type="button"
                  className="text-button"
                  onClick={(event) => {
                    event.stopPropagation();
                    onJump(hl);
                  }}
                >
                  定位 {hl.blockId}
                  {hl.lineRange ? ` L${hl.lineRange[0]}-${hl.lineRange[1]}` : ''}
                </button>
                <div className="web-highlight-swatches" role="group" aria-label="调整高亮颜色">
                  {HIGHLIGHT_COLORS.map(({ label, color }) => (
                    <button
                      key={color}
                      type="button"
                      className="web-highlight-swatch-btn"
                      aria-label={`设为${label}`}
                      aria-pressed={hl.color.toLowerCase() === color}
                      style={{ backgroundColor: color }}
                      disabled={busy}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={(event) => {
                        event.stopPropagation();
                        onUpdateColor(hl.id, color);
                      }}
                    />
                  ))}
                </div>
              </div>
              <blockquote>
                {renderMath && hasInlineMath(hl.quote) ? (
                  <InlineMathText text={hl.quote} />
                ) : (
                  hl.quote
                )}
              </blockquote>
              <textarea
                ref={(el) => {
                  if (el) commentRefs.current.set(hl.id, el);
                  else commentRefs.current.delete(hl.id);
                }}
                aria-label={`批注 ${hl.blockId}`}
                rows={2}
                placeholder="添加随手批注…"
                value={hl.comment}
                // Not `disabled`: that would drop the caret on the page.
                readOnly={busy}
                aria-busy={busy}
                onFocus={() => onSelectHighlight(hl.id)}
                onChange={(event) => onCommentChange(hl.id, event.target.value)}
                onBlur={() => onCommentBlur(hl)}
              />
              {extra?.(hl)}
              <div className="web-highlight-actions">
                <button
                  type="button"
                  className="text-button"
                  disabled={busy}
                  onClick={() => onDelete(hl.id)}
                >
                  删除
                </button>
              </div>
            </article>
          ))
        )}
      </div>

      {selectedHighlight && (
        <div className="annotation-synthesis-bridge">
          <strong>用这条高亮整理论点</strong>
          <div className="annotation-synthesis-actions">
            <button
              type="button"
              className="button small"
              onClick={() => onSendToGuide(selectedHighlight, 'details', true)}
            >
              升格为论点
            </button>
            <button
              type="button"
              className="button small"
              onClick={() => onSendToGuide(selectedHighlight, 'framework')}
            >
              关联到框架
            </button>
            {onSendToCanvas && (
              <button
                type="button"
                className="button small"
                onClick={(event) => onSendToCanvas(event.currentTarget, selectedHighlight)}
              >
                送入专题画布…
              </button>
            )}
            <button
              type="button"
              className="button small"
              onClick={() => onSendToGuide(selectedHighlight, 'relations')}
            >
              放入关系图
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
