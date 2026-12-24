// The reader toolbar both readers share (#74): PaperReader and WebArticleToolbar hand ReaderToolbar
// their own controls; the bar, its ⋯ menu, the exports and the narrow-screen budget live here.
import {
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type ReactNode,
} from 'react';
import type { TextLayerMode } from './automatic-text-layer';
import { ReaderIcon } from './ReaderIcon';
import { READER_ZOOM_LEVELS } from './reading-progress';
import { copyPaperBibtex } from '../library/copy-bibtex';
import { track } from '../app/usage';
import '../ui/popover.css';

export type ReaderViewMode = 'pdf' | 'split' | 'parsed';

/** At this width and below the bar keeps what is used all the time; the rest moves into ⋯. */
const NARROW = '(max-width: 540px)';

function subscribeNarrow(onChange: () => void) {
  const query = window.matchMedia?.(NARROW);
  query?.addEventListener('change', onChange);
  return () => query?.removeEventListener('change', onChange);
}

/** Whether the reader toolbar is on its narrow-screen budget; without matchMedia, never. */
export function useNarrowToolbar(): boolean {
  return useSyncExternalStore(subscribeNarrow, () => window.matchMedia?.(NARROW).matches ?? false);
}

/** A toggle that sits in the bar on wide screens and in ⋯ on narrow ones. */
export type ReaderTool = {
  /** The button's name in the bar, its text in ⋯. */
  label: string;
  title: string;
  icon: ReactNode;
  pressed?: boolean;
  disabled?: boolean;
  onClick: () => void;
};

/** The zoom select, in the bar or in ⋯. */
export type ReaderZoom = {
  value: number;
  options: ReactNode;
  onChange: (zoom: number) => void;
};

export const pdfZoomOptions = READER_ZOOM_LEVELS.map((level) => (
  <option key={level} value={level}>
    {level === 1 ? '最佳宽度' : `${Math.round(level * 100)}%`}
  </option>
));

/** The pen and highlighter: the same toggle in both readers. */
export function inkToggle(open: boolean, disabled: boolean, onToggle: () => void): ReaderTool {
  return {
    label: open ? '关闭画笔标注' : '画笔标注',
    title: open ? '关闭画笔标注栏' : '画笔与荧光笔标注',
    icon: (
      <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
        <path
          d="M12.6 2.8L15.2 5.4L6.3 14.3L3 15L3.7 11.7L12.6 2.8Z"
          stroke="currentColor"
          strokeWidth="1.45"
          strokeLinejoin="round"
        />
      </svg>
    ),
    pressed: open,
    disabled,
    onClick: onToggle,
  };
}

/** Previous / next and the editable page number. */
export function ReaderPageControls({
  page,
  pageCount,
  onChangePage,
}: {
  page: number;
  pageCount: number;
  onChangePage: (page: number) => void;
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
    </>
  );
}

function goBackToPlace() {
  track('reader.back');
  history.back();
}

/**
 * After a jump: back to the place it was made from. The same step as the browser's own Back.
 * Compact (narrow screens) it says only 返回; where it goes stays in the title.
 */
