import { memo, type CSSProperties, type ReactNode, type Ref } from 'react';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import {
  hasInlineMath,
  InlineMathText,
  MathView,
  tokenizeInlineMathWithRanges,
} from '../ui/MathView';
import type { ImageAnnotationOverlay } from './figure-editor-state';
import { WebInlineFigure, webFigureTargetKey } from './WebInlineFigure';
import type { WebSelectionDraft } from './web-article-selection';
import {
  blockPlainText,
  codeLineTextRanges,
  estimateWebBlockHeight,
  findCodeLineHighlight,
  listItemTextRanges,
  mergeMathTokensWithHighlights,
  sliceHighlightsForSubrange,
  tableCellTextRanges,
  type WebBlock,
  type WebHighlight,
} from './web-article-state';

/** Inline note cards shown under a block: comment display, in-place editing and per-mark actions. */
export function WebInlineNotes({
  block,
  blockHighlights,
  showInlineNotes,
  selectedHlId,
  inlineEditingHlId,
  flashingHlId,
  inlineDraftComment,
  busy,
  renderMath,
  inlineTextareaRef,
  skipInlineBlurSaveRef,
  onSelectHighlight,
  onDraftChange,
  onStopEditing,
  onCommit,
  onStartEdit,
  onUpdateColor,
  onSendToFramework,
  onSendToCanvas,
  onDelete,
}: {
  block: WebBlock;
  blockHighlights: WebHighlight[];
  showInlineNotes: boolean;
  selectedHlId: string | null;
  inlineEditingHlId: string | null;
  flashingHlId: string | null;
  inlineDraftComment: string;
  busy: boolean;
  renderMath: boolean;
  inlineTextareaRef: Ref<HTMLTextAreaElement>;
  skipInlineBlurSaveRef: { current: boolean };
  onSelectHighlight: (id: string) => void;
  onDraftChange: (comment: string) => void;
  onStopEditing: () => void;
  onCommit: (hlId: string, comment: string) => Promise<void>;
  onStartEdit: (hl: WebHighlight) => void;
  onUpdateColor: (id: string, color: string) => void;
  onSendToFramework: (hl: WebHighlight) => void;
  /** 「送入专题画布…」 (#54). */
  onSendToCanvas?: (from: Element, hl: WebHighlight) => void;
  onDelete: (id: string) => void;
}) {
  if (!blockHighlights.length) return null;
  const visible = blockHighlights.filter(
    (hl) =>
      (showInlineNotes && Boolean(hl.comment.trim())) ||
      selectedHlId === hl.id ||
      inlineEditingHlId === hl.id,
  );
  if (!visible.length) return null;

  const multipleMarksInBlock = blockHighlights.length > 1;
  return (
    <div className="web-inline-notes" data-web-annotation-ui="true">
      {visible.map((hl) => {
        const isEditing = inlineEditingHlId === hl.id;
        const isSelected = selectedHlId === hl.id;
        const commentText = hl.comment.trim();
        const showQuoteHint =
          multipleMarksInBlock ||
          block.kind === 'code_block' ||
          block.kind === 'table' ||
          block.kind === 'list';
        return (
          <div
            key={hl.id}
            data-web-hl-id={hl.id}
            className={`web-inline-note-card ${isSelected ? 'is-selected' : ''} ${flashingHlId === hl.id ? 'is-flashing' : ''}`}
            style={{ borderLeftColor: hl.color }}
            onClick={(event) => {
              event.stopPropagation();
              onSelectHighlight(hl.id);
            }}
          >
            {isEditing ? (
              <div className="web-inline-note-editor">
                {showQuoteHint && hl.quote && (
                  <div className="web-inline-note-quote" title={hl.quote}>
                    “{hl.quote.slice(0, 90)}
                    {hl.quote.length > 90 ? '…' : ''}”
                  </div>
                )}
                <textarea
                  ref={inlineTextareaRef}
                  rows={2}
                  aria-label={`编辑页内批注 ${hl.blockId}`}
                  placeholder="写下你的批注与思考…（Ctrl/⌘ + Enter 保存，Esc 取消）"
                  value={inlineDraftComment}
                  // Not `disabled`: that would drop the caret on the page.
                  readOnly={busy}
                  aria-busy={busy}
                  onChange={(event) => onDraftChange(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Escape') {
                      event.preventDefault();
                      event.stopPropagation();
                      skipInlineBlurSaveRef.current = true;
                      onStopEditing();
                    } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                      event.preventDefault();
                      if (!busy) void onCommit(hl.id, inlineDraftComment);
                    }
                  }}
                  onBlur={() => {
                    if (skipInlineBlurSaveRef.current) {
                      skipInlineBlurSaveRef.current = false;
                      return;
                    }
                    // Committing closes the box, and a second save is refused while one runs.
                    if (!busy) void onCommit(hl.id, inlineDraftComment);
                  }}
                />
                <div className="web-inline-note-editor-bar">
                  <div className="web-highlight-swatches" role="group" aria-label="更改高亮颜色">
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
                        onClick={() => onUpdateColor(hl.id, color)}
                      />
                    ))}
                  </div>
                  <div className="web-inline-note-bar-btns">
                    <button
                      type="button"
                      className="text-button"
                      onMouseDown={(event) => {
                        event.preventDefault();
                        skipInlineBlurSaveRef.current = true;
                      }}
                      onClick={() => onStopEditing()}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="button small primary"
                      disabled={busy}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => void onCommit(hl.id, inlineDraftComment)}
                    >
                      保存批注
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <>
                <div className="web-inline-note-head">
                  <span
                    className="web-inline-note-dot"
                    style={{ backgroundColor: hl.color }}
                    aria-hidden="true"
                  />
                  {hl.lineRange && (
                    <span className="web-inline-note-meta">
                      L{hl.lineRange[0]}-{hl.lineRange[1]}
                    </span>
                  )}
                  {showQuoteHint && hl.quote && (
                    <span className="web-inline-note-quote" title={hl.quote}>
                      「{hl.quote.slice(0, 64)}
                      {hl.quote.length > 64 ? '…' : ''}」
                    </span>
                  )}
                  {isSelected && (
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
                          onClick={() => onUpdateColor(hl.id, color)}
                        />
                      ))}
                    </div>
                  )}
                  <div className="web-inline-note-actions">
                    <button type="button" className="text-button" onClick={() => onStartEdit(hl)}>
                      {commentText ? '编辑' : '添加批注'}
                    </button>
                    {isSelected && (
                      <>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => onSendToFramework(hl)}
                        >
                          关联到框架
                        </button>
                        {onSendToCanvas && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={(event) => onSendToCanvas(event.currentTarget, hl)}
                          >
                            送入专题画布…
                          </button>
                        )}
                        <button
                          type="button"
                          className="text-button"
                          disabled={busy}
                          onClick={() => onDelete(hl.id)}
                        >
                          删除
                        </button>
                      </>
                    )}
                  </div>
                </div>
                {commentText && (
                  <div className="web-inline-note-body">
                    {renderMath && hasInlineMath(hl.comment) ? (
                      <InlineMathText text={hl.comment} />
                    ) : (
                      hl.comment
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** One snapshot block (heading, paragraph, quote, code, math, table, list or figure) with its marks. */
export function WebBlockView({
  block,
  paperId,
  renderMath,
  blockHighlights,
  flashing,
  selection,
  selectedHlId,
  flashingHlId,
  rawMath,
  imageOverlays,
  figureOverlay,
  deferred = false,
  intrinsicHeight,
  blockElsRef,
  inlineNotes,
  onSelectHighlight,
  onCodeLineClick,
  onSelectAnchor,
  onToggleRawMath,
  onOpenFigureEditor,
}: {
  block: WebBlock;
  paperId: string;
  renderMath: boolean;
  blockHighlights: WebHighlight[];
  flashing: boolean;
  selection: WebSelectionDraft | null;
  selectedHlId: string | null;
  flashingHlId: string | null;
  rawMath: boolean;
  imageOverlays?: Record<string, ImageAnnotationOverlay>;
  figureOverlay?: ImageAnnotationOverlay;
  deferred?: boolean;
  intrinsicHeight?: number;
  blockElsRef: { current: Map<string, HTMLElement> };
  inlineNotes: ReactNode;
  onSelectHighlight: (id: string) => void;
  onCodeLineClick: (block: Extract<WebBlock, { kind: 'code_block' }>, lineNo: number) => void;
  onSelectAnchor: (
    block: Extract<WebBlock, { kind: 'math_block' | 'table' | 'figure' }>,
    kind: 'equation' | 'table' | 'figure',
  ) => void;
  onToggleRawMath: (blockId: string) => void;
  onOpenFigureEditor: (block: Extract<WebBlock, { kind: 'figure' }>, imgSrc: string) => void;
}) {
  function renderMarkElement(hl: WebHighlight, key: string, content: React.ReactNode) {
    const hasComment = Boolean(hl.comment.trim());
    return (
      <mark
        key={key}
        data-web-hl-id={hl.id}
        data-has-comment={hasComment ? 'true' : undefined}
        className={`web-inline-mark ${selectedHlId === hl.id ? 'is-active' : ''} ${flashingHlId === hl.id ? 'is-flashing' : ''}`}
        style={{
          backgroundColor: `${hl.color}5c`,
          borderBottomColor: hl.color,
        }}
        title={hl.comment || '点击查看/编辑批注，或右键改颜色、关联到框架'}
        onClick={(event) => {
          if (!window.getSelection()?.isCollapsed) return;
          event.stopPropagation();
          onSelectHighlight(hl.id);
        }}
      >
        {content}
      </mark>
    );
  }

  function renderAnnotatedText(
    blockId: string,
    text: string,
    scopedHighlights: WebHighlight[],
    options?: { enableMath?: boolean },
  ) {
    if (!text) return null;
    const useMath = options?.enableMath !== false && renderMath && hasInlineMath(text);
    const tokens = useMath
      ? tokenizeInlineMathWithRanges(text)
      : [{ kind: 'text' as const, value: text, start: 0, end: text.length }];
    const fragments = mergeMathTokensWithHighlights(text, scopedHighlights, tokens);
    return fragments.map((frag, idx) => {
      if (frag.kind === 'math') {
        const node = (
          <MathView
            key={frag.highlight ? undefined : `m-${blockId}-${idx}`}
            tex={frag.tex}
            displayMode={Boolean(frag.display)}
            className={frag.display ? 'xuntu-display-math' : 'xuntu-inline-math'}
          />
        );
        return frag.highlight
          ? renderMarkElement(frag.highlight, `${frag.highlight.id}-m-${idx}`, node)
          : node;
      }
      return frag.highlight ? (
        renderMarkElement(frag.highlight, `${frag.highlight.id}-t-${idx}`, frag.text)
      ) : (
        <span key={`t-${blockId}-${idx}`}>{frag.text}</span>
      );
    });
  }

  const primaryHl = blockHighlights[0] || null;
  const deferredClass = deferred ? ' is-deferred-block' : '';
  const deferredStyle: CSSProperties | undefined =
    deferred && intrinsicHeight
      ? ({ '--web-block-h': `${intrinsicHeight}px` } as CSSProperties)
      : undefined;
  const mergeStyle = (extra?: CSSProperties): CSSProperties | undefined =>
    deferredStyle && extra ? { ...deferredStyle, ...extra } : (extra ?? deferredStyle);
  const setRef = (el: HTMLElement | null) => {
    if (el) blockElsRef.current.set(block.block_id, el);
    else blockElsRef.current.delete(block.block_id);
  };

  if (block.kind === 'heading') {
    const Tag = `h${Math.min(6, Math.max(1, block.level))}` as
      'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6';
    return (
      <div
        ref={setRef}
        className={`web-block web-block-heading ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={deferredStyle}
      >
        <Tag data-web-text-block={block.block_id}>
          {renderAnnotatedText(block.block_id, block.text, blockHighlights)}
        </Tag>
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'paragraph') {
    return (
      <div
        ref={setRef}
        className={`web-block web-block-paragraph ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={deferredStyle}
      >
        <p data-web-text-block={block.block_id}>
          {renderAnnotatedText(block.block_id, block.text, blockHighlights)}
        </p>
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'blockquote') {
    return (
      <div
        ref={setRef}
        className={`web-block web-block-blockquote ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={deferredStyle}
      >
        <blockquote data-web-text-block={block.block_id}>
          {renderAnnotatedText(block.block_id, block.text, blockHighlights)}
        </blockquote>
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'code_block') {
    const selectedRange = selection?.blockId === block.block_id ? selection.lineRange : undefined;
    const lineRanges = codeLineTextRanges(block.lines);
    return (
      <div
        ref={setRef}
        className={`web-block web-block-code ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={deferredStyle}
      >
        <div className="web-code-head">
          <span>{block.language || 'code'}</span>
          <span>点击行号可选中代码行（两次点击选区间）</span>
        </div>
        <div className="web-code-lines" data-web-text-block={block.block_id}>
          {block.lines.map((lineText, idx) => {
            const range = lineRanges[idx];
            const lineNo = range.lineNo;
            const isSelected =
              selectedRange && lineNo >= selectedRange[0] && lineNo <= selectedRange[1];
            const lineHl = findCodeLineHighlight(blockHighlights, lineNo, range.start, range.end);
            const partialLineHls = lineHl
              ? []
              : sliceHighlightsForSubrange(blockHighlights, range.start, range.end);
            return (
              <div
                key={lineNo}
                data-web-hl-id={lineHl ? lineHl.id : undefined}
                className={`web-code-line ${isSelected ? 'is-selected' : ''} ${lineHl ? 'is-highlighted' : ''} ${lineHl && selectedHlId === lineHl.id ? 'is-active' : ''} ${lineHl && flashingHlId === lineHl.id ? 'is-flashing' : ''}`}
                style={
                  lineHl
                    ? {
                        backgroundColor: `${lineHl.color}33`,
                        boxShadow: `inset 3px 0 0 ${lineHl.color}`,
                      }
                    : undefined
                }
                onClick={
                  lineHl
                    ? (event) => {
                        if (!window.getSelection()?.isCollapsed) return;
                        event.stopPropagation();
                        onSelectHighlight(lineHl.id);
                      }
                    : undefined
                }
              >
                <button
                  type="button"
                  className="web-code-lineno"
                  data-web-selection-ignore="true"
                  aria-label={`选择第 ${lineNo} 行代码`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onCodeLineClick(block, lineNo);
                  }}
                >
                  {lineNo}
                </button>
                <span className="web-code-text">
                  {partialLineHls.length > 0
                    ? renderAnnotatedText(block.block_id, lineText, partialLineHls, {
                        enableMath: false,
                      })
                    : lineText || ' '}
                </span>
              </div>
            );
          })}
        </div>
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'math_block') {
    const showRaw = !renderMath || rawMath;
    const anchored = selection?.blockId === block.block_id;
    return (
      <div
        ref={setRef}
        data-web-hl-id={!showRaw && primaryHl ? primaryHl.id : undefined}
        className={`web-block web-block-math ${showRaw ? 'is-raw' : ''} ${anchored ? 'is-anchored' : ''} ${primaryHl ? 'is-highlighted' : ''} ${primaryHl && selectedHlId === primaryHl.id ? 'is-active' : ''} ${flashing || (primaryHl && flashingHlId === primaryHl.id) ? 'is-flashing' : ''}${deferredClass}`}
        style={mergeStyle(
          !showRaw && primaryHl
            ? {
                borderLeft: `4px solid ${primaryHl.color}`,
                backgroundColor: `${primaryHl.color}24`,
              }
            : undefined,
        )}
        onClick={
          !showRaw && primaryHl
            ? (event) => {
                if (!window.getSelection()?.isCollapsed) return;
                event.stopPropagation();
                onSelectHighlight(primaryHl.id);
              }
            : undefined
        }
      >
        <div className="web-block-float-actions" role="toolbar" aria-label="公式操作">
          <button
            type="button"
            className={`web-block-icon-btn ${anchored ? 'is-active' : ''}`}
            data-web-selection-ignore="true"
            title={`选中公式锚点（${block.block_id}）`}
            aria-label="选中公式锚点"
            aria-pressed={anchored}
            onClick={(event) => {
              event.stopPropagation();
              onSelectAnchor(block, 'equation');
            }}
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none">
              <path
                d="M8 2.2v11.6M5.2 5a2.8 2.8 0 1 0 5.6 0 2.8 2.8 0 0 0-5.6 0ZM3.5 9.8a4.5 4.5 0 0 0 9 0"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          {renderMath && (
            <button
              type="button"
              className={`web-block-icon-btn ${showRaw ? 'is-active' : ''}`}
              title={showRaw ? '切换为公式视图' : '查看 LaTeX 源码'}
              aria-label={showRaw ? '公式视图' : 'LaTeX 源码'}
              aria-pressed={showRaw}
              onClick={(event) => {
                event.stopPropagation();
                onToggleRawMath(block.block_id);
              }}
            >
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none">
                <path
                  d="M5.5 4.5 2.5 8l3 3.5M10.5 4.5l3 3.5-3 3.5M9 3.5 7 12.5"
                  stroke="currentColor"
                  strokeWidth="1.35"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
            </button>
          )}
        </div>
        {showRaw ? (
          <div className="web-math-source" data-web-text-block={block.block_id}>
            {renderAnnotatedText(block.block_id, block.tex, blockHighlights, {
              enableMath: false,
            })}
          </div>
        ) : (
          <div className="web-math-rendered">
            <MathView tex={block.tex} displayMode />
          </div>
        )}
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'table') {
    const anchored = selection?.blockId === block.block_id;
    const fullTableLen = blockPlainText(block).length;
    const wholeTableHl =
      blockHighlights.find((hl) => hl.start === 0 && hl.end >= fullTableLen) || null;
    const { headerRanges, rowRanges } = tableCellTextRanges(block.headers, block.rows);
    return (
      <div
        ref={setRef}
        data-web-hl-id={wholeTableHl ? wholeTableHl.id : undefined}
        className={`web-block web-block-table ${anchored ? 'is-anchored' : ''} ${wholeTableHl ? 'is-highlighted' : ''} ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={mergeStyle(
          wholeTableHl
            ? {
                borderLeft: `4px solid ${wholeTableHl.color}`,
              }
            : undefined,
        )}
      >
        <div className="web-block-float-actions" role="toolbar" aria-label="表格操作">
          <button
            type="button"
            className={`web-block-icon-btn ${anchored ? 'is-active' : ''}`}
            data-web-selection-ignore="true"
            title={`选中表格锚点（${block.block_id}）`}
            aria-label="选中表格锚点"
            aria-pressed={anchored}
            onClick={() => onSelectAnchor(block, 'table')}
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none">
              <path
                d="M8 2.2v11.6M5.2 5a2.8 2.8 0 1 0 5.6 0 2.8 2.8 0 0 0-5.6 0ZM3.5 9.8a4.5 4.5 0 0 0 9 0"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        </div>
        <div className="web-table-scroll">
          <table data-web-text-block={block.block_id}>
            {block.caption && (
              <caption data-web-selection-ignore="true">
                {renderAnnotatedText(block.block_id, block.caption, [])}
              </caption>
            )}
            {block.headers.length > 0 && (
              <thead>
                <tr>
                  {block.headers.map((cell, idx) => {
                    const range = headerRanges[idx];
                    const cellHls = range
                      ? sliceHighlightsForSubrange(blockHighlights, range.start, range.end)
                      : [];
                    return <th key={idx}>{renderAnnotatedText(block.block_id, cell, cellHls)}</th>;
                  })}
                </tr>
              </thead>
            )}
            <tbody>
              {block.rows.map((row, rIdx) => (
                <tr key={rIdx}>
                  {row.map((cell, cIdx) => {
                    const range = rowRanges[rIdx]?.[cIdx];
                    const cellHls = range
                      ? sliceHighlightsForSubrange(blockHighlights, range.start, range.end)
                      : [];
                    return <td key={cIdx}>{renderAnnotatedText(block.block_id, cell, cellHls)}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {inlineNotes}
      </div>
    );
  }

  if (block.kind === 'list') {
    const ListTag = block.ordered ? 'ol' : 'ul';
    const ranges = listItemTextRanges(block.items);
    return (
      <div
        ref={setRef}
        className={`web-block web-block-list ${flashing ? 'is-flashing' : ''}${deferredClass}`}
        style={deferredStyle}
      >
        <ListTag data-web-text-block={block.block_id}>
          {block.items.map((item, idx) => {
            const range = ranges[idx];
            const itemHls = range
              ? sliceHighlightsForSubrange(blockHighlights, range.start, range.end)
              : [];
            return <li key={idx}>{renderAnnotatedText(block.block_id, item, itemHls)}</li>;
          })}
        </ListTag>
        {inlineNotes}
      </div>
    );
  }

  const safeExternalSrc = /^https?:\/\//i.test(block.src) ? block.src : '';
  const imgSrc = block.asset_filename
    ? `/api/papers/${encodeURIComponent(paperId)}/assets/${encodeURIComponent(block.asset_filename)}`
    : safeExternalSrc;
  const figureAnchored = selection?.blockId === block.block_id;
  const targetKey = webFigureTargetKey(block);
  const savedOverlay = figureOverlay ?? imageOverlays?.[targetKey];
  const hasFigureMark = primaryHl !== null && !block.caption;
  return (
    <div
      ref={setRef}
      data-web-hl-id={hasFigureMark && primaryHl ? primaryHl.id : undefined}
      className={`web-block web-block-figure ${figureAnchored ? 'is-anchored' : ''} ${hasFigureMark && primaryHl ? 'is-highlighted' : ''} ${flashing ? 'is-flashing' : ''}${deferredClass}`}
      style={mergeStyle(
        hasFigureMark && primaryHl
          ? {
              borderLeft: `4px solid ${primaryHl.color}`,
            }
          : undefined,
      )}
    >
      <div className="web-block-float-actions" role="toolbar" aria-label="插图操作">
        {imgSrc && (
          <button
            type="button"
            className="web-block-icon-btn"
            title={`编辑 / 标注图片（${block.block_id}）`}
            aria-label="编辑 / 标注图片"
            onClick={() => onOpenFigureEditor(block, imgSrc)}
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none">
              <path
                d="M11.2 2.6 13.4 4.8 5.6 12.6 2.8 13.2 3.4 10.4 11.2 2.6Z"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        )}
        <button
          type="button"
          className={`web-block-icon-btn ${figureAnchored ? 'is-active' : ''}`}
          data-web-selection-ignore="true"
          title={`选中图注锚点（${block.block_id}）`}
          aria-label="选中图注锚点"
          aria-pressed={figureAnchored}
          onClick={() => onSelectAnchor(block, 'figure')}
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none">
            <path
              d="M8 2.2v11.6M5.2 5a2.8 2.8 0 1 0 5.6 0 2.8 2.8 0 0 0-5.6 0ZM3.5 9.8a4.5 4.5 0 0 0 9 0"
              stroke="currentColor"
              strokeWidth="1.35"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </button>
      </div>
      <figure>
        {imgSrc && (
          <WebInlineFigure
            imgSrc={imgSrc}
            alt={block.alt || block.caption || '文章配图'}
            targetKey={targetKey}
            overlay={savedOverlay}
            onOpenEditor={() => onOpenFigureEditor(block, imgSrc)}
          />
        )}
        {block.caption && (
          <figcaption data-web-text-block={block.block_id}>
            {renderAnnotatedText(block.block_id, block.caption, blockHighlights)}
          </figcaption>
        )}
      </figure>
      {inlineNotes}
    </div>
  );
}

/**
 * Memoized block row for long EPUBs / web snapshots (#73 Phase 3): scrolling across chapters,
 * updating progress %, or selecting another paragraph skips re-rendering untouched blocks.
 */
export const MemoWebBlockRow = memo(function WebBlockRow({
  block,
  paperId,
  renderMath,
  blockHighlights,
  flashing,
  blockSelection,
  selectedHlId,
  flashingHlId,
  inlineEditingHlId,
  inlineDraftComment,
  showInlineNotes,
  busy,
  rawMath,
  figureOverlay,
  deferred,
  blockElsRef,
  inlineTextareaRef,
  skipInlineBlurSaveRef,
  onSelectHighlight,
  onCodeLineClick,
  onSelectAnchor,
  onToggleRawMath,
  onOpenFigureEditor,
  onDraftChange,
  onStopEditing,
  onCommitInline,
  onStartInlineEdit,
  onUpdateColor,
  onSendToFramework,
  onSendToCanvas,
  onDeleteHighlight,
}: {
  block: WebBlock;
  paperId: string;
  renderMath: boolean;
  blockHighlights: WebHighlight[];
  flashing: boolean;
  blockSelection: WebSelectionDraft | null;
  selectedHlId: string | null;
  flashingHlId: string | null;
  inlineEditingHlId: string | null;
  inlineDraftComment: string;
  showInlineNotes: boolean;
  busy: boolean;
  rawMath: boolean;
  figureOverlay?: ImageAnnotationOverlay;
  deferred: boolean;
  blockElsRef: { current: Map<string, HTMLElement> };
  inlineTextareaRef: Ref<HTMLTextAreaElement>;
  skipInlineBlurSaveRef: { current: boolean };
  onSelectHighlight: (id: string) => void;
  onCodeLineClick: (block: Extract<WebBlock, { kind: 'code_block' }>, lineNo: number) => void;
  onSelectAnchor: (
    block: Extract<WebBlock, { kind: 'math_block' | 'table' | 'figure' }>,
    kind: 'equation' | 'table' | 'figure',
  ) => void;
  onToggleRawMath: (blockId: string) => void;
  onOpenFigureEditor: (block: Extract<WebBlock, { kind: 'figure' }>, imgSrc: string) => void;
  onDraftChange: (comment: string) => void;
  onStopEditing: () => void;
  onCommitInline: (hlId: string, comment: string) => Promise<void>;
  onStartInlineEdit: (hl: WebHighlight) => void;
  onUpdateColor: (id: string, color: string) => void;
  onSendToFramework: (hl: WebHighlight) => void;
  /** 「送入专题画布…」 (#54). */
  onSendToCanvas?: (from: Element, hl: WebHighlight) => void;
  onDeleteHighlight: (id: string) => void;
}) {
  return (
    <WebBlockView
      block={block}
      paperId={paperId}
      renderMath={renderMath}
      blockHighlights={blockHighlights}
      flashing={flashing}
      selection={blockSelection}
      selectedHlId={selectedHlId}
      flashingHlId={flashingHlId}
      rawMath={rawMath}
      figureOverlay={figureOverlay}
      deferred={deferred}
      intrinsicHeight={deferred ? estimateWebBlockHeight(block) : undefined}
      blockElsRef={blockElsRef}
      onSelectHighlight={onSelectHighlight}
      onCodeLineClick={onCodeLineClick}
      onSelectAnchor={onSelectAnchor}
      onToggleRawMath={onToggleRawMath}
      onOpenFigureEditor={onOpenFigureEditor}
      inlineNotes={
        blockHighlights.length > 0 ? (
          <WebInlineNotes
            block={block}
            blockHighlights={blockHighlights}
            showInlineNotes={showInlineNotes}
            selectedHlId={selectedHlId}
            inlineEditingHlId={inlineEditingHlId}
            flashingHlId={flashingHlId}
            inlineDraftComment={inlineDraftComment}
            busy={busy}
            renderMath={renderMath}
            inlineTextareaRef={inlineTextareaRef}
            skipInlineBlurSaveRef={skipInlineBlurSaveRef}
            onSelectHighlight={onSelectHighlight}
            onDraftChange={onDraftChange}
            onStopEditing={onStopEditing}
            onCommit={onCommitInline}
            onStartEdit={onStartInlineEdit}
            onUpdateColor={onUpdateColor}
            onSendToFramework={onSendToFramework}
            onSendToCanvas={onSendToCanvas}
            onDelete={onDeleteHighlight}
          />
        ) : null
      }
    />
  );
});
