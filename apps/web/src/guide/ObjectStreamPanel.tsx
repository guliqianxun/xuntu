import { useMemo, useState, type ReactNode } from 'react';
import { InlineMathText, MathView } from '../ui/MathView';
import { RichMarkdownView, type RichCitationRef } from '../ui/RichMarkdownView';
import type { DocumentMaterialItem, MaterialKind } from '../reader/document-materials';
import type { NativeAnnotation } from '../reader/paper-reader-state';
import {
  addCanvasNode,
  createCanvasNoteNode,
  deleteCanvasNode,
  emptyObjectCanvas,
  nodeFromAnnotation,
  nodeFromMaterial,
  OBJECT_CANVAS_COLORS,
  OBJECT_CANVAS_COLOR_LABELS,
  parseQuickNoteInput,
  updateCanvasNode,
  type ObjectCanvasColor,
  type ObjectCanvasNode,
  type ObjectCanvasState,
  type StreamHighlightItem,
} from './object-canvas';
import { sourceFromAnnotation, type ReadingSource } from './reading-guide';

export type { StreamHighlightItem };

export type ObjectStreamPanelProps = {
  canvas: ObjectCanvasState | undefined;
  materials?: DocumentMaterialItem[];
  annotations?: NativeAnnotation[];
  highlightItems?: StreamHighlightItem[];
  pendingSource?: ReadingSource;
  currentPage: number;
  disabled?: boolean;
  onCanvasChange: (next: ObjectCanvasState) => void;
  onOpenSource: (source: ReadingSource) => void;
  onJumpMaterial?: (item: DocumentMaterialItem) => void;
  onStartCaptureMaterial?: (kind: MaterialKind) => void;
  onOpenInfiniteCanvas: (focusNodeId?: string) => void;
  renderMarkdown?: (markdown: string) => ReactNode;
};

type StreamFilter = 'all' | 'notes' | 'materials' | 'highlights';

export function resolveMaterialCitationJump(
  cite: RichCitationRef,
  materials: DocumentMaterialItem[],
  onOpenSource: (source: ReadingSource) => void,
  onJumpMaterial?: (item: DocumentMaterialItem) => void,
): void {
  if (cite.kind === 'page' && cite.page !== undefined) {
    onOpenSource({ page: cite.page, origin: 'selection' });
    return;
  }
  const norm = (s: string) =>
    s
      .toLowerCase()
      .replace(/^@/, '')
      .replace(/\s+/g, '')
      .replace(/figure/g, 'fig')
      .replace(/equation/g, 'eq')
      .replace(/table/g, 'tab')
      .replace(/[.:()]/g, '');
  const targetNorm = norm(cite.label.split(/[：:]/)[0] || cite.label);
  const matched = materials.find(
    (m) => norm(m.label) === targetNorm || norm(m.label).includes(targetNorm),
  );
  if (matched) {
    if (onJumpMaterial) onJumpMaterial(matched);
    else onOpenSource(matched.source);
  }
}

export function FormattedCanvasMarkdown({
  markdown,
  renderMarkdown,
  onCitationClick,
}: {
  markdown: string;
  renderMarkdown?: (md: string) => ReactNode;
  onCitationClick?: (cite: RichCitationRef) => void;
}) {
  if (renderMarkdown) {
    return <>{renderMarkdown(markdown)}</>;
  }
  const trimmed = markdown.trim();
  if (!trimmed) return null;
  return <RichMarkdownView content={trimmed} onCitationClick={onCitationClick} />;
}

function buildHighlightsFromNative(
  annotations: NativeAnnotation[] | undefined,
): StreamHighlightItem[] {
  if (!annotations?.length) return [];
  return annotations.map((ann) => {
    const page = ann.position.pageIndex + 1;
    return {
      id: ann.id,
      color: ann.color,
      quote: ann.text || '',
      comment: ann.comment || '',
      page,
      locationLabel: `p.${page}`,
      source: sourceFromAnnotation(ann),
      rawAnnotation: ann,
    };
  });
}

function materialBadgeLabel(kind: MaterialKind | undefined): string {
  if (kind === 'table') return '表';
  if (kind === 'equation') return '公式';
  return '图';
}

