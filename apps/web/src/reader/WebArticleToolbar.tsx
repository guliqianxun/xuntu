import { track } from '../app/usage';
import {
  FLOW_LINE_HEIGHTS,
  FLOW_PAGE_WIDTHS,
  type FlowLineHeight,
  type FlowPageWidth,
  type FlowTypography,
} from './flow-typography';
import {
  CopyBibtexButton,
  ReaderSidebarButton,
  ReaderToolbar,
  inkToggle,
  useNarrowToolbar,
} from './PaperReaderToolbar';
import { ReaderIcon } from './ReaderIcon';
import { WEB_ZOOM_LEVELS } from './reading-progress';
import { WebTextSearch } from './WebTextSearch';
import type { WebSnapshot } from './web-article-state';

const zoomOptions = WEB_ZOOM_LEVELS.map((level) => (
  <option key={level} value={level}>
    {Math.round(level * 100)}%
  </option>
));

/** The flowing documents' controls in the shared reader toolbar: section stepper, progress %, typography, inline notes, ink. */
export function WebArticleToolbar({
  paperId,
  snapshot,
  outlineCount,
  currentSectionIdx,
  currentSectionTitle,
  progression = null,
  typography,
  onTypographyChange,
  backTo,
  zoom,
  formatBadge,
  busy,
  saving,
  syncError,
  showInlineNotes,
  inkOpen,
  notesOpen,
  immersive = false,
  searchActive,
  onNavigateSection,
  onZoomChange,
  onToggleInlineNotes,
  onToggleInk,
  onToggleNotes,
  onToggleImmersive,
  onSearchNavigate,
  onReload,
}: {
  paperId: string;
  snapshot: WebSnapshot | null;
  outlineCount: number;
  currentSectionIdx: number;
  currentSectionTitle: string;
  /** Whole-book reading progress (0..1), shown beside the section counter once loaded. */
  progression?: number | null;
  /** Per-device flow typography preferences (line height & page width). */
  typography?: FlowTypography;
  onTypographyChange?: (next: FlowTypography) => void;
  /** After a jump, the place it was made from. */
  backTo: string | null;
  zoom: number;
  formatBadge: { className: string; label: string };
  /** A highlight save is in flight (the reload button waits for it). */
  busy: boolean;
  /** Any save (highlights or ink) is in flight. */
  saving: boolean;
  syncError: string;
  showInlineNotes: boolean;
  inkOpen: boolean;
  notesOpen: boolean;
  immersive?: boolean;
  searchActive: boolean;
  onNavigateSection: (direction: -1 | 1) => void;
  onZoomChange: (zoom: number) => void;
  onToggleInlineNotes: () => void;
  onToggleInk: () => void;
  onToggleNotes: () => void;
  onToggleImmersive?: () => void;
  onSearchNavigate: (blockId: string) => void;
  onReload: () => void;
}) {
  // Narrow screens count sections as 12/48, so the way back still fits beside them.
  const narrow = useNarrowToolbar();
  const hasPct = typeof progression === 'number' && Number.isFinite(progression);
  const pctValue = hasPct ? Math.round(Math.min(1, Math.max(0, progression)) * 100) : null;
  const sectionText =
    outlineCount === 0
      ? `${snapshot?.blocks.length || 0} 块`
      : narrow
        ? `${currentSectionIdx + 1}/${outlineCount}`
        : `${currentSectionIdx + 1} / ${outlineCount} 节`;
  const counterTitle =
    pctValue !== null ? `${currentSectionTitle}（全书进度 ${pctValue}%）` : currentSectionTitle;

  return (
    <ReaderToolbar
      label="文档阅读工具"
      paperId={paperId}
      position={
        <>
          <button
            type="button"
            className="reader-icon-button"
            aria-label="上一节"
            title="上一节"
            disabled={outlineCount === 0 || currentSectionIdx <= 0}
            onClick={() => onNavigateSection(-1)}
          >
            <ReaderIcon name="previous" />
          </button>
          <span className="web-section-counter" title={counterTitle}>
            {pctValue !== null ? `${sectionText} · ${pctValue}%` : sectionText}
          </span>
          <button
            type="button"
            className="reader-icon-button"
            aria-label="下一节"
            title="下一节"
            disabled={outlineCount === 0 || currentSectionIdx >= outlineCount - 1}
            onClick={() => onNavigateSection(1)}
          >
            <ReaderIcon name="next" />
          </button>
        </>
      }
      backTo={backTo}
      zoom={{
        value: zoom,
        options: zoomOptions,
        onChange: (value) => {
          track('web.zoom');
          onZoomChange(value);
        },
      }}
      badge={formatBadge}
      status={
        <span
          className={`paper-reader-sync${syncError ? ' needs-attention' : !saving && snapshot ? ' is-synced' : ''}`}
          role="status"
          title={saving ? '正在保存标注…' : syncError || '网页快照与标注已同步保存'}
        >
          <ReaderIcon
            name={saving ? 'clock' : syncError ? 'alert' : !snapshot ? 'clock' : 'check'}
          />
          <span className="reader-sr-only">{saving ? '正在保存标注' : syncError || '已保存'}</span>
        </span>
      }
      tools={[
        {
          label: showInlineNotes ? '隐藏页内批注' : '显示页内批注',
          title: showInlineNotes ? '隐藏页内直显批注卡片' : '在正文段落旁直接显示批注卡片',
          icon: (
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M3.2 4.2h11.6v7.4H8.2l-3.4 2.6v-2.6H3.2V4.2Z"
                stroke="currentColor"
                strokeWidth="1.45"
                strokeLinejoin="round"
              />
              <path
                d="M6 7.2h6M6 9.6h4"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinecap="round"
              />
            </svg>
          ),
          pressed: showInlineNotes,
          onClick: () => {
            track('web.inline-notes');
            onToggleInlineNotes();
          },
        },
        inkToggle(inkOpen, !snapshot, () => {
          track('web.ink');
          onToggleInk();
        }),
      ]}
      actions={
        <>
          <ReaderSidebarButton
            paperId={paperId}
            open={notesOpen}
            onToggle={() => {
              track('web.notes');
              onToggleNotes();
            }}
          />
          <WebTextSearch
            blocks={snapshot?.blocks || []}
            active={searchActive}
            onNavigate={(blockId) => onSearchNavigate(blockId)}
          />
        </>
      }
      immersive={immersive}
      onToggleImmersive={onToggleImmersive}
      menu={(close) => (
        <>
          {typography && onTypographyChange && (
            <>
              <label>
                行距
                <select
                  aria-label="行距"
                  value={typography.lineHeight}
                  onChange={(event) => {
                    track('web.typography.line-height');
                    onTypographyChange({
                      ...typography,
                      lineHeight: event.target.value as FlowLineHeight,
                    });
                  }}
                >
                  {FLOW_LINE_HEIGHTS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                页宽
                <select
                  aria-label="页宽"
                  value={typography.pageWidth}
                  onChange={(event) => {
                    track('web.typography.page-width');
                    onTypographyChange({
                      ...typography,
                      pageWidth: event.target.value as FlowPageWidth,
                    });
                  }}
                >
                  {FLOW_PAGE_WIDTHS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          {snapshot?.origin_url && (
            <a href={snapshot.origin_url} target="_blank" rel="noreferrer">
              打开原始网页 ↗
            </a>
          )}
          <CopyBibtexButton paperId={paperId} />
          <button
            type="button"
            className="button small"
            disabled={busy}
            onClick={() => {
              close();
              onReload();
            }}
          >
            重新载入快照与标注
          </button>
        </>
      )}
      exportNote="含原文段落定位、引文与已保存的网页高亮、批注和框架。"
      meta={
        snapshot && (
          <p className="reader-shortcut-help">
            快照校验：{snapshot.schema} · {snapshot.source_sha256.slice(0, 12)}
          </p>
        )
      }
    />
  );
}
