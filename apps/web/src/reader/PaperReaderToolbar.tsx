import { useEffect, useId, useRef, useState, type CSSProperties } from 'react';
import type { TextLayerMode } from './automatic-text-layer';
import { ReaderIcon } from './ReaderIcon';
import { READER_ZOOM_LEVELS } from './reading-progress';
import { copyPaperBibtex } from '../library/copy-bibtex';
import { track } from '../app/usage';

export type ReaderViewMode = 'pdf' | 'split' | 'parsed';

const zoomOptions = READER_ZOOM_LEVELS.map((level) => (
  <option key={level} value={level}>
    {level === 1 ? '最佳宽度' : `${Math.round(level * 100)}%`}
  </option>
));

/** Previous / next, the editable page number and the zoom select. */
export function ReaderPageControls({
  page,
  pageCount,
  zoom,
  onChangePage,
  onZoomChange,
}: {
  page: number;
  pageCount: number;
  zoom: number;
  onChangePage: (page: number) => void;
  onZoomChange: (zoom: number) => void;
}) {
  const [pageInput, setPageInput] = useState('1');
  const editingPage = useRef(false);
  useEffect(() => {
    if (!editingPage.current) setPageInput(String(page));
  }, [page]);

  function commitPageInput() {
    editingPage.current = false;
    const next = Number(pageInput);
    if (Number.isInteger(next) && next >= 1 && next <= pageCount) {
      onChangePage(next);
      setPageInput(String(next));
    } else setPageInput(String(page));
  }

  return (
    <>
      <button
        className="reader-icon-button"
        aria-label="上一页"
        title="上一页"
        disabled={page <= 1}
        onClick={() => onChangePage(page - 1)}
      >
        <ReaderIcon name="previous" />
      </button>
      <label>
        <span className="reader-sr-only">页码</span>
        <input
          aria-label="页码"
          type="number"
          min={1}
          max={pageCount}
          value={pageInput}
          onFocus={() => {
            editingPage.current = true;
          }}
          onChange={(event) => setPageInput(event.target.value)}
          onBlur={commitPageInput}
          onKeyDown={(event) => {
            if (event.key === 'Enter') event.currentTarget.blur();
            if (event.key === 'Escape') {
              setPageInput(String(page));
              editingPage.current = false;
            }
          }}
        />
      </label>
      <span className="reader-page-total">/ {pageCount}</span>
      <button
        className="reader-icon-button"
        aria-label="下一页"
        title="下一页"
        disabled={page >= pageCount}
        onClick={() => onChangePage(page + 1)}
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
            track('reader.zoom');
            onZoomChange(Number(event.target.value));
          }}
        >
          {zoomOptions}
        </select>
      </label>
    </>
  );
}

function goBackToPlace() {
  track('reader.back');
  history.back();
}