function sourceBadgeLabel(source: ReadingSource | undefined): string {
  if (!source) return '';
  if (source.webAnchor?.blockId) return `${source.webAnchor.blockId} ↵`;
  return `p.${source.page} ↵`;
}

export function ObjectStreamPanel({
  canvas,
  materials = [],
  annotations,
  highlightItems,
  pendingSource,
  currentPage,
  disabled = false,
  onCanvasChange,
  onOpenSource,
  onJumpMaterial,
  onStartCaptureMaterial,
  onOpenInfiniteCanvas,
  renderMarkdown,
}: ObjectStreamPanelProps) {
  const activeCanvas = canvas ?? emptyObjectCanvas();
  const [quickDraft, setQuickDraft] = useState('');
  const [composerFocused, setComposerFocused] = useState(false);
  const [attachSelection, setAttachSelection] = useState(true);
  const [attachPage, setAttachPage] = useState(true);
  const [noteColor, setNoteColor] = useState<ObjectCanvasColor>('teal');
  const [filter, setFilter] = useState<StreamFilter>('all');
  const [editingNoteId, setEditingNoteId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editMarkdown, setEditMarkdown] = useState('');
  const composerExpanded = composerFocused || quickDraft.trim().length > 0;

  const resolvedHighlights = useMemo(
    () => highlightItems ?? buildHighlightsFromNative(annotations),
    [highlightItems, annotations],
  );

  const commentedHighlights = useMemo(
    () =>
      filter === 'highlights'
        ? resolvedHighlights
        : resolvedHighlights.filter((hl) => Boolean(hl.comment.trim())),
    [resolvedHighlights, filter],
  );

  const canvasNotes = useMemo(
    () => activeCanvas.nodes.filter((n) => n.kind === 'note'),
    [activeCanvas.nodes],
  );

  const materialOnCanvasMap = useMemo(() => {
    const map = new Map<string, ObjectCanvasNode>();
    for (const node of activeCanvas.nodes) {
      if (node.kind === 'material' && node.materialId) {
        map.set(node.materialId, node);
      }
    }
    return map;
  }, [activeCanvas.nodes]);

  const annotationOnCanvasMap = useMemo(() => {
    const map = new Map<string, ObjectCanvasNode>();
    for (const node of activeCanvas.nodes) {
      if (node.source?.annotationId) {
        map.set(node.source.annotationId, node);
      }
    }
    return map;
  }, [activeCanvas.nodes]);

  function nextSpawnPosition(indexOffset = 0): { x: number; y: number } {
    const count = activeCanvas.nodes.length + indexOffset;
    const col = count % 3;
    const row = Math.floor(count / 3);
    return {
      x: col * 336,
      y: row * 230,
    };
  }

  function submitQuickNote() {
    if (disabled || !quickDraft.trim()) return;
    const { title, markdown } = parseQuickNoteInput(quickDraft);
    const attachedSource: ReadingSource | undefined =
      pendingSource && attachSelection
        ? structuredClone(pendingSource)
        : attachPage && currentPage >= 1
          ? { page: currentPage }
          : undefined;
    const node = createCanvasNoteNode({
      position: nextSpawnPosition(),
      title,
      markdown,
      color: noteColor,
      source: attachedSource,
    });
    onCanvasChange(addCanvasNode(activeCanvas, node));
    setQuickDraft('');
  }

  function sendMaterialToCanvas(item: DocumentMaterialItem) {
    if (disabled) return;
    const existing = materialOnCanvasMap.get(item.id);
    if (existing) {
      onOpenInfiniteCanvas(existing.id);
      return;
    }
    const node = nodeFromMaterial(item, nextSpawnPosition());
    onCanvasChange(addCanvasNode(activeCanvas, node));
  }

  function sendHighlightToCanvas(hl: StreamHighlightItem) {
    if (disabled) return;
    const existing = annotationOnCanvasMap.get(hl.id);
    if (existing) {
      onOpenInfiniteCanvas(existing.id);
      return;
    }
    const node = hl.rawAnnotation
      ? nodeFromAnnotation(hl.rawAnnotation, nextSpawnPosition())
      : createCanvasNoteNode({
          position: nextSpawnPosition(),
          title:
            hl.comment.trim().split(/\r?\n/)[0]?.slice(0, 56) ||
            (hl.quote ? `${hl.quote.slice(0, 36)}…` : `${hl.locationLabel} 批注`),
          markdown: [hl.quote ? `> ${hl.quote.replace(/\n/g, '\n> ')}` : '', hl.comment.trim()]
            .filter(Boolean)
            .join('\n\n'),
          color: 'amber',
          source: hl.source,
        });
    onCanvasChange(addCanvasNode(activeCanvas, node));
  }

  type UnifiedCard =
    | { kind: 'note'; page: number; sortKey: string; node: ObjectCanvasNode }
    | { kind: 'material'; page: number; sortKey: string; item: DocumentMaterialItem }
    | { kind: 'highlight'; page: number; sortKey: string; hl: StreamHighlightItem };

  const streamCards = useMemo(() => {
    const list: UnifiedCard[] = [];
    if (filter === 'all' || filter === 'notes') {
      canvasNotes.forEach((node, idx) => {
        list.push({
          kind: 'note',
          page: node.source?.page ?? 0,
          sortKey: `0-${String(idx).padStart(4, '0')}`,
          node,
        });
      });
    }
    if (filter === 'all' || filter === 'materials') {
      materials.forEach((item, idx) => {
        list.push({
          kind: 'material',
          page: item.page || 1,
          sortKey: `1-${String(idx).padStart(4, '0')}`,
          item,
        });
      });
    }
    if (filter === 'all' || filter === 'highlights') {
      commentedHighlights.forEach((hl, idx) => {
        list.push({
          kind: 'highlight',
          page: hl.page || 1,
          sortKey: `2-${String(idx).padStart(4, '0')}`,
          hl,
        });
      });
    }
    return list.sort((a, b) => {
      if (a.page === 0 && b.page > 0) return -1;
      if (b.page === 0 && a.page > 0) return 1;
      return a.page - b.page || a.sortKey.localeCompare(b.sortKey);
    });
  }, [filter, canvasNotes, materials, commentedHighlights]);

  return (
    <section className="object-stream-panel" aria-label="对象流与随手笔记">
      <div className="object-stream-hero">
        <div className="object-stream-hero-top">
          <span className="object-stream-hero-title">＋ 随手记笔记</span>
          <div className="object-stream-hero-actions">
            {onStartCaptureMaterial && (
              <button
                type="button"
                className="object-stream-capture-btn"
                disabled={disabled}
                title="在页面上自由框选任意截图、插图、表格或公式（无次数上限）"
                onClick={() => onStartCaptureMaterial('figure')}
              >
                + 框选截图
              </button>
            )}
            <button
              type="button"
              className="object-stream-open-canvas-btn"
              onClick={() => onOpenInfiniteCanvas()}
            >
              打开无限白板 ↗
            </button>
          </div>
        </div>

        <div
          className={`object-stream-composer ${composerExpanded ? 'is-expanded' : ''}`}
          onFocus={() => setComposerFocused(true)}
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setComposerFocused(false);
            }
          }}
        >
          <textarea
            aria-label="随手记笔记输入"
            rows={composerExpanded ? 2 : 1}
            value={quickDraft}
            disabled={disabled}
            placeholder="记下 #标题、想法或公式 $...$（Ctrl/⌘ + Enter 保存）"
            onChange={(event) => setQuickDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                event.preventDefault();
                submitQuickNote();
              } else if (event.key === 'Escape' && !quickDraft.trim()) {
                (event.currentTarget as HTMLTextAreaElement).blur();
                setComposerFocused(false);
              }
            }}
          />
          <div className="object-stream-composer-drawer" aria-hidden={!composerExpanded}>
            <div className="object-stream-composer-drawer-inner">
              <div className="object-stream-composer-bar">
                <div className="object-stream-composer-meta">
                  {pendingSource ? (
                    <button
                      type="button"
                      tabIndex={composerExpanded ? 0 : -1}
                      className="object-stream-anchor-chip"
                      aria-pressed={attachSelection}
                      onClick={() => setAttachSelection((prev) => !prev)}
                      title={pendingSource.quote || `关联 p.${pendingSource.page}`}
                    >
                      {attachSelection ? '✓ ' : ''}关联当前选区 · p.{pendingSource.page}
                    </button>
                  ) : (
                    <button
                      type="button"
                      tabIndex={composerExpanded ? 0 : -1}
                      className="object-stream-anchor-chip"
                      aria-pressed={attachPage}
                      onClick={() => setAttachPage((prev) => !prev)}
                    >
                      {attachPage ? '✓ ' : ''}锚定 p.{currentPage}
                    </button>
                  )}
                  <div className="object-stream-color-dots" role="group" aria-label="笔记颜色">
                    {OBJECT_CANVAS_COLORS.map((c) => (
                      <button
                        key={c}
                        type="button"
                        tabIndex={composerExpanded ? 0 : -1}
                        className={`object-stream-color-dot canvas-swatch-${c}`}
                        aria-label={`设为${OBJECT_CANVAS_COLOR_LABELS[c]}色`}
                        aria-pressed={noteColor === c}
                        onClick={() => setNoteColor(c)}
                      />
                    ))}
                  </div>
                </div>
                <button
                  type="button"
                  tabIndex={composerExpanded ? 0 : -1}
                  className="button small primary"
                  disabled={disabled || !quickDraft.trim()}
                  onClick={submitQuickNote}
                >
                  + 记入对象流
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="object-stream-filters" role="group" aria-label="筛选研究对象">
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'all'}
          onClick={() => setFilter('all')}
        >
          全部 {canvasNotes.length + materials.length + commentedHighlights.length}
        </button>
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'notes'}
          onClick={() => setFilter('notes')}
        >
          笔记 {canvasNotes.length}
        </button>
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'materials'}
          onClick={() => setFilter('materials')}
        >
          图表公式 {materials.length}
        </button>
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'highlights'}
          onClick={() => setFilter('highlights')}
        >
          高亮批注 {resolvedHighlights.length}
        </button>
      </div>

      {streamCards.length === 0 ? (
        <div className="object-stream-empty">
          暂无笔记或图表对象。可在上方随手记录想法、点击「+ 框选截图 /
          图表」截取原文任意区域，或直接进入「打开无限白板 ↗」自由排布连线。
        </div>
      ) : (
        <div className="object-stream-list">
          {streamCards.map((entry) => {
            if (entry.kind === 'note') {
              const { node } = entry;
              const isEditing = editingNoteId === node.id;
              return (
                <article
                  key={`note-${node.id}`}
                  className={`object-stream-card tone-${node.color || 'teal'}`}
                >
                  <div className="object-stream-card-head">
                    <div className="object-stream-card-title-row">
                      <span className="object-stream-badge is-on-canvas">笔记 · 白板</span>
                      <span className="object-stream-card-title" title={node.title}>
                        {node.title}
                      </span>
                    </div>
                  </div>

                  {isEditing ? (
                    <div className="object-canvas-editor-wrap">
                      <input
                        aria-label="编辑笔记标题"
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                      />
                      <textarea
                        aria-label="编辑笔记内容"
                        rows={4}
                        value={editMarkdown}
                        onChange={(e) => setEditMarkdown(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                            e.preventDefault();
                            onCanvasChange(
                              updateCanvasNode(activeCanvas, node.id, {
                                title: editTitle.trim() || node.title,
                                markdown: editMarkdown,
                              }),
                            );
                            setEditingNoteId(null);
                          } else if (e.key === 'Escape') {
                            e.preventDefault();
                            setEditingNoteId(null);
                          }
                        }}
                      />
                      <div className="object-stream-card-actions">
                        <button
                          type="button"
                          className="is-primary"
                          onClick={() => {
                            onCanvasChange(
                              updateCanvasNode(activeCanvas, node.id, {
                                title: editTitle.trim() || node.title,
                                markdown: editMarkdown,
                              }),
                            );
                            setEditingNoteId(null);
                          }}
                        >
                          保存
                        </button>
                        <button type="button" onClick={() => setEditingNoteId(null)}>
                          取消
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      {node.markdown.trim() && (
                        <div
                          className="object-stream-markdown"
                          onDoubleClick={() => {
                            if (disabled) return;
                            setEditingNoteId(node.id);
                            setEditTitle(node.title);
                            setEditMarkdown(node.markdown);
                          }}
                        >
                          <FormattedCanvasMarkdown
                            markdown={node.markdown}
                            renderMarkdown={renderMarkdown}
                            onCitationClick={(cite) =>
                              resolveMaterialCitationJump(
                                cite,
                                materials,
                                onOpenSource,
                                onJumpMaterial,
                              )
                            }
                          />
                        </div>
                      )}
                      <div className="object-stream-card-actions">
                        {node.source && (
                          <button type="button" onClick={() => onOpenSource(node.source!)}>
                            定位 {sourceBadgeLabel(node.source)}
                          </button>
                        )}
                        <button
                          type="button"
                          className="is-primary"
                          onClick={() => onOpenInfiniteCanvas(node.id)}
                        >
                          打开无限白板 ↗
                        </button>
                        <button
                          type="button"
                          disabled={disabled}
                          onClick={() => {
                            setEditingNoteId(node.id);
                            setEditTitle(node.title);
                            setEditMarkdown(node.markdown);
                          }}
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          className="is-danger"
                          disabled={disabled}
                          onClick={() => onCanvasChange(deleteCanvasNode(activeCanvas, node.id))}
                        >
                          删除
                        </button>
                      </div>
                    </>
                  )}
                </article>
              );
            }

            if (entry.kind === 'material') {
              const { item } = entry;
              const existingCanvasNode = materialOnCanvasMap.get(item.id);
              const tone =
                item.kind === 'figure' ? 'teal' : item.kind === 'table' ? 'amber' : 'violet';
              return (
                <article key={`mat-${item.id}`} className={`object-stream-card tone-${tone}`}>
                  <div className="object-stream-card-head">
                    <div className="object-stream-card-title-row">
                      <span className="object-stream-badge">{materialBadgeLabel(item.kind)}</span>
                      {existingCanvasNode && (
                        <span className="object-stream-badge is-on-canvas">已上板</span>
                      )}
                      <span
                        className="object-stream-card-title"
                        title={`${item.label} ${item.title}`}
                      >
                        {item.label}
                        {item.title && item.title !== item.label ? ` · ${item.title}` : ''}
                      </span>
                    </div>
                  </div>

                  {item.imageSrc && (
                    <div className="object-stream-thumb">
                      <img src={item.imageSrc} alt={item.label} loading="lazy" />
                    </div>
                  )}

                  {item.kind === 'equation' && item.tex && (
                    <div className="object-stream-math">
                      <MathView tex={item.tex} displayMode />
                    </div>
                  )}

                  <div className="object-stream-card-actions">
                    <button
                      type="button"
                      className="is-primary"
                      disabled={disabled}
                      onClick={() => sendMaterialToCanvas(item)}
                    >
                      {existingCanvasNode ? '白板查看 ↗' : '放入白板'}
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        onJumpMaterial ? onJumpMaterial(item) : onOpenSource(item.source)
                      }
                    >
                      定位 {item.locationLabel || `p.${item.page}`} ↵
                    </button>
                    <button
                      type="button"
                      onClick={() => onOpenInfiniteCanvas(existingCanvasNode?.id)}
                    >
                      打开无限白板 ↗
                    </button>
                  </div>
                </article>
              );
            }

            const { hl } = entry;
            const existingHlNode = annotationOnCanvasMap.get(hl.id);
            return (
              <article key={`hl-${hl.id}`} className="object-stream-card tone-amber">
                <div className="object-stream-card-head">
                  <div className="object-stream-card-title-row">
                    <span className="object-stream-badge">批注高亮</span>
                    {existingHlNode && (
                      <span className="object-stream-badge is-on-canvas">已上板</span>
                    )}
                    <span className="object-stream-card-title">
                      {hl.comment.trim() || `${hl.locationLabel} 原文摘录`}
                    </span>
                  </div>
                </div>
                {hl.quote && (
                  <blockquote className="object-stream-quote">
                    <InlineMathText
                      text={hl.quote.length > 160 ? `${hl.quote.slice(0, 160)}…` : hl.quote}
                    />
                  </blockquote>
                )}
                <div className="object-stream-card-actions">
                  <button
                    type="button"
                    className="is-primary"
                    disabled={disabled}
                    onClick={() => sendHighlightToCanvas(hl)}
                  >
                    {existingHlNode ? '白板查看 ↗' : '放入白板'}
                  </button>
                  <button type="button" onClick={() => onOpenSource(hl.source)}>
                    定位 {hl.locationLabel} ↵
                  </button>
                  <button type="button" onClick={() => onOpenInfiniteCanvas(existingHlNode?.id)}>
                    打开无限白板 ↗
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
