import { useId, useRef } from 'react';
import type { CSSProperties } from 'react';
import { track } from '../app/usage';
import {
  CopyBibtexButton,
  ReaderBackButton,
  ReaderFullscreenButton,
  ReaderSidebarButton,
} from './PaperReaderToolbar';
import { ReaderIcon } from './ReaderIcon';
import { WebTextSearch } from './WebTextSearch';
import type { WebSnapshot } from './web-article-state';

const WEB_ZOOM_LEVELS = [0.85, 1, 1.15, 1.3, 1.5] as const;

/** Reader top bar: section stepper, zoom, format badge, sync status, toggles, search, tools menu. */
export function WebArticleToolbar({
  paperId,
  snapshot,
  outlineCount,
  currentSectionIdx,
  currentSectionTitle,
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
  const toolsPopoverId = useId();
  const toolsPopoverRef = useRef<HTMLDivElement>(null);
  const toolsAnchorName = `--tools-${toolsPopoverId.replace(/[^a-zA-Z0-9_-]/g, '')}`;

  return (
    <div className="paper-reader-toolbar" role="toolbar" aria-label="文档阅读工具">
      <div className="paper-reader-pages">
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
        <span className="web-section-counter" title={currentSectionTitle}>
          {outlineCount > 0
            ? `${currentSectionIdx + 1} / ${outlineCount} 节`
            : `${snapshot?.blocks.length || 0} 块`}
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
        <span className="reader-toolbar-divider" aria-hidden="true" />
        <label className="reader-zoom" title="缩放比例">
          <span className="reader-sr-only">缩放比例</span>
          <select
            aria-label="缩放比例"
            value={zoom}
            onChange={(event) => {
              track('web.zoom');
              onZoomChange(Number(event.target.value));
            }}
          >
            {WEB_ZOOM_LEVELS.map((level) => (
              <option key={level} value={level}>
                {Math.round(level * 100)}%
              </option>
            ))}
          </select>
        </label>
        <ReaderBackButton to={backTo} />
        <span className="reader-toolbar-divider" aria-hidden="true" />
        <span className={`paper-icon ${formatBadge.className}`}>{formatBadge.label}</span>
      </div>

      <div className="paper-reader-actions">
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
        <button
          type="button"
          className="reader-icon-button"
          aria-label={showInlineNotes ? '隐藏页内批注' : '显示页内批注'}
          aria-pressed={showInlineNotes}
          title={showInlineNotes ? '隐藏页内直显批注卡片' : '在正文段落旁直接显示批注卡片'}
          onClick={() => {
            track('web.inline-notes');
            onToggleInlineNotes();
          }}
        >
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
        </button>
        <button
          type="button"
          className="reader-icon-button"
          aria-label={inkOpen ? '关闭画笔标注' : '画笔标注'}
          aria-pressed={inkOpen}
          disabled={!snapshot}
          title={inkOpen ? '关闭画笔标注栏' : '画笔与荧光笔标注'}
          onClick={() => {
            track('web.ink');
            onToggleInk();
          }}
        >
          <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
            <path
              d="M12.6 2.8L15.2 5.4L6.3 14.3L3 15L3.7 11.7L12.6 2.8Z"
              stroke="currentColor"
              strokeWidth="1.45"
              strokeLinejoin="round"
            />
          </svg>
        </button>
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
        {onToggleImmersive && (
          <ReaderFullscreenButton immersive={immersive} onToggle={onToggleImmersive} />
        )}
        <button
          type="button"
          className="reader-icon-button"
          popoverTarget={toolsPopoverId}
          style={{ anchorName: toolsAnchorName } as CSSProperties}
          aria-label="更多工具"
          title="更多工具"
          onClick={(event) => {
            const pop = toolsPopoverRef.current;
            if (!pop) return;
            const rect = event.currentTarget.getBoundingClientRect();
            const popW = Math.min(280, window.innerWidth - 24);
            pop.style.setProperty('--popover-top', `${Math.round(rect.bottom + 6)}px`);
            pop.style.setProperty(
              '--popover-left',
              `${Math.max(12, Math.min(window.innerWidth - popW - 12, Math.round(rect.right - popW)))}px`,
            );
          }}
        >
          <ReaderIcon name="more" />
        </button>
        <div
          id={toolsPopoverId}
          ref={toolsPopoverRef}
          popover="auto"
          className="anchored-popover reader-tools-popover"
          style={{ '--target-anchor': toolsAnchorName } as CSSProperties}
        >
          <div className="reader-tools-popover-body">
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
                toolsPopoverRef.current?.hidePopover?.();
                onReload();
              }}
            >
              重新载入快照与标注
            </button>
            <section aria-label="一键带溯源导出">
              <p>一键带溯源导出</p>
              <div className="reader-tools-export-links">
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/reading-export?format=markdown`}
                  onClick={() => {
                    track('export.reading.markdown');
                    toolsPopoverRef.current?.hidePopover?.();
                  }}
                >
                  阅读记录 Markdown
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=obsidian_zip`}
                  onClick={() => {
                    track('export.canvas.obsidian_zip');
                    toolsPopoverRef.current?.hidePopover?.();
                  }}
                >
                  Obsidian 资源包 (.zip)
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=docx`}
                  onClick={() => {
                    track('export.canvas.docx');
                    toolsPopoverRef.current?.hidePopover?.();
                  }}
                >
                  Word 图文报告 (.docx)
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=html`}
                  onClick={() => {
                    track('export.canvas.html');
                    toolsPopoverRef.current?.hidePopover?.();
                  }}
                >
                  离线 HTML 画布
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/reading-export?format=json`}
                  onClick={() => {
                    track('export.reading.json');
                    toolsPopoverRef.current?.hidePopover?.();
                  }}
                >
                  阅读记录 JSON
                </a>
              </div>
              <p className="muted">含原文段落定位、引文与已保存的网页高亮、批注和框架。</p>
            </section>
            {snapshot && (
              <p className="reader-shortcut-help">
                快照校验：{snapshot.schema} · {snapshot.source_sha256.slice(0, 12)}
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
