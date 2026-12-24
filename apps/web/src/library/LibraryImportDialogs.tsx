import { useCallback, useEffect, useState, type RefObject } from 'react';
import { OPEN_LIBRARY_ACTION_EVENT } from '../app/onboarding';
import { OPEN_ZOTERO_IMPORT_EVENT } from '../app/app-preferences';
import { OPEN_SETTINGS_EVENT } from '../app/ServerSettings';
import { track } from '../app/usage';
import { BatchImportDialog } from './BatchImportDialog';
import type { Organization } from './library-state';
import { WebImportDialog, type WebImportJob } from './WebImportDialog';
import { ZoteroImport } from './ZoteroImport';
import '../ui/popover.css';

/**
 * The 导入 ▾ menu and the import dialogs it opens (also opened by the Zotero import and
 * batch-import events). Their open state lives here, so opening one does not re-render the list.
 */
export function LibraryImportDialogs({
  importPopoverRef,
  showMenu,
  defaultImportMode,
  organization,
  selected,
  setSelected,
  onSelectImported,
  onManageRss,
  onImported,
  onPapersChanged,
  onWebJobQueued,
  refresh,
  flashNotice,
}: {
  importPopoverRef: RefObject<HTMLDivElement | null>;
  /** The 导入 ▾ menu exists only beside its trigger, outside the inbox. */
  showMenu: boolean;
  defaultImportMode: 'directory' | 'server';
  organization: Organization | null;
  selected: string;
  setSelected: (update: string | ((prev: string) => string)) => void;
  /** Select freshly imported papers, so they can be filed right away. */
  onSelectImported: (ids: string[]) => void;
  onManageRss: () => void;
  onImported: (paper: { id: string }) => void;
  onPapersChanged: () => void;
  onWebJobQueued?: (job: WebImportJob) => void;
  refresh: () => void;
  flashNotice: (text: string) => void;
}) {
  const [showImport, setShowImport] = useState(false);
  const [importModeOverride, setImportModeOverride] = useState<'directory' | 'server' | null>(null);
  const [showWebImport, setShowWebImport] = useState(false);
  const [showBatchImport, setShowBatchImport] = useState(false);

  const hideImportPopover = useCallback(() => {
    try {
      importPopoverRef.current?.hidePopover();
    } catch {
      // Ignore if already closed
    }
  }, [importPopoverRef]);

  useEffect(() => {
    const onOpenZotero = (event: Event) => {
      const mode = (event as CustomEvent<{ mode?: 'directory' | 'server' }>).detail?.mode;
      setImportModeOverride(mode === 'directory' || mode === 'server' ? mode : null);
      setShowImport(true);
    };
    const onLibraryAction = (event: Event) => {
      const action = (event as CustomEvent<{ action?: 'rss' | 'batch_import' }>).detail?.action;
      if (action === 'batch_import') {
        setSelected((prev) => (prev === 'rss' ? 'all' : prev));
        track('library.batch_import');
        setShowBatchImport(true);
      }
    };
    window.addEventListener(OPEN_ZOTERO_IMPORT_EVENT, onOpenZotero);
    window.addEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
    return () => {
      window.removeEventListener(OPEN_ZOTERO_IMPORT_EVENT, onOpenZotero);
      window.removeEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
    };
  }, [setSelected]);

  return (
    <>
      {showMenu && (
        <div
          id="library-import-popover"
          ref={importPopoverRef}
          popover="auto"
          className="anchored-popover library-import-popover"
          role="menu"
          aria-label="更多入库方式"
        >
          <button
            type="button"
            className="popover-menu-item"
            role="menuitem"
            onClick={() => {
              hideImportPopover();
              track('library.batch_import');
              setShowBatchImport(true);
            }}
          >
            <strong>批量导入（PDF + 链接 / DOI）</strong>
          </button>
          <button
            type="button"
            className="popover-menu-item"
            role="menuitem"
            onClick={() => {
              hideImportPopover();
              setShowWebImport(true);
            }}
          >
            <strong>导入单篇网页 / Markdown / 文档</strong>
          </button>
          <button
            type="button"
            className="popover-menu-item"
            role="menuitem"
            onClick={() => {
              hideImportPopover();
              onManageRss();
            }}
          >
            <strong>管理订阅与热榜（HF / GitHub / RSS）</strong>
          </button>
          <hr className="popover-divider" />
          <button
            type="button"
            className="popover-menu-item is-secondary"
            role="menuitem"
            onClick={() => {
              hideImportPopover();
              window.dispatchEvent(
                new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'import' } }),
              );
            }}
          >
            <span>更多文献导入（设置 → 文献导入）</span>
          </button>
        </div>
      )}
      {showBatchImport && (
        <BatchImportDialog
          organization={organization}
          defaultCollectionId={selected.startsWith('local:') ? selected : null}
          onClose={() => setShowBatchImport(false)}
          onMetadata={onPapersChanged}
          onJobsQueued={(jobs) => {
            for (const job of jobs) onWebJobQueued?.(job);
          }}
          onCompleted={(summary) => {
            onPapersChanged();
            refresh();
            if (summary.collectionId && selected !== summary.collectionId) {
              setSelected(summary.collectionId);
            } else if (!summary.collectionId && summary.uploadedIds.length > 0) {
              onSelectImported(summary.uploadedIds);
            }
            const parts: string[] = [];
            if (summary.uploadedCount > 0) parts.push(`本地入库 ${summary.uploadedCount} 篇`);
            if (summary.queuedCount > 0) parts.push(`后台抓取 ${summary.queuedCount} 条`);
            if (summary.collectionName) parts.push(`归入「${summary.collectionName}」`);
            else if (summary.uploadedIds.length > 0) parts.push('已自动选中，可拖入左侧分类');
            if (parts.length > 0) {
              flashNotice(`批量导入已开始：${parts.join(' · ')}。`);
            }
          }}
        />
      )}
      {showWebImport && (
        <WebImportDialog
          onClose={() => setShowWebImport(false)}
          onImported={(material) => {
            setShowWebImport(false);
            onImported(material);
          }}
          onJobQueued={(job) => {
            setShowWebImport(false);
            onWebJobQueued?.(job);
          }}
        />
      )}
      {showImport && (
        <ZoteroImport
          defaultMode={importModeOverride ?? defaultImportMode}
          onClose={() => {
            setShowImport(false);
            setImportModeOverride(null);
          }}
          onRefreshed={() => {
            refresh();
            onPapersChanged();
          }}
          onImported={(paper) => {
            setShowImport(false);
            setImportModeOverride(null);
            onImported(paper);
          }}
        />
      )}
    </>
  );
}
