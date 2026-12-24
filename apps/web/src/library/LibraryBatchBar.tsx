import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
  type Dispatch,
  type SetStateAction,
} from 'react';
import { api } from '../app/api';
import { copyAsyncTextToClipboard } from '../app/clipboard';
import type { CustomFieldSchema } from './custom-fields';
import { BatchCollectionsDialog, BatchDeletePapersDialog } from './LibraryDialogs';
import type { LibraryPaper, Organization } from './library-state';
import { PaperComparisonDialog } from './PaperComparisonDialog';
import { BatchFieldsDialog } from './PaperFieldsDialog';
import { emitRssChanged } from './rss-types';
import '../ui/popover.css';
import './library-batch-bar.css';

function syncAbovePopoverFallbackPosition(
  popoverEl: HTMLElement | null,
  triggerEl: HTMLElement | null,
): void {
  if (!popoverEl || !triggerEl) return;
  const rect = triggerEl.getBoundingClientRect();
  const estWidth = 188;
  const estHeight = 96;
  const maxLeft = Math.max(8, window.innerWidth - estWidth - 8);
  const left = Math.max(8, Math.min(rect.right - estWidth, maxLeft));
  const top = Math.max(8, rect.top - estHeight - 8);
  popoverEl.style.setProperty('--popover-left', `${Math.round(left)}px`);
  popoverEl.style.setProperty('--popover-top', `${Math.round(top)}px`);
}

