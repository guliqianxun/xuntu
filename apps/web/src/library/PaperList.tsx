import type { DragEvent, MutableRefObject } from 'react';
import {
  Badge,
  type BadgeTone,
  EntityRowCard,
  FormatBadge,
  formatPaperExpandLabel,
  isRedundantFilename,
} from '../ui';
import { Seal } from '../critique/Seal';
import { PaperParsing } from './PaperParsing';
import {
  familyLastOpenedAt,
  formatBadgeInfo,
  formatRelativeReadTime,
  resolveDraggedPaperIds,
  toggleRowSelection,
  type CollectionOption,
  type FormatPluginInfo,
  type LibraryPaper,
  type PaperAssetsTree,
  type SinglePaperAssets,
} from './library-state';
import { rowFieldDisplays, type FieldDefinition, type PaperGroup } from './custom-fields';
import './paper-list.css';

const TEX_SYMBOL_REPLACEMENTS: readonly [RegExp, string][] = [
  [/\\sum\b/g, '∑'],
  [/\\prod\b/g, '∏'],
  [/\\int\b/g, '∫'],
  [/\\infty\b/g, '∞'],
  [/\\approx\b/g, '≈'],
  [/\\neq\b|\\ne\b/g, '≠'],
  [/\\leq\b|\\le\b/g, '≤'],
  [/\\geq\b|\\ge\b/g, '≥'],
  [/\\times\b/g, '×'],
  [/\\cdot\b/g, '·'],
  [/\\pm\b/g, '±'],
  [/\\in\b/g, '∈'],
  [/\\notin\b/g, '∉'],
  [/\\subset\b/g, '⊂'],
  [/\\subseteq\b/g, '⊆'],
  [/\\to\b|\\rightarrow\b/g, '→'],
  [/\\leftarrow\b/g, '←'],
  [/\\Rightarrow\b/g, '⇒'],
  [/\\nabla\b/g, '∇'],
  [/\\partial\b/g, '∂'],
  [/\\alpha\b/g, 'α'],
  [/\\beta\b/g, 'β'],
  [/\\gamma\b/g, 'γ'],
  [/\\delta\b/g, 'δ'],
  [/\\varepsilon\b|\\epsilon\b/g, 'ε'],
  [/\\theta\b/g, 'θ'],
  [/\\lambda\b/g, 'λ'],
  [/\\mu\b/g, 'μ'],
  [/\\sigma\b/g, 'σ'],
  [/\\tau\b/g, 'τ'],
  [/\\omega\b/g, 'ω'],
  [/\\Delta\b/g, 'Δ'],
  [/\\Omega\b/g, 'Ω'],
  [/\\ell\b/g, 'ℓ'],
];

