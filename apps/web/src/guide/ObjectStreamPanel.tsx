import { useMemo, useState, type ReactNode } from 'react';
import { InlineMathText, MathView } from '../ui/MathView';
import { RichMarkdownView, type RichCitationRef } from '../ui/RichMarkdownView';
import { askSendToCanvas, type ObjectToSend } from '../app/SendToCanvas';
import {
  keptMaterialId,
  type DocumentMaterialItem,
  type MaterialKind,
} from '../reader/document-materials';
import type { NativeAnnotation } from '../reader/paper-reader-state';
import {
  addCanvasNode,
  createCanvasNoteNode,
  deleteCanvasNode,
  emptyObjectCanvas,
  nodeFromAnnotation,
  nodeFromMaterial,
  parseQuickNoteInput,
  updateCanvasNode,
  type ObjectCanvasColor,
  type ObjectCanvasNode,
  type ObjectCanvasState,
  type StreamHighlightItem,
} from './object-canvas';
import {
  boardNoteId,
  createInboxItem,
  isBoardNote,
  sourceFromAnnotation,
  type AtomicInboxItem,
  type AtomicInboxKind,
  type ReadingClaim,
  type ReadingSource,
} from './reading-guide';

export type { StreamHighlightItem };

export type ObjectStreamPanelProps = {
  /** Whose notes these are; with it, each can be sent to a topic canvas (#54). */
  paperId?: string;
  canvas: ObjectCanvasState | undefined;
  /** The document's notes. This is where they are written and shown. */
  notes?: AtomicInboxItem[];
  /** With the board when a note on it changes too, so both are one step to undo. */
  onNotesChange: (notes: AtomicInboxItem[], canvas?: ObjectCanvasState) => void;
  onPromoteNote: (id: string) => void;
  onAttachNote: (id: string, claimId: string) => void;
  activeClaim?: ReadingClaim;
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
  /** The way to the whiteboard and the claim framework. */
  arrangeMenu?: ReactNode;
  renderMarkdown?: (markdown: string) => ReactNode;
};

type StreamFilter = 'all' | 'notes' | 'materials' | 'highlights';

/** What the composer offers; 摘记 only appears on older notes, a passage is kept by highlighting it. */
const NOTE_KINDS = ['observation', 'question', 'term'] as const;
const NOTE_KIND_LABELS: Record<AtomicInboxKind, string> = {
  observation: '观察',
  question: '疑问',
  term: '术语',
  snippet: '摘记',
};
const NOTE_TONES: Record<AtomicInboxKind, ObjectCanvasColor> = {
  observation: 'teal',
  question: 'rose',
  term: 'violet',
  snippet: 'slate',
};