export function ReaderBackButton({
  to,
  compact = false,
}: {
  to: string | null;
  compact?: boolean;
}) {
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
      <ReaderIcon name="undo" />
      <span>{compact ? '返回' : `回到${to}`}</span>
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

/** The PDF reader's own ⋯ items: save, the original file, citing, text layer, draft and reload. */
export function PdfToolsMenu({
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
  close,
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
  /** Hides the ⋯ menu. */
  close: () => void;
}) {
  return (
    <>
      <button
        type="button"
        className="button small"
        disabled={!dirty || busy || conflict}
        onClick={() => {
          close();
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
          close();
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
          close();
          onReadLatest();
        }}
      >
        {dirty ? '读取最新版本并比较' : '重新载入标注'}
      </button>
    </>
  );
}

/**
 * The one toolbar of both readers. Always in the bar: where the reader is, the way back, save
 * status, the reader's own actions (sidebar, search) and ⋯. Zoom, the view switch and the toggles
 * sit in the bar on wide screens and at the top of ⋯ on narrow ones; the format badge only shows
 * where there is room. ⋯ also holds the reader's own items and the five exports.
 */
export function ReaderToolbar({
  label,
  paperId,
  position,
  backTo,
  zoom,
  view,
  badge,
  status,
  tools,
  actions,
  immersive = false,
  onToggleImmersive,
  menu,
  exportNote,
  meta,
}: {
  /** The toolbar's name for assistive technology. */
  label: string;
  paperId: string;
  /** Previous / where the reader is / next. */
  position: ReactNode;
  /** After a jump, the place it was made from. */
  backTo: string | null;
  zoom: ReaderZoom;
  /** The PDF's view switch. */
  view?: ReactNode;
  /** The document's format, such as EPUB. */
  badge?: { className: string; label: string };
  status: ReactNode;
  tools: ReaderTool[];
  /** The sidebar button and search. */
  actions: ReactNode;
  immersive?: boolean;
  onToggleImmersive?: () => void;
  /** The reader's own ⋯ items; `close` hides the menu. */
  menu: (close: () => void) => ReactNode;
  /** What an export contains. */
  exportNote: string;
  /** A line under the exports. */
  meta?: ReactNode;
}) {
  const narrow = useNarrowToolbar();
  const toolsPopoverId = useId();
  const toolsPopoverRef = useRef<HTMLDivElement>(null);
  const toolsAnchorName = `--tools-${toolsPopoverId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const close = () => toolsPopoverRef.current?.hidePopover?.();
  const fullscreen: ReaderTool | null = onToggleImmersive
    ? {
        label: immersive ? '退出全屏阅读' : '全屏阅读',
        title: immersive ? '退出全屏阅读（Esc / Shift + F）' : '全屏阅读（Shift + F）',
        icon: <ReaderIcon name={immersive ? 'collapse' : 'expand'} />,
        pressed: immersive,
        onClick: onToggleImmersive,
      }
    : null;
  const toolButton = (tool: ReaderTool, key: number | string) => (
    <button
      key={key}
      type="button"
      className="reader-icon-button"
      aria-label={tool.label}
      aria-pressed={tool.pressed}
      title={tool.title}
      disabled={tool.disabled}
      onClick={tool.onClick}
    >
      {tool.icon}
    </button>
  );
  const zoomSelect = (
    <select
      aria-label="缩放比例"
      value={zoom.value}
      onChange={(event) => zoom.onChange(Number(event.target.value))}
    >
      {zoom.options}
    </select>
  );
  const exportLinks = [
    ['reading-export?format=markdown', 'export.reading.markdown', '阅读记录 Markdown'],
    ['canvas-export?format=obsidian_zip', 'export.canvas.obsidian_zip', 'Obsidian 资源包 (.zip)'],
    ['canvas-export?format=docx', 'export.canvas.docx', 'Word 图文报告 (.docx)'],
    ['canvas-export?format=html', 'export.canvas.html', '离线 HTML 画布'],
    ['reading-export?format=json', 'export.reading.json', '阅读记录 JSON'],
  ];

  return (
    <div className="paper-reader-toolbar" role="toolbar" aria-label={label}>
      <div className="paper-reader-pages">
        {position}
        {!narrow && (
          <>
            <span className="reader-toolbar-divider" aria-hidden="true" />
            <label className="reader-zoom" title="缩放比例">
              <span className="reader-sr-only">缩放比例</span>
              {zoomSelect}
            </label>
          </>
        )}
        <ReaderBackButton to={backTo} compact={narrow} />
        {!narrow && view && (
          <>
            <span className="reader-toolbar-divider" aria-hidden="true" />
            {view}
          </>
        )}
        {!narrow && badge && (
          <>
            <span className="reader-toolbar-divider" aria-hidden="true" />
            <span className={`paper-icon reader-format-badge ${badge.className}`}>
              {badge.label}
            </span>
          </>
        )}
      </div>
      <div className="paper-reader-actions">
        {status}
        {!narrow && tools.map(toolButton)}
        {actions}
        {!narrow && fullscreen && toolButton(fullscreen, 'fullscreen')}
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
            {narrow && (
              <div className="reader-tools-compact">
                <label>
                  缩放比例
                  {zoomSelect}
                </label>
                {view}
                {[...tools, ...(fullscreen ? [fullscreen] : [])].map((tool, index) => (
                  <button
                    key={index}
                    type="button"
                    className="button small reader-tools-item"
                    aria-pressed={tool.pressed}
                    title={tool.title}
                    disabled={tool.disabled}
                    onClick={() => {
                      close();
                      tool.onClick();
                    }}
                  >
                    {tool.icon}
                    <span>{tool.label}</span>
                  </button>
                ))}
              </div>
            )}
            {menu(close)}
            <section aria-label="一键带溯源导出">
              <p>一键带溯源导出</p>
              <div className="reader-tools-export-links">
                {exportLinks.map(([path, event, text]) => (
                  <a
                    key={path}
                    href={`/api/papers/${encodeURIComponent(paperId)}/${path}`}
                    onClick={() => {
                      track(event);
                      close();
                    }}
                  >
                    {text}
                  </a>
                ))}
              </div>
              <p className="muted">{exportNote}</p>
            </section>
            {meta}
          </div>
        </div>
      </div>
    </div>
  );
}