function formatAssetMaterialPreview(
  kind: string,
  rawTitle: string | null | undefined,
  fallbackLabel: string,
): string {
  const trimmed = (rawTitle || '').trim();
  if (!trimmed) return fallbackLabel;
  if (kind !== 'equation' && !trimmed.includes('\\') && !trimmed.includes('$')) {
    return trimmed;
  }
  let text = trimmed
    .replace(/^\$\$+|\$\$+$/g, '')
    .replace(/^\$|\$$/g, '')
    .replace(/^\\\[|\\\]$/g, '')
    .replace(/^\\\(|\\\)$/g, '')
    .replace(/\\begin\{[a-zA-Z*]+\}|\\end\{[a-zA-Z*]+\}/g, ' ')
    .replace(/\\(?:tag|label)\{[^{}]*\}/g, '')
    .replace(
      /\\(?:displaystyle|textstyle|scriptstyle|scriptscriptstyle|limits|nolimits|left|right|[bB]ig+[lr]?|quad|qquad)\b/g,
      ' ',
    )
    .replace(/\\[,;!:]/g, ' ');
  for (let pass = 0; pass < 3; pass += 1) {
    text = text.replace(
      /\\(?:text|textbf|textit|textrm|mathrm|mathbf|mathcal|mathbb|mathsf|mathtt|operatorname|mbox|hbox|bm|boldsymbol)\{([^{}]*)\}/g,
      '$1',
    );
    text = text.replace(/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, '($1)/($2)');
    text = text.replace(/\\sqrt\{([^{}]+)\}/g, '√($1)');
  }
  for (const [pattern, sym] of TEX_SYMBOL_REPLACEMENTS) {
    text = text.replace(pattern, sym);
  }
  text = text
    .replace(/\\\\/g, ' ')
    .replace(/&/g, ' ')
    .replace(/\\([a-zA-Z]+)/g, '$1')
    .replace(/[{}]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return text || fallbackLabel;
}

/** A row's parsed figures, tables and formulas, and its marks, opening the reader on click. */
function renderAssetChips(
  assets: SinglePaperAssets,
  targetPaperId: string,
  onOpen: (id: string) => void,
) {
  const hasAny =
    assets.has_canonical_parse ||
    assets.counts.figures > 0 ||
    assets.counts.tables > 0 ||
    assets.counts.equations > 0 ||
    assets.counts.highlights > 0 ||
    assets.counts.ink_strokes > 0;
  if (!hasAny) {
    return <p className="paper-tree-empty">暂无已解析图表或标注素材。</p>;
  }
  return (
    <div className="paper-tree-assets">
      <div className="paper-tree-summary">
        {assets.has_canonical_parse && (
          <Badge tone="ok">
            {assets.parser_provider === 'local_vlm' ? 'VLM 解析' : '云端解析'}
          </Badge>
        )}
        {assets.counts.figures > 0 && <Badge tone="neutral">图 {assets.counts.figures}</Badge>}
        {assets.counts.tables > 0 && <Badge tone="neutral">表 {assets.counts.tables}</Badge>}
        {assets.counts.equations > 0 && (
          <Badge tone="neutral">公式 {assets.counts.equations}</Badge>
        )}
        {assets.counts.highlights > 0 && (
          <Badge tone="neutral">标注 {assets.counts.highlights}</Badge>
        )}
        {assets.counts.ink_strokes > 0 && (
          <Badge tone="neutral">画笔 {assets.counts.ink_strokes}</Badge>
        )}
      </div>
      {assets.materials.length > 0 && (
        <ul className="paper-tree-materials">
          {assets.materials.slice(0, 12).map((mat) => {
            const previewText = formatAssetMaterialPreview(mat.kind, mat.title, mat.label);
            return (
              <li key={`${targetPaperId}:${mat.id}`}>
                <button
                  type="button"
                  className="paper-tree-material-btn"
                  onClick={() => onOpen(targetPaperId)}
                  title={`打开查看：${mat.label} ${previewText}`}
                >
                  <span className={`asset-kind-tag is-${mat.kind}`}>{mat.label}</span>
                  <span className="asset-material-title">{previewText}</span>
                  <small>{mat.location}</small>
                </button>
              </li>
            );
          })}
          {assets.total_materials > 12 && (
            <li className="paper-tree-more">
              <button type="button" className="text-button" onClick={() => onOpen(targetPaperId)}>
                在阅读器中查看全部 {assets.total_materials} 项图表公式 →
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

/** The list rows: group headers, then each paper with its attachments folded under it. */
export function PaperList({
  listItems,
  collapsedKeys,
  toggleGroup,
  childrenByParent,
  labelsByPaper,
  formatPlugins,
  fields,
  groupFieldKey,
  expandedItems,
  assetsByPaper,
  loadingAssets,
  activeSelectedIds,
  lastReadTopPaper,
  copiedBibId,
  attachingMissingId,
  detachingIds,
  menuPaperId,
  draggable,
  draggingPaperIds,
  startPaperDrag,
  setDraggingPaperIds,
  lastCheckedIdRef,
  setSelectedPaperIds,
  onOpen,
  onPapersChanged,
  triggerAttachMissingPdf,
  openRowMenu,
  toggleExpandItem,
  detachChild,
  setDeletingPaper,
}: {
  listItems: (PaperGroup | LibraryPaper)[];
  collapsedKeys: string[];
  toggleGroup: (key: string) => void;
  childrenByParent: Map<string, LibraryPaper[]>;
  labelsByPaper: Map<string, CollectionOption[]>;
  formatPlugins: FormatPluginInfo[];
  fields: FieldDefinition[];
  groupFieldKey: string | undefined;
  expandedItems: Set<string>;
  assetsByPaper: Record<string, PaperAssetsTree>;
  loadingAssets: Set<string>;
  activeSelectedIds: Set<string>;
  lastReadTopPaper: LibraryPaper | null;
  copiedBibId: string | null;
  attachingMissingId: string | null;
  detachingIds: Set<string>;
  /** The paper whose ⋯ menu is open. */
  menuPaperId: string | undefined;
  draggable: boolean;
  draggingPaperIds: string[];
  startPaperDrag: (event: DragEvent<HTMLElement>, ids: string[], singleTitle?: string) => void;
  setDraggingPaperIds: (ids: string[]) => void;
  lastCheckedIdRef: MutableRefObject<string | null>;
  setSelectedPaperIds: Parameters<typeof toggleRowSelection>[1];
  onOpen: (id: string) => void;
  onPapersChanged: () => void;
  triggerAttachMissingPdf: (paperId: string) => void;
  openRowMenu: (paper: LibraryPaper, childCount: number, trigger: HTMLButtonElement) => void;
  toggleExpandItem: (paperId: string) => void;
  detachChild: (childId: string, parentId: string) => Promise<void>;
  setDeletingPaper: (target: { paper: LibraryPaper; childCount: number }) => void;
}) {
  const visiblePapers = listItems.filter((item): item is LibraryPaper => !('papers' in item));
  return (
    <div
      className={`paper-list${activeSelectedIds.size > 0 ? ' has-selection' : ''}`}
      data-card-surface="list"
    >
      {listItems.map((item) => {
        if ('papers' in item) {
          const collapsed = collapsedKeys.includes(item.key);
          return (
            <header key={`group:${item.key}`} className="inbox-feed-group-head library-group-head">
              <button
                type="button"
                className="inbox-feed-group-toggle"
                aria-expanded={!collapsed}
                onClick={() => toggleGroup(item.key)}
              >
                <span className="inbox-feed-group-caret" aria-hidden="true">
                  {collapsed ? '▸' : '▾'}
                </span>
                <strong>{item.label}</strong>
                <Badge tone="neutral">{item.papers.length} 篇</Badge>
              </button>
            </header>
          );
        }
        const paper = item;
        const children = childrenByParent.get(paper.id) || [];
        const labels = labelsByPaper.get(paper.id) || [];
        const badge = formatBadgeInfo(paper, formatPlugins);
        const missingPdf = paper.media_kind !== 'web' && paper.readable === false;
        const expandLabel = formatPaperExpandLabel(children.length, paper.state === 'ready');
        const expanded = Boolean(expandLabel) && expandedItems.has(paper.id);
        const tree = assetsByPaper[paper.id];
        const isLoadingTree = loadingAssets.has(paper.id);
        const isChecked = activeSelectedIds.has(paper.id);
        const isJustRead = Boolean(lastReadTopPaper && lastReadTopPaper.id === paper.id);
        const openedTs = familyLastOpenedAt(paper, childrenByParent);
        const readAgo = isJustRead ? '刚刚阅读' : formatRelativeReadTime(openedTs);
        const fieldDisplays = rowFieldDisplays(paper, fields, groupFieldKey);
        const bibMeta = [
          paper.author || (paper.authors || []).slice(0, 3).join('; '),
          paper.year,
          paper.venue_text ?? paper.venue,
          paper.citation_key ? `[${paper.citation_key}]` : '',
        ]
          .filter(Boolean)
          .join(' · ');
        // Kept out of the ellipsised text, so a long venue cannot cut 「一区」 off.
        const fieldMeta = fieldDisplays.meta.join(' · ');
        const metaParts = [
          !isRedundantFilename(paper.title, paper.filename) ? paper.filename : '',
          paper.media_kind === 'web'
            ? `${paper.block_count || 1} 个语义块`
            : `${paper.page_count} 页`,
          children.length > 0 ? `${children.length} 个挂接附件` : '',
          readAgo && !isJustRead ? readAgo : '',
        ].filter(Boolean);
        const rowChips: {
          key: string;
          label: string;
          tooltip: string;
          tone: BadgeTone;
        }[] = [
          ...labels.map((item) => ({
            key: `col:${item.id}`,
            label: item.name,
            tooltip: `${item.source === 'zotero' ? 'Zotero' : '我的分类'} / ${item.path}`,
            tone: (item.source === 'zotero' ? 'neutral' : 'accent') as 'neutral' | 'accent',
          })),
          ...fieldDisplays.badges.map((badge) => ({
            key: badge.key,
            label: badge.label,
            tooltip: badge.title,
            tone: badge.tone,
          })),
        ];
        const visibleRowChips = rowChips.slice(0, 2);
        const overflowChipCount = rowChips.length - visibleRowChips.length;
        const allChipsTooltip = rowChips.map((chip) => chip.tooltip).join(' · ');
        const showTagsRow = Boolean(
          expandLabel ||
          isJustRead ||
          missingPdf ||
          copiedBibId === paper.id ||
          paper.critique ||
          rowChips.length > 0,
        );
        return (
          <EntityRowCard
            as="article"
            key={paper.id}
            data-paper-id={paper.id}
            selected={isChecked}
            expanded={expanded}
            highlighted={isJustRead}
            draggable={draggable}
            onDragStart={(event) => {
              const ids = resolveDraggedPaperIds(paper.id, activeSelectedIds);
              startPaperDrag(event, ids, paper.title);
            }}
            onDragEnd={() => setDraggingPaperIds([])}
            className={`organized-paper-item${isJustRead ? ' is-last-read' : ''}${
              draggingPaperIds.includes(paper.id) ? ' is-dragging' : ''
            }`}
            checkboxAriaLabel={`选择文献：${paper.title}`}
            checkboxTitle="勾选批量整理、对比或导出（按住 Shift 可连选，选中后可拖入左侧分类）"
            checked={isChecked}
            onToggleCheck={(shiftKey) =>
              toggleRowSelection(
                lastCheckedIdRef,
                setSelectedPaperIds,
                visiblePapers.map((row) => row.id),
                paper.id,
                Boolean(shiftKey),
              )
            }
            badge={<FormatBadge label={badge.label} kindClassName={badge.className} />}
            actions={
              <>
                {missingPdf ? (
                  <button
                    type="button"
                    className="button small paper-relink-btn"
                    disabled={attachingMissingId === paper.id}
                    onClick={() => triggerAttachMissingPdf(paper.id)}
                  >
                    {attachingMissingId === paper.id ? '校验中…' : '补齐 PDF'}
                  </button>
                ) : (
                  paper.media_kind !== 'web' && (
                    <PaperParsing paper={paper} onChanged={onPapersChanged} />
                  )
                )}
                <button
                  type="button"
                  className="button small paper-more-btn"
                  aria-haspopup="menu"
                  aria-expanded={menuPaperId === paper.id}
                  aria-label={`更多操作：${paper.title}`}
                  title="更多操作（BibTeX、题录、分类、合并、删除）"
                  onClick={(event) => openRowMenu(paper, children.length, event.currentTarget)}
                >
                  ⋯
                </button>
              </>
            }
            expandedContent={
              <>
                {isLoadingTree && !tree && (
                  <p className="paper-tree-empty">正在读取解析素材与挂载附件…</p>
                )}
                {tree && renderAssetChips(tree.primary, paper.id, onOpen)}
                {children.length > 0 && (
                  <div className="paper-tree-attachments">
                    <div className="paper-tree-section-label">挂接附件（{children.length}）</div>
                    {children.map((child) => {
                      const childBadge = formatBadgeInfo(child, formatPlugins);
                      const childAssetEntry = tree?.attachments.find(
                        (item) => item.paper.id === child.id,
                      );
                      return (
                        <div key={child.id} className="paper-child-node">
                          <div className="paper-child-row">
                            <button
                              type="button"
                              className="paper-child-open"
                              onClick={() => onOpen(child.id)}
                            >
                              <FormatBadge
                                label={childBadge.label}
                                kindClassName={childBadge.className}
                                mini
                              />
                              <span className="paper-child-meta">
                                <strong>{child.title}</strong>
                                <small>
                                  {child.media_kind === 'web'
                                    ? `${child.block_count || 1} 个语义块`
                                    : `${child.page_count} 页`}
                                  {!isRedundantFilename(child.title, child.filename)
                                    ? ` · ${child.filename}`
                                    : ''}
                                </small>
                              </span>
                            </button>
                            <div className="paper-child-actions">
                              {child.media_kind !== 'web' && child.readable === false ? (
                                <button
                                  type="button"
                                  className="button small paper-relink-btn"
                                  disabled={attachingMissingId === child.id}
                                  onClick={() => triggerAttachMissingPdf(child.id)}
                                >
                                  {attachingMissingId === child.id ? '校验中…' : '补齐 PDF'}
                                </button>
                              ) : (
                                child.media_kind !== 'web' && (
                                  <PaperParsing paper={child} onChanged={onPapersChanged} />
                                )
                              )}
                              <button
                                type="button"
                                className="button small"
                                disabled={detachingIds.has(child.id)}
                                title="移出当前主体，恢复为独立顶层文献"
                                onClick={() => void detachChild(child.id, paper.id)}
                              >
                                独立
                              </button>
                              <button
                                type="button"
                                className="button small paper-delete-btn"
                                onClick={() => setDeletingPaper({ paper: child, childCount: 0 })}
                              >
                                删除
                              </button>
                            </div>
                          </div>
                          {childAssetEntry &&
                            renderAssetChips(childAssetEntry.assets, child.id, onOpen)}
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            }
          >
            <button type="button" className="ui-entity-primary" onClick={() => onOpen(paper.id)}>
              <strong className="ui-entity-title">{paper.title}</strong>
              {(bibMeta || fieldMeta) && (
                <small className="ui-entity-subline paper-subline">
                  <span className="paper-subline-text">{bibMeta}</span>
                  {fieldMeta && (
                    <span className="paper-subline-fields">
                      {bibMeta && '\u00a0· '}
                      {fieldMeta}
                    </span>
                  )}
                </small>
              )}
              {metaParts.length > 0 && (
                <small className="ui-entity-meta">{metaParts.join(' · ')}</small>
              )}
            </button>
            {showTagsRow && (
              <div className="ui-entity-tags">
                {expandLabel && (
                  <button
                    type="button"
                    className="ui-expand-pill"
                    aria-expanded={expanded}
                    aria-label={
                      expanded
                        ? `收起${expandLabel}：${paper.title}`
                        : `展开${expandLabel}：${paper.title}`
                    }
                    onClick={() => toggleExpandItem(paper.id)}
                  >
                    {expandLabel} {expanded ? '▴' : '▾'}
                  </button>
                )}
                {isJustRead && <Badge tone="accent">刚刚阅读</Badge>}
                {copiedBibId === paper.id && <Badge tone="ok">✓ 已复制 BibTeX</Badge>}
                {missingPdf && <Badge tone="warn">待补齐 PDF</Badge>}
                {paper.critique?.grade && (
                  <Seal grade={paper.critique.grade} reason={paper.critique.reason} />
                )}
                {Boolean(paper.critique?.problem_count) && (
                  <small className="zhu-ink">朱批 {paper.critique?.problem_count}</small>
                )}
                {visibleRowChips.map((chip) => (
                  <Badge key={chip.key} tone={chip.tone} title={chip.tooltip}>
                    {chip.label}
                  </Badge>
                ))}
                {overflowChipCount > 0 && (
                  <span className="paper-tag-overflow" title={allChipsTooltip}>
                    +{overflowChipCount}
                  </span>
                )}
              </div>
            )}
          </EntityRowCard>
        );
      })}
    </div>
  );
}