/** One note as the stream shows it: kept with the document, on the board, or both. */
type NoteCard = {
  id: string;
  title: string;
  markdown: string;
  source?: ReadingSource;
  item?: AtomicInboxItem;
  node?: ObjectCanvasNode;
};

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
  paperId,
  canvas,
  notes = [],
  onNotesChange,
  onPromoteNote,
  onAttachNote,
  activeClaim,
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
  arrangeMenu,
  renderMarkdown,
}: ObjectStreamPanelProps) {
  const activeCanvas = canvas ?? emptyObjectCanvas();
  const [quickDraft, setQuickDraft] = useState('');
  const [composerFocused, setComposerFocused] = useState(false);
  const [attachSelection, setAttachSelection] = useState(true);
  const [attachPage, setAttachPage] = useState(true);
  const [noteKind, setNoteKind] = useState<AtomicInboxKind>('observation');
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

  const noteCards = useMemo<NoteCard[]>(() => {
    const onBoard = new Map(activeCanvas.nodes.map((node) => [node.id, node]));
    const kept = notes.map((item) => {
      const node = onBoard.get(boardNoteId(item));
      onBoard.delete(boardNoteId(item));
      return {
        id: item.id,
        title: item.title,
        markdown: item.body,
        source: item.source,
        item,
        node,
      };
    });
    const boardOnly = [...onBoard.values()].filter(
      (node) => node.kind === 'note' && !isBoardNote(node),
    );
    return [...kept, ...boardOnly.map((node) => ({ ...node, node }))];
  }, [notes, activeCanvas.nodes]);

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
    onNotesChange([
      createInboxItem({
        kind: noteKind,
        title,
        body: markdown,
        attribution: noteKind === 'question' ? 'question' : 'inference',
        source: attachedSource,
      }),
      ...notes,
    ]);
    setQuickDraft('');
  }

  function saveNote(card: NoteCard) {
    const title = editTitle.trim() || card.title;
    const nextCanvas =
      card.node && updateCanvasNode(activeCanvas, card.node.id, { title, markdown: editMarkdown });
    if (card.item) {
      const next = notes.map((item) =>
        item.id === card.id ? { ...item, title, body: editMarkdown } : item,
      );
      onNotesChange(next, nextCanvas);
    } else if (nextCanvas) onCanvasChange(nextCanvas);
    setEditingNoteId(null);
  }

  function deleteNote(card: NoteCard) {
    const nextCanvas = card.node && deleteCanvasNode(activeCanvas, card.node.id);
    if (card.item) {
      onNotesChange(
        notes.filter((item) => item.id !== card.id),
        nextCanvas,
      );
    } else if (nextCanvas) onCanvasChange(nextCanvas);
  }

  function sendNoteToCanvas(item: AtomicInboxItem) {
    if (disabled) return;
    const node = createCanvasNoteNode({
      position: nextSpawnPosition(),
      title: item.title,
      markdown: item.body,
      color: NOTE_TONES[item.kind],
      source: item.source,
    });
    onCanvasChange(addCanvasNode(activeCanvas, { ...node, id: boardNoteId(item) }));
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
    | { kind: 'note'; page: number; sortKey: string; card: NoteCard }
    | { kind: 'material'; page: number; sortKey: string; item: DocumentMaterialItem }
    | { kind: 'highlight'; page: number; sortKey: string; hl: StreamHighlightItem };

  const streamCards = useMemo(() => {
    const list: UnifiedCard[] = [];
    if (filter === 'all' || filter === 'notes') {
      noteCards.forEach((card, idx) => {
        list.push({
          kind: 'note',
          page: card.source?.page ?? 0,
          sortKey: `0-${String(idx).padStart(4, '0')}`,
          card,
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
  }, [filter, noteCards, materials, commentedHighlights]);

  return (
    <section className="object-stream-panel" aria-label="笔记列表">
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
            {arrangeMenu}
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
            placeholder="记下 # 标题、想法或公式 $...$（Ctrl/⌘ + Enter 保存）"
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
                      {attachSelection ? '✓ ' : ''}关联选中的原文 · p.{pendingSource.page}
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
                  <div className="object-stream-note-kinds" role="group" aria-label="笔记类型">
                    {NOTE_KINDS.map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        tabIndex={composerExpanded ? 0 : -1}
                        className="object-stream-anchor-chip"
                        aria-pressed={noteKind === kind}
                        onClick={() => setNoteKind(kind)}
                      >
                        {NOTE_KIND_LABELS[kind]}
                      </button>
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
                  记下
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="object-stream-filters" role="group" aria-label="筛选笔记">
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'all'}
          onClick={() => setFilter('all')}
        >
          全部 {noteCards.length + materials.length + commentedHighlights.length}
        </button>
        <button
          type="button"
          className="object-stream-filter-chip"
          aria-pressed={filter === 'notes'}
          onClick={() => setFilter('notes')}
        >
          笔记 {noteCards.length}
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
          还没有笔记。在上方随手记下想法，或点「+ 框选截图」截取原文的一块。
        </div>
      ) : (
        <div className="object-stream-list">
          {streamCards.map((entry) => {
            if (entry.kind === 'note') {
              const { card } = entry;
              const { item, node } = card;
              const tone = node?.color || (item ? NOTE_TONES[item.kind] : 'teal');
              const startEditing = () => {
                if (disabled) return;
                setEditingNoteId(card.id);
                setEditTitle(card.title);
                setEditMarkdown(card.markdown);
              };
              return (
                <article key={`note-${card.id}`} className={`object-stream-card tone-${tone}`}>
                  <div className="object-stream-card-head">
                    <div className="object-stream-card-title-row">
                      <span className="object-stream-badge">
                        {item ? NOTE_KIND_LABELS[item.kind] : '笔记'}
                      </span>
                      {node && <span className="object-stream-badge is-on-canvas">已上板</span>}
                      <span className="object-stream-card-title" title={card.title}>
                        {card.title}
                      </span>
                    </div>
                  </div>

                  {editingNoteId === card.id ? (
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
                            saveNote(card);
                          } else if (e.key === 'Escape') {
                            e.preventDefault();
                            setEditingNoteId(null);
                          }
                        }}
                      />
                      <div className="object-stream-card-actions">
                        <button type="button" className="is-primary" onClick={() => saveNote(card)}>
                          保存
                        </button>
                        <button type="button" onClick={() => setEditingNoteId(null)}>
                          取消
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      {card.markdown.trim() && card.markdown.trim() !== card.title && (
                        <div className="object-stream-markdown" onDoubleClick={startEditing}>
                          <FormattedCanvasMarkdown
                            markdown={card.markdown}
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
                        <button
                          type="button"
                          className="is-primary"
                          disabled={disabled}
                          onClick={() =>
                            node ? onOpenInfiniteCanvas(node.id) : item && sendNoteToCanvas(item)
                          }
                        >
                          {node ? '白板查看 ↗' : '放入白板'}
                        </button>
                        {item && paperId && (
                          <SendButton
                            disabled={disabled}
                            take={() => ({ kind: 'note', paperId, objectId: item.id })}
                          />
                        )}
                        {card.source && (
                          <button type="button" onClick={() => onOpenSource(card.source!)}>
                            定位 {sourceBadgeLabel(card.source)}
                          </button>
                        )}
                        {item && (
                          <button
                            type="button"
                            disabled={disabled}
                            onClick={() => onPromoteNote(item.id)}
                          >
                            升格为论点
                          </button>
                        )}
                        {item && activeClaim && (
                          <button
                            type="button"
                            disabled={disabled}
                            title={`挂入论点「${activeClaim.title || '未命名论点'}」的论证补充`}
                            onClick={() => onAttachNote(item.id, activeClaim.id)}
                          >
                            挂入论点
                          </button>
                        )}
                        <button type="button" disabled={disabled} onClick={startEditing}>
                          编辑
                        </button>
                        <button
                          type="button"
                          className="is-danger"
                          disabled={disabled}
                          onClick={() => deleteNote(card)}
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
                    {paperId && (
                      <SendButton
                        disabled={disabled}
                        take={async () => ({
                          kind: 'material',
                          paperId,
                          objectId: await keptMaterialId(paperId, item),
                        })}
                      />
                    )}
                    <button
                      type="button"
                      onClick={() =>
                        onJumpMaterial ? onJumpMaterial(item) : onOpenSource(item.source)
                      }
                    >
                      定位 {item.locationLabel || `p.${item.page}`} ↵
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
                  {paperId && (
                    <SendButton
                      disabled={disabled}
                      take={() => ({ kind: 'highlight', paperId, objectId: hl.id })}
                    />
                  )}
                  <button type="button" onClick={() => onOpenSource(hl.source)}>
                    定位 {hl.locationLabel} ↵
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

/** 「送入专题画布…」 beside 「放入白板」 (#54): the canvas is picked in a popover, nothing here moves. */
function SendButton({
  disabled,
  take,
}: {
  disabled: boolean;
  take: () => ObjectToSend | Promise<ObjectToSend>;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={(event) => askSendToCanvas(event.currentTarget, async () => take())}
    >
      送入专题画布…
    </button>
  );
}