/** The bar that floats up once a row is ticked, its BibTeX menu, and the dialogs it opens. */
export function LibraryBatchBar({
  showBatchBar,
  organization,
  fieldSchema,
  topLevelPapers,
  selectedTopPapers,
  activeSelectedIds,
  filtered,
  setSelectedPaperIds,
  startPaperDrag,
  setDraggingPaperIds,
  onOpenComparison,
  onOpen,
  onPapersChanged,
  refresh,
  saveOrganization,
  clearAssets,
  flashNotice,
  setError,
  onSendToCanvas,
}: {
  showBatchBar: boolean;
  organization: Organization | null;
  fieldSchema: CustomFieldSchema | null;
  topLevelPapers: LibraryPaper[];
  selectedTopPapers: LibraryPaper[];
  activeSelectedIds: Set<string>;
  filtered: LibraryPaper[];
  setSelectedPaperIds: Dispatch<SetStateAction<Set<string>>>;
  startPaperDrag: (event: DragEvent<HTMLElement>, ids: string[], singleTitle?: string) => void;
  setDraggingPaperIds: (ids: string[]) => void;
  onOpenComparison?: (paperIds: string[]) => void;
  onOpen: (id: string) => void;
  onPapersChanged: () => void;
  refresh: () => void;
  saveOrganization: (value: Organization) => void;
  clearAssets: () => void;
  flashNotice: (text: string) => void;
  setError: (message: string) => void;
  onSendToCanvas: (paperIds: string[]) => void;
}) {
  const [showFallbackComparison, setShowFallbackComparison] = useState(false);
  const [showBatchCollections, setShowBatchCollections] = useState(false);
  const [showBatchDelete, setShowBatchDelete] = useState(false);
  const [showBatchFields, setShowBatchFields] = useState(false);
  const [batchMetaProgress, setBatchMetaProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);
  const [batchBibBusy, setBatchBibBusy] = useState(false);
  const [batchBibCopied, setBatchBibCopied] = useState(false);
  const batchBibCopiedTimerRef = useRef<number | null>(null);
  const batchBibPopoverRef = useRef<HTMLDivElement>(null);

  useEffect(
    () => () => {
      if (batchBibCopiedTimerRef.current !== null) {
        window.clearTimeout(batchBibCopiedTimerRef.current);
      }
    },
    [],
  );

  const allFilteredSelected =
    filtered.length > 0 && filtered.every((paper) => activeSelectedIds.has(paper.id));

  async function runBatchExtractMetadata() {
    if (batchMetaProgress) return;
    const candidates = selectedTopPapers.filter(
      (item) => item.media_kind !== 'web' && item.readable !== false,
    );
    if (candidates.length === 0) {
      setError('所选条目中没有可自动提取题录的本地 PDF。');
      return;
    }
    setError('');
    setBatchMetaProgress({ done: 0, total: candidates.length });
    let failed = 0;
    for (let i = 0; i < candidates.length; i += 1) {
      try {
        await api(`/papers/${encodeURIComponent(candidates[i].id)}/metadata/extract`, {
          method: 'POST',
        });
      } catch {
        failed += 1;
      }
      setBatchMetaProgress({ done: i + 1, total: candidates.length });
    }
    setBatchMetaProgress(null);
    onPapersChanged();
    flashNotice(
      failed > 0
        ? `已完成题录提取（成功 ${candidates.length - failed} 篇，失败 ${failed} 篇）。`
        : `已为 ${candidates.length} 篇 PDF 更新题录信息。`,
    );
  }

  async function runBatchExportBibtex(downloadFile: boolean) {
    if (batchBibBusy || selectedTopPapers.length === 0) return;
    const paperIds = selectedTopPapers.map((item) => item.id);
    setBatchBibBusy(true);
    setError('');
    try {
      if (downloadFile) {
        const data = await api<{ count: number; bibtex: string }>('/papers/batch/bibtex', {
          method: 'POST',
          body: JSON.stringify({ paper_ids: paperIds }),
        });
        const blob = new Blob([data.bibtex], { type: 'application/x-bibtex;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = `xuntu-${data.count}-papers.bib`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        flashNotice(`已下载 ${data.count} 篇文献的 .bib 文件。`);
      } else {
        let exportedCount = paperIds.length;
        const { copied, text } = await copyAsyncTextToClipboard(async () => {
          const data = await api<{ count: number; bibtex: string }>('/papers/batch/bibtex', {
            method: 'POST',
            body: JSON.stringify({ paper_ids: paperIds }),
          });
          exportedCount = data.count;
          return data.bibtex;
        });
        if (!text.trim()) {
          throw new Error('所选文献未生成有效的 BibTeX 内容。');
        }
        if (!copied) {
          throw new Error('浏览器阻止了剪贴板写入（非 HTTPS 页面常见），请改点「下载 .bib」。');
        }
        setBatchBibCopied(true);
        if (batchBibCopiedTimerRef.current !== null) {
          window.clearTimeout(batchBibCopiedTimerRef.current);
        }
        batchBibCopiedTimerRef.current = window.setTimeout(() => {
          batchBibCopiedTimerRef.current = null;
          setBatchBibCopied(false);
        }, 2200);
        flashNotice(`已复制 ${exportedCount} 篇文献的 BibTeX 到剪贴板。`);
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBatchBibBusy(false);
    }
  }

  return (
    <>
      {showBatchBar && (
        <div className="library-batch-bar" role="toolbar" aria-label="文献批量操作工具条">
          <div className="library-batch-summary">
            <strong
              className={organization ? 'library-batch-drag-handle' : undefined}
              draggable={Boolean(organization) || undefined}
              title={organization ? '按住拖入左侧「我的分类」可直接归类' : undefined}
              onDragStart={(event) => startPaperDrag(event, [...activeSelectedIds])}
              onDragEnd={() => setDraggingPaperIds([])}
            >
              {organization && (
                <span className="library-drag-grip" aria-hidden="true">
                  ⋮⋮
                </span>
              )}
              已选 {activeSelectedIds.size} 篇
            </strong>
            <button
              type="button"
              className="text-button"
              onClick={() => {
                if (allFilteredSelected) {
                  setSelectedPaperIds((prev) => {
                    const next = new Set(prev);
                    filtered.forEach((p) => next.delete(p.id));
                    return next;
                  });
                } else {
                  setSelectedPaperIds((prev) => {
                    const next = new Set(prev);
                    filtered.forEach((p) => next.add(p.id));
                    return next;
                  });
                }
              }}
            >
              {allFilteredSelected ? '取消全选当前页' : `全选当前列表 (${filtered.length})`}
            </button>
          </div>
          <div className="library-batch-actions">
            <button
              type="button"
              className="button small primary"
              disabled={selectedTopPapers.length < 2}
              title={
                selectedTopPapers.length < 2
                  ? '请至少选择 2 篇文献以生成对比矩阵'
                  : '在「馆藏中心 → 多篇对比矩阵」中并排分析所选文献'
              }
              onClick={() => {
                const ids = selectedTopPapers.map((item) => item.id);
                if (onOpenComparison) onOpenComparison(ids);
                else setShowFallbackComparison(true);
              }}
            >
              送入多篇对比
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={selectedTopPapers.length === 0}
              onClick={() => onSendToCanvas(selectedTopPapers.map((item) => item.id))}
            >
              送入专题画布…
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={!organization}
              onClick={() => setShowBatchCollections(true)}
            >
              批量整理分类
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={Boolean(batchMetaProgress)}
              onClick={() => void runBatchExtractMetadata()}
            >
              {batchMetaProgress
                ? `补全题录 ${batchMetaProgress.done}/${batchMetaProgress.total}…`
                : '批量补全题录'}
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={!fieldSchema}
              onClick={() => setShowBatchFields(true)}
            >
              批量设置字段
            </button>
            <button
              type="button"
              className={`button small batch-secondary-btn${batchBibCopied ? ' is-copied' : ''}`}
              disabled={batchBibBusy}
              popoverTarget="batch-bibtex-popover"
              aria-haspopup="menu"
              style={{ anchorName: '--batch-bibtex-trigger' } as CSSProperties}
              onClick={(event) =>
                syncAbovePopoverFallbackPosition(batchBibPopoverRef.current, event.currentTarget)
              }
            >
              {batchBibBusy ? '导出中…' : batchBibCopied ? '✓ 已复制 BibTeX' : '导出 BibTeX ▾'}
            </button>
            <button
              type="button"
              className="button small paper-delete-btn"
              onClick={() => setShowBatchDelete(true)}
            >
              批量删除
            </button>
            <button
              type="button"
              className="text-button batch-cancel-btn"
              aria-label="取消全部选择"
              onClick={() => setSelectedPaperIds(new Set())}
            >
              取消选择
            </button>
          </div>
        </div>
      )}

      <div
        id="batch-bibtex-popover"
        ref={batchBibPopoverRef}
        popover="auto"
        className="anchored-popover batch-bibtex-popover"
        role="menu"
        aria-label="批量导出 BibTeX 方式"
      >
        <button
          type="button"
          className="popover-menu-item"
          role="menuitem"
          disabled={batchBibBusy}
          onClick={() => {
            void runBatchExportBibtex(false);
            batchBibPopoverRef.current?.hidePopover?.();
          }}
        >
          <span>复制 BibTeX</span>
        </button>
        <button
          type="button"
          className="popover-menu-item"
          role="menuitem"
          disabled={batchBibBusy}
          onClick={() => {
            batchBibPopoverRef.current?.hidePopover?.();
            void runBatchExportBibtex(true);
          }}
        >
          <span>下载 .bib</span>
        </button>
      </div>

      {showBatchFields && fieldSchema && (
        <BatchFieldsDialog
          papers={selectedTopPapers}
          schema={fieldSchema}
          onSaved={(updated) => {
            onPapersChanged();
            flashNotice(`已更新 ${updated} 篇文献的字段。`);
          }}
          onClose={() => setShowBatchFields(false)}
        />
      )}
      {showBatchCollections && organization && (
        <BatchCollectionsDialog
          papers={selectedTopPapers}
          organization={organization}
          onSaved={(value) => {
            saveOrganization(value);
            flashNotice(`已批量更新 ${selectedTopPapers.length} 篇文献的分类归属。`);
          }}
          onConflict={refresh}
          onClose={() => setShowBatchCollections(false)}
        />
      )}
      {showBatchDelete && (
        <BatchDeletePapersDialog
          papers={selectedTopPapers}
          onDeleted={() => {
            setSelectedPaperIds(new Set());
            onPapersChanged();
            refresh();
            clearAssets();
            emitRssChanged();
            flashNotice('已批量删除所选文献。');
          }}
          onClose={() => setShowBatchDelete(false)}
        />
      )}
      {showFallbackComparison && (
        <PaperComparisonDialog
          papers={topLevelPapers}
          initialSelectedIds={
            selectedTopPapers.length >= 2
              ? selectedTopPapers.map((item) => item.id)
              : filtered
                  .filter((item) => !item.critique?.grade?.negative)
                  .slice(0, 4)
                  .map((item) => item.id)
          }
          onOpenPaper={onOpen}
          onClose={() => setShowFallbackComparison(false)}
        />
      )}
    </>
  );
}