/** After a jump: back to the place it was made from. The same step as the browser's own Back. */
export function ReaderBackButton({ to }: { to: string | null }) {
  useEffect(() => {
    if (!to) return;
    // Browsers have this key; the desktop shell does not, and there it must never pass the first page.
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowLeft' || !event.altKey || event.ctrlKey || event.shiftKey) return;
      if (event.target instanceof Element && event.target.closest('input, textarea, select'))
        return;
      event.preventDefault();
      goBackToPlace();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [to]);
  if (!to) return null;
  return (
    <button
      type="button"
      className="reader-back-place"
      title={`回到${to}（Alt + ←）`}
      onClick={goBackToPlace}
    >
      <span aria-hidden="true">↩</span>
      <span>回到{to}</span>
    </button>
  );
}

/** Opens and closes the sidebar in both readers. Closed, it also says what it is. */
export function ReaderSidebarButton({
  paperId,
  open,
  onToggle,
}: {
  paperId: string;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className={`reader-icon-button${open ? '' : ' reader-sidebar-open'}`}
      aria-label={open ? '收起阅读侧栏' : '打开阅读侧栏'}
      aria-expanded={open}
      aria-controls={`paper-notes-${paperId}`}
      title={open ? '收起阅读侧栏' : '打开阅读侧栏：章节、图表公式、标注与笔记'}
      onClick={onToggle}
    >
      <ReaderIcon name="notes" />
      {!open && <span>侧栏</span>}
    </button>
  );
}

/** One-click immersive/fullscreen reading toggle shared by both readers. */
export function ReaderFullscreenButton({
  immersive,
  onToggle,
}: {
  immersive: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className="reader-icon-button"
      aria-label={immersive ? '退出全屏阅读' : '全屏阅读'}
      aria-pressed={immersive}
      title={immersive ? '退出全屏阅读（Esc / Shift + F）' : '全屏阅读（Shift + F）'}
      onClick={onToggle}
    >
      <ReaderIcon name={immersive ? 'collapse' : 'expand'} />
    </button>
  );
}

/** In the tools menu of both readers: cite what is being read without going back to the library. */
export function CopyBibtexButton({ paperId }: { paperId: string }) {
  const [result, setResult] = useState('');
  return (
    <>
      <button
        type="button"
        className="button small"
        onClick={() => {
          copyPaperBibtex(paperId).then(
            () => setResult('已复制 BibTeX，可以直接粘贴。'),
            (failure: Error) => setResult(failure.message),
          );
        }}
      >
        复制 BibTeX
      </button>
      {result && <p role="status">{result}</p>}
    </>
  );
}

/** PDF / side-by-side / parsed view switch, plus the parsed text layer toggle. */
export function ReaderViewSwitcher({
  readerViewMode,
  onViewModeChange,
  hasMachineLayout,
  textLayerMode,
  onToggleMachineText,
}: {
  readerViewMode: ReaderViewMode;
  onViewModeChange: (mode: ReaderViewMode) => void;
  hasMachineLayout: boolean;
  textLayerMode: TextLayerMode;
  onToggleMachineText: () => void;
}) {
  return (
    <>
      <span className="reader-toolbar-divider" aria-hidden="true" />
      <div className="reader-view-switcher" role="group" aria-label="阅读视图切换">
        <button
          type="button"
          aria-pressed={readerViewMode === 'pdf'}
          onClick={() => {
            track('reader.view.pdf');
            onViewModeChange('pdf');
          }}
          title="仅显示原始 PDF"
        >
          PDF 原文
        </button>
        <button
          type="button"
          aria-pressed={readerViewMode === 'split'}
          onClick={() => {
            track('reader.view.split');
            onViewModeChange('split');
          }}
          title="左侧原始 PDF，右侧同步展示 VLM / 标准解析全文"
        >
          原文对照
        </button>
        <button
          type="button"
          aria-pressed={readerViewMode === 'parsed'}
          onClick={() => {
            track('reader.view.parsed');
            onViewModeChange('parsed');
          }}
          title="切换为完整结构化解析阅读视图（公式、表格、标题）"
        >
          解析全文
        </button>
      </div>
      {hasMachineLayout && readerViewMode !== 'parsed' && (
        <button
          type="button"
          className={textLayerMode === 'machine' ? 'parsed-doc-pill is-active' : 'parsed-doc-pill'}
          aria-pressed={textLayerMode === 'machine'}
          onClick={() => {
            track('reader.machine-text');
            onToggleMachineText();
          }}
          title={
            textLayerMode === 'machine'
              ? '当前已启用解析文字层（VLM）替换原生 PDF 选文层；点击恢复自动模式'
              : '点击用 VLM 解析文字层替换 PDF 原生选文层'
          }
        >
          {textLayerMode === 'machine' ? '已用解析文字层' : '用解析文字层'}
        </button>
      )}
    </>
  );
}

/** The "more tools" button with its anchored popover: save, draft, reload and exports. */
export function ReaderToolsPopover({
  paperId,
  page,
  dirty,
  busy,
  conflict,
  hasWorkspace,
  textLayerMode,
  onTextLayerModeChange,
  onSave,
  onDownloadDraft,
  onReadLatest,
}: {
  paperId: string;
  page: number;
  dirty: boolean;
  busy: boolean;
  conflict: boolean;
  hasWorkspace: boolean;
  textLayerMode: TextLayerMode;
  onTextLayerModeChange: (mode: TextLayerMode) => void;
  onSave: () => void;
  onDownloadDraft: () => void;
  onReadLatest: () => void;
}) {
  const toolsPopoverId = useId();
  const toolsPopoverRef = useRef<HTMLDivElement>(null);
  const toolsAnchorName = `--tools-${toolsPopoverId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  return (
    <>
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
          <button
            type="button"
            className="button small"
            disabled={!dirty || busy || conflict}
            onClick={() => {
              toolsPopoverRef.current?.hidePopover?.();
              onSave();
            }}
          >
            保存标注
          </button>
          <a
            href={`/api/papers/${encodeURIComponent(paperId)}/pdf#page=${page}`}
            target="_blank"
            rel="noreferrer"
          >
            打开原始 PDF ↗
          </a>
          <CopyBibtexButton paperId={paperId} />
          <label>
            文字选择方式
            <select
              value={textLayerMode}
              onChange={(event) => onTextLayerModeChange(event.target.value as TextLayerMode)}
            >
              <option value="auto">自动（推荐）</option>
              <option value="native">仅原生 PDF 文字</option>
              <option value="machine">优先解析文字层（VLM / OCR）</option>
            </select>
          </label>
          <button
            type="button"
            className="button small"
            disabled={!hasWorkspace || busy}
            onClick={() => {
              toolsPopoverRef.current?.hidePopover?.();
              onDownloadDraft();
            }}
          >
            下载标注草稿
          </button>
          <button
            type="button"
            className="button small"
            disabled={busy}
            onClick={() => {
              toolsPopoverRef.current?.hidePopover?.();
              onReadLatest();
            }}
          >
            {dirty ? '读取最新版本并比较' : '重新载入标注'}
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
            <p className="muted">含页码、原话引文与已保存的批注/框架（不含 PDF 原件）。</p>
          </section>
        </div>
      </div>
    </>
  );
}
