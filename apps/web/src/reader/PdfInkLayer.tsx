import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../app/api';
import './pdf-ink.css';

export type InkTool = 'select' | 'pen' | 'highlighter' | 'eraser';

/**
 * Explicit drawing surface identity (#73 Phase 2): isolates a PDF's pages (1..N), its companion
 * web article (0), and standalone flowing documents (1) without magic numbers in the readers,
 * while staying 100% compatible with stored `pdf_ink_strokes` rows.
 */
export type InkSurface =
  { kind: 'pdf_page'; page: number } | { kind: 'companion_web' } | { kind: 'web_document' };

export function inkSurfacePage(surface: InkSurface): number {
  if (surface.kind === 'pdf_page') return surface.page;
  return surface.kind === 'companion_web' ? 0 : 1;
}

export function inkSurfaceClearTitle(surface: InkSurface): string {
  if (surface.kind === 'companion_web') return '清空当前伴随网页的所有手绘笔迹';
  if (surface.kind === 'web_document') return '清空当前文档的所有手绘笔迹';
  return `清空第 ${surface.page} 页的所有手绘笔迹`;
}

export type PdfInkStroke = {
  id: string;
  page: number;
  tool: 'pen' | 'highlighter';
  color: string;
  width: number;
  opacity: number;
  points: [number, number][];
};

export const INK_COLORS = [
  { color: '#1f2937', label: '墨黑' },
  { color: '#dc2626', label: '朱红' },
  { color: '#2563eb', label: '钴蓝' },
  { color: '#16a34a', label: '翠绿' },
  { color: '#facc15', label: '亮黄' },
  { color: '#9333ea', label: '绛紫' },
] as const;

export const PEN_WIDTHS = [1.5, 2.8, 4.8, 7.5] as const;
export const HIGHLIGHTER_WIDTHS = [10, 16, 22, 30] as const;

export function pointsToSmoothSvgPath(
  points: [number, number][],
  viewWidth: number,
  viewHeight: number,
): string {
  if (!points.length) return '';
  const px = (pt: [number, number]) => Math.round(pt[0] * viewWidth * 100) / 100;
  const py = (pt: [number, number]) => Math.round(pt[1] * viewHeight * 100) / 100;
  if (points.length === 1) {
    const x = px(points[0]);
    const y = py(points[0]);
    return `M ${x} ${y} L ${x + 0.01} ${y}`;
  }
  if (points.length === 2) {
    return `M ${px(points[0])} ${py(points[0])} L ${px(points[1])} ${py(points[1])}`;
  }
  let d = `M ${px(points[0])} ${py(points[0])}`;
  for (let i = 1; i < points.length - 1; i += 1) {
    const x1 = px(points[i]);
    const y1 = py(points[i]);
    const x2 = px(points[i + 1]);
    const y2 = py(points[i + 1]);
    const mx = Math.round(((x1 + x2) / 2) * 100) / 100;
    const my = Math.round(((y1 + y2) / 2) * 100) / 100;
    d += ` Q ${x1} ${y1} ${mx} ${my}`;
  }
  const last = points[points.length - 1];
  d += ` L ${px(last)} ${py(last)}`;
  return d;
}

function pointToSegmentDistSq(
  px: number,
  py: number,
  ax: number,
  ay: number,
  bx: number,
  by: number,
): number {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq < 1e-9) {
    const ex = px - ax;
    const ey = py - ay;
    return ex * ex + ey * ey;
  }
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq));
  const cx = ax + t * dx;
  const cy = ay + t * dy;
  const ex = px - cx;
  const ey = py - cy;
  return ex * ex + ey * ey;
}

function strokeHitAt(
  stroke: PdfInkStroke,
  nx: number,
  ny: number,
  viewWidth: number,
  viewHeight: number,
): boolean {
  const px = nx * viewWidth;
  const py = ny * viewHeight;
  const hitRadius = Math.max(8, stroke.width * 0.7 + 4);
  const hitSq = hitRadius * hitRadius;
  const pts = stroke.points;
  if (pts.length === 1) {
    const dx = pts[0][0] * viewWidth - px;
    const dy = pts[0][1] * viewHeight - py;
    return dx * dx + dy * dy <= hitSq;
  }
  for (let i = 0; i < pts.length - 1; i += 1) {
    const dSq = pointToSegmentDistSq(
      px,
      py,
      pts[i][0] * viewWidth,
      pts[i][1] * viewHeight,
      pts[i + 1][0] * viewWidth,
      pts[i + 1][1] * viewHeight,
    );
    if (dSq <= hitSq) return true;
  }
  return false;
}

export function usePdfInkStrokes(paperId: string) {
  const [strokes, setStrokes] = useState<PdfInkStroke[]>([]);
  const [undoStack, setUndoStack] = useState<PdfInkStroke[][]>([]);
  const [redoStack, setRedoStack] = useState<PdfInkStroke[][]>([]);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  // A save replaces every stroke of the document, so nothing is drawn or saved until the saved
  // ones have been read (#85): a read that failed or is on its way is not "no strokes".
  const [read, setRead] = useState(false);
  const readRef = useRef(false);
  const [readError, setReadError] = useState('');
  const [readAttempt, setReadAttempt] = useState(0);
  const saveTimerRef = useRef<number | null>(null);
  const pendingSaveRef = useRef<{ paperId: string; strokes: PdfInkStroke[] } | null>(null);
  const activePaperIdRef = useRef(paperId);
  const saveGenRef = useRef(0);
  /** A save is on its way, or did not get through. */
  const unsavedRef = useRef(false);
  const latestStrokesRef = useRef<PdfInkStroke[]>([]);
  const undoStackRef = useRef<PdfInkStroke[][]>([]);
  const redoStackRef = useRef<PdfInkStroke[][]>([]);
  activePaperIdRef.current = paperId;
  latestStrokesRef.current = strokes;
  undoStackRef.current = undoStack;
  redoStackRef.current = redoStack;

  const dispatchSave = useCallback((targetPaperId: string, next: PdfInkStroke[]) => {
    const gen = ++saveGenRef.current;
    if (activePaperIdRef.current === targetPaperId) {
      setSaving(true);
      setSaveError('');
      unsavedRef.current = true;
    }
    api<{ strokes: PdfInkStroke[] }>(`/papers/${encodeURIComponent(targetPaperId)}/ink-strokes`, {
      method: 'PUT',
      body: JSON.stringify({ strokes: next }),
    })
      .then(() => {
        if (activePaperIdRef.current === targetPaperId && saveGenRef.current === gen) {
          unsavedRef.current = false;
        }
      })
      .catch((err: Error) => {
        if (activePaperIdRef.current === targetPaperId && saveGenRef.current === gen) {
          setSaveError(err.message || '画笔标注保存失败');
        }
      })
      .finally(() => {
        if (activePaperIdRef.current === targetPaperId && saveGenRef.current === gen) {
          setSaving(false);
        }
      });
  }, []);

  useEffect(() => {
    let alive = true;
    saveGenRef.current += 1;
    setStrokes([]);
    setUndoStack([]);
    setRedoStack([]);
    setSaving(false);
    setSaveError('');
    readRef.current = false;
    unsavedRef.current = false;
    latestStrokesRef.current = [];
    undoStackRef.current = [];
    redoStackRef.current = [];
    setRead(false);
    setReadError('');
    api<{ strokes: PdfInkStroke[] }>(`/papers/${encodeURIComponent(paperId)}/ink-strokes`)
      .then((res) => {
        if (!alive) return;
        if (!Array.isArray(res.strokes)) throw new Error('无法读取手写笔迹');
        setStrokes(res.strokes);
        latestStrokesRef.current = res.strokes;
        readRef.current = true;
        setRead(true);
      })
      .catch((err: Error) => {
        if (alive) setReadError(err.message || '无法读取手写笔迹');
      });
    return () => {
      alive = false;
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      const pending = pendingSaveRef.current;
      if (pending && pending.paperId === paperId) {
        pendingSaveRef.current = null;
        dispatchSave(pending.paperId, pending.strokes);
      }
    };
  }, [paperId, readAttempt, dispatchSave]);

  const reload = useCallback(() => {
    // Strokes still being saved, or that could not be, are newer than what a read would bring.
    if (readRef.current && (pendingSaveRef.current || unsavedRef.current)) return;
    setReadAttempt((attempt) => attempt + 1);
  }, []);

  // Back in the window, a read that failed is tried once more.
  useEffect(() => {
    if (!readError) return;
    const onReturn = () => {
      if (document.visibilityState !== 'hidden') reload();
    };
    window.addEventListener('focus', onReturn);
    document.addEventListener('visibilitychange', onReturn);
    return () => {
      window.removeEventListener('focus', onReturn);
      document.removeEventListener('visibilitychange', onReturn);
    };
  }, [readError, reload]);

  const persistStrokes = useCallback(
    (next: PdfInkStroke[], immediate = false) => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      if (immediate) {
        pendingSaveRef.current = null;
        dispatchSave(paperId, next);
      } else {
        pendingSaveRef.current = { paperId, strokes: next };
        saveTimerRef.current = window.setTimeout(() => {
          saveTimerRef.current = null;
          pendingSaveRef.current = null;
          dispatchSave(paperId, next);
        }, 350);
      }
    },
    [paperId, dispatchSave],
  );

  const commit = useCallback(
    (next: PdfInkStroke[], immediate = false) => {
      if (!readRef.current) return;
      const prev = latestStrokesRef.current;
      const nextUndo = [...undoStackRef.current.slice(-39), prev];
      undoStackRef.current = nextUndo;
      redoStackRef.current = [];
      latestStrokesRef.current = next;
      setUndoStack(nextUndo);
      setRedoStack([]);
      setStrokes(next);
      persistStrokes(next, immediate);
    },
    [persistStrokes],
  );

  const addStroke = useCallback(
    (stroke: PdfInkStroke) => {
      commit([...latestStrokesRef.current, stroke]);
    },
    [commit],
  );

  const eraseStrokeIds = useCallback(
    (ids: Set<string>) => {
      if (!ids.size) return;
      const next = latestStrokesRef.current.filter((s) => !ids.has(s.id));
      if (next.length !== latestStrokesRef.current.length) {
        commit(next);
      }
    },
    [commit],
  );

  const clearPage = useCallback(
    (pageNumber: number) => {
      const next = latestStrokesRef.current.filter((s) => s.page !== pageNumber);
      if (next.length !== latestStrokesRef.current.length) {
        commit(next, true);
      }
    },
    [commit],
  );

  const undo = useCallback(() => {
    const stack = undoStackRef.current;
    if (!stack.length) return;
    const previous = stack[stack.length - 1];
    const nextUndo = stack.slice(0, -1);
    const nextRedo = [...redoStackRef.current, latestStrokesRef.current];
    undoStackRef.current = nextUndo;
    redoStackRef.current = nextRedo;
    latestStrokesRef.current = previous;
    setUndoStack(nextUndo);
    setRedoStack(nextRedo);
    setStrokes(previous);
    persistStrokes(previous, true);
  }, [persistStrokes]);

  const redo = useCallback(() => {
    const stack = redoStackRef.current;
    if (!stack.length) return;
    const next = stack[stack.length - 1];
    const nextRedo = stack.slice(0, -1);
    const nextUndo = [...undoStackRef.current, latestStrokesRef.current];
    redoStackRef.current = nextRedo;
    undoStackRef.current = nextUndo;
    latestStrokesRef.current = next;
    setRedoStack(nextRedo);
    setUndoStack(nextUndo);
    setStrokes(next);
    persistStrokes(next, true);
  }, [persistStrokes]);

  return {
    strokes,
    saving,
    saveError,
    read,
    readError,
    reload,
    canUndo: undoStack.length > 0,
    canRedo: redoStack.length > 0,
    addStroke,
    eraseStrokeIds,
    clearPage,
    undo,
    redo,
  };
}

/** Shared ink UI + stroke persistence state for both PDF and flowing readers (#73 Phase 2). */
export function useReaderInk({ paperId, onOpen }: { paperId: string; onOpen?: () => void }) {
  const [open, setOpen] = useState(false);
  const [tool, setTool] = useState<InkTool>('pen');
  const [penColor, setPenColor] = useState<string>(INK_COLORS[1].color);
  const [penWidth, setPenWidth] = useState<number>(PEN_WIDTHS[1]);
  const [hlColor, setHlColor] = useState<string>(INK_COLORS[4].color);
  const [hlWidth, setHlWidth] = useState<number>(HIGHLIGHTER_WIDTHS[1]);
  const ink = usePdfInkStrokes(paperId);
  const openRef = useRef(open);
  openRef.current = open;
  const onOpenRef = useRef(onOpen);
  onOpenRef.current = onOpen;

  const activeColor = tool === 'highlighter' ? hlColor : penColor;
  const activeWidth = tool === 'highlighter' ? hlWidth : penWidth;

  const close = useCallback(() => {
    openRef.current = false;
    setOpen(false);
  }, []);

  const toggle = useCallback(() => {
    const next = !openRef.current;
    openRef.current = next;
    setOpen(next);
    if (next) {
      setTool((cur) => (cur === 'select' ? 'pen' : cur));
      onOpenRef.current?.();
    }
  }, []);

  const setActiveColor = useCallback(
    (nextColor: string) => {
      if (tool === 'highlighter') setHlColor(nextColor);
      else setPenColor(nextColor);
    },
    [tool],
  );

  const setActiveWidth = useCallback(
    (nextWidth: number) => {
      if (tool === 'highlighter') setHlWidth(nextWidth);
      else setPenWidth(nextWidth);
    },
    [tool],
  );

  const hasStrokesOn = useCallback(
    (surface: InkSurface) => {
      const targetPage = inkSurfacePage(surface);
      return ink.strokes.some((s) => s.page === targetPage);
    },
    [ink.strokes],
  );

  const toolbarProps = useCallback(
    (surface: InkSurface) => {
      const currentPage = inkSurfacePage(surface);
      return {
        tool,
        onToolChange: setTool,
        color: activeColor,
        onColorChange: setActiveColor,
        width: activeWidth,
        onWidthChange: setActiveWidth,
        currentPage,
        clearTitle: inkSurfaceClearTitle(surface),
        pageStrokeCount: ink.strokes.filter((s) => s.page === currentPage).length,
        canUndo: ink.canUndo,
        canRedo: ink.canRedo,
        saving: ink.saving,
        saveError: ink.saveError,
        read: ink.read,
        readError: ink.readError,
        onReload: ink.reload,
        onUndo: ink.undo,
        onRedo: ink.redo,
        onClearPage: () => ink.clearPage(currentPage),
        onClose: close,
      };
    },
    [tool, activeColor, setActiveColor, activeWidth, setActiveWidth, ink, close],
  );

  const overlayProps = useCallback(
    (surface: InkSurface, width: number, height: number) => ({
      pageNumber: inkSurfacePage(surface),
      width,
      height,
      strokes: ink.strokes,
      activeTool: open ? tool : null,
      color: activeColor,
      strokeWidth: activeWidth,
      locked: !ink.read,
      onAddStroke: ink.addStroke,
      onEraseStrokeIds: ink.eraseStrokeIds,
    }),
    [
      ink.strokes,
      ink.read,
      ink.addStroke,
      ink.eraseStrokeIds,
      open,
      tool,
      activeColor,
      activeWidth,
    ],
  );

  return {
    ...ink,
    open,
    setOpen,
    close,
    toggle,
    tool,
    setTool,
    activeColor,
    activeWidth,
    hasStrokesOn,
    toolbarProps,
    overlayProps,
  };
}

export function PdfInkToolbar({
  className,
  tool,
  onToolChange,
  color,
  onColorChange,
  width,
  onWidthChange,
  currentPage,
  clearTitle,
  pageStrokeCount,
  canUndo,
  canRedo,
  saving,
  saveError,
  read,
  readError,
  onReload,
  onUndo,
  onRedo,
  onClearPage,
  onClose,
}: {
  className?: string;
  tool: InkTool;
  onToolChange: (tool: InkTool) => void;
  color: string;
  onColorChange: (color: string) => void;
  width: number;
  onWidthChange: (width: number) => void;
  currentPage: number;
  clearTitle?: string;
  pageStrokeCount: number;
  canUndo: boolean;
  canRedo: boolean;
  saving: boolean;
  saveError: string;
  read: boolean;
  readError: string;
  onReload: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onClearPage: () => void;
  onClose: () => void;
}) {
  const widthChoices = tool === 'highlighter' ? HIGHLIGHTER_WIDTHS : PEN_WIDTHS;
  const wrapClass = className ? `pdf-ink-bar-wrap ${className}` : 'pdf-ink-bar-wrap';

  // Nothing to draw with yet: only why, and what to do about it.
  if (!read)
    return (
      <div
        className={wrapClass}
        role="toolbar"
        aria-label="Google 风格画笔标注栏"
        onPointerDown={(e) => e.stopPropagation()}
      >
        <div className="pdf-ink-bar">
          <span className={`pdf-ink-status ${readError ? 'is-error' : ''}`} role="status">
            {readError
              ? `没读到已有的笔迹，暂时不能画：${readError}`
              : '正在读取已有的笔迹，读到之前不能画…'}
          </span>
          {readError && (
            <button type="button" className="button small" onClick={onReload}>
              重新读取
            </button>
          )}
          <button type="button" className="pdf-ink-done-btn" onClick={onClose}>
            完成
          </button>
        </div>
      </div>
    );

  return (
    <div
      className={wrapClass}
      role="toolbar"
      aria-label="Google 风格画笔标注栏"
      onPointerDown={(e) => e.stopPropagation()}
    >
      <div className="pdf-ink-bar">
        <div className="pdf-ink-group" role="group" aria-label="画笔工具">
          <button
            type="button"
            className="pdf-ink-tool-btn"
            aria-pressed={tool === 'select'}
            title="选择文字"
            onClick={() => onToolChange('select')}
          >
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M4 2.5L13.5 9.2L9.3 10.1L11.4 14.5L9.5 15.4L7.4 11L4.5 13.5V2.5Z"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinejoin="round"
              />
            </svg>
            <span>选择</span>
          </button>
          <button
            type="button"
            className="pdf-ink-tool-btn"
            aria-pressed={tool === 'pen'}
            title="钢笔标注"
            onClick={() => onToolChange('pen')}
          >
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M12.6 2.8L15.2 5.4L6.3 14.3L3 15L3.7 11.7L12.6 2.8Z"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinejoin="round"
              />
            </svg>
            <span>画笔</span>
          </button>
          <button
            type="button"
            className="pdf-ink-tool-btn"
            aria-pressed={tool === 'highlighter'}
            title="荧光笔涂抹"
            onClick={() => onToolChange('highlighter')}
          >
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M11 3L15 7L8.2 13.8H4.2L3.5 10.5L11 3Z"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinejoin="round"
              />
              <path d="M3 15.5H15" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
            <span>荧光笔</span>
          </button>
          <button
            type="button"
            className="pdf-ink-tool-btn"
            aria-pressed={tool === 'eraser'}
            title="橡皮擦：点击或涂抹擦除笔迹"
            onClick={() => onToolChange('eraser')}
          >
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M10.5 3.5L15 8L9.2 13.8H5.5L3.2 11.5L10.5 3.5Z"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinejoin="round"
              />
              <path d="M7 14.5H15" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
            </svg>
            <span>橡皮擦</span>
          </button>
        </div>

        {(tool === 'pen' || tool === 'highlighter') && (
          <>
            <span className="pdf-ink-sep" aria-hidden="true" />
            <div className="pdf-ink-colors" role="group" aria-label="画笔颜色">
              {INK_COLORS.map((swatch) => (
                <button
                  key={swatch.color}
                  type="button"
                  className="pdf-ink-swatch"
                  aria-label={swatch.label}
                  aria-pressed={color === swatch.color}
                  title={swatch.label}
                  style={{ '--swatch': swatch.color } as React.CSSProperties}
                  onClick={() => onColorChange(swatch.color)}
                />
              ))}
            </div>

            <span className="pdf-ink-sep" aria-hidden="true" />
            <div className="pdf-ink-widths" role="group" aria-label="画笔粗细">
              {widthChoices.map((size, idx) => (
                <button
                  key={size}
                  type="button"
                  className="pdf-ink-size-btn"
                  aria-label={`粗细 ${idx + 1}`}
                  aria-pressed={width === size}
                  title={`粗细 ${idx + 1}`}
                  onClick={() => onWidthChange(size)}
                >
                  <span
                    className="pdf-ink-size-dot"
                    style={{
                      width: `${4 + idx * 3}px`,
                      height: `${4 + idx * 3}px`,
                      background: color,
                    }}
                  />
                </button>
              ))}
            </div>
          </>
        )}

        <span className="pdf-ink-sep" aria-hidden="true" />
        <div className="pdf-ink-group">
          <button
            type="button"
            className="pdf-ink-action-btn"
            disabled={!canUndo}
            title="撤销"
            onClick={onUndo}
          >
            撤销
          </button>
          <button
            type="button"
            className="pdf-ink-action-btn"
            disabled={!canRedo}
            title="重做"
            onClick={onRedo}
          >
            重做
          </button>
          <button
            type="button"
            className="pdf-ink-action-btn"
            disabled={pageStrokeCount === 0}
            title={
              clearTitle ??
              (currentPage === 0
                ? '清空当前伴随网页的所有手绘笔迹'
                : `清空第 ${currentPage} 页的所有手绘笔迹`)
            }
            onClick={onClearPage}
          >
            清本页
          </button>
        </div>

        <span className="pdf-ink-sep" aria-hidden="true" />
        <span className={`pdf-ink-status ${saveError ? 'is-error' : ''}`} role="status">
          {saveError ? saveError : saving ? '保存中…' : '自动保存'}
        </span>
        <button type="button" className="pdf-ink-done-btn" onClick={onClose}>
          完成
        </button>
      </div>
    </div>
  );
}

/** With the toolbar closed: the page looks as if nothing had ever been drawn on it. */
export function InkUnreadNotice({ error, onReload }: { error: string; onReload: () => void }) {
  return (
    <div className="pdf-ink-unread" role="alert">
      <span>{`没读到已有的手写笔迹：${error}`}</span>
      <button type="button" className="button small" onClick={onReload}>
        重新读取
      </button>
    </div>
  );
}

export function PdfInkPageOverlay({
  pageNumber,
  width,
  height,
  strokes,
  activeTool,
  color,
  strokeWidth,
  locked,
  onAddStroke,
  onEraseStrokeIds,
}: {
  pageNumber: number;
  width: number;
  height: number;
  strokes: PdfInkStroke[];
  activeTool: InkTool | null;
  color: string;
  strokeWidth: number;
  /** The saved strokes have not been read: the pen is out, but the page does not take it. */
  locked: boolean;
  onAddStroke: (stroke: PdfInkStroke) => void;
  onEraseStrokeIds: (ids: Set<string>) => void;
}) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [draftPoints, setDraftPoints] = useState<[number, number][] | null>(null);
  const draftRef = useRef<[number, number][]>([]);
  const drawingRef = useRef(false);
  const erasingRef = useRef(false);
  const erasedBatchRef = useRef<Set<string>>(new Set());

  const interactive =
    activeTool === 'pen' || activeTool === 'highlighter' || activeTool === 'eraser';
  const pageStrokes = strokes.filter((s) => s.page === pageNumber);

  function toNormalizedPoint(event: React.PointerEvent<SVGSVGElement>): [number, number] | null {
    const el = svgRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const nx = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    const ny = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
    return [Math.round(nx * 10000) / 10000, Math.round(ny * 10000) / 10000];
  }

  function eraseAt(nx: number, ny: number) {
    const hit = new Set<string>();
    for (const s of pageStrokes) {
      if (erasedBatchRef.current.has(s.id)) continue;
      if (strokeHitAt(s, nx, ny, width, height)) {
        erasedBatchRef.current.add(s.id);
        hit.add(s.id);
      }
    }
    if (hit.size) {
      onEraseStrokeIds(hit);
    }
  }

  function handlePointerDown(event: React.PointerEvent<SVGSVGElement>) {
    if (!interactive || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    if (locked) return;
    const pt = toNormalizedPoint(event);
    if (!pt) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    if (activeTool === 'eraser') {
      erasingRef.current = true;
      erasedBatchRef.current = new Set();
      eraseAt(pt[0], pt[1]);
      return;
    }
    drawingRef.current = true;
    draftRef.current = [pt];
    setDraftPoints([pt]);
  }

  function handlePointerMove(event: React.PointerEvent<SVGSVGElement>) {
    if (!interactive) return;
    const pt = toNormalizedPoint(event);
    if (!pt) return;
    if (erasingRef.current && activeTool === 'eraser') {
      event.preventDefault();
      eraseAt(pt[0], pt[1]);
      return;
    }
    if (!drawingRef.current) return;
    event.preventDefault();
    const prev = draftRef.current[draftRef.current.length - 1];
    if (prev) {
      const dx = (pt[0] - prev[0]) * width;
      const dy = (pt[1] - prev[1]) * height;
      if (dx * dx + dy * dy < 2.25) return;
    }
    if (draftRef.current.length < 3800) {
      draftRef.current = [...draftRef.current, pt];
      setDraftPoints(draftRef.current);
    }
  }

  function finishPointer(event: React.PointerEvent<SVGSVGElement>) {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    if (erasingRef.current) {
      erasingRef.current = false;
      erasedBatchRef.current = new Set();
      return;
    }
    if (!drawingRef.current) return;
    drawingRef.current = false;
    const pts = draftRef.current;
    draftRef.current = [];
    setDraftPoints(null);
    if (!pts.length || (activeTool !== 'pen' && activeTool !== 'highlighter')) return;
    onAddStroke({
      id: `ink-${crypto.randomUUID().slice(0, 12)}`,
      page: pageNumber,
      tool: activeTool,
      color,
      width: strokeWidth,
      opacity: activeTool === 'highlighter' ? 0.36 : 1.0,
      points: pts,
    });
  }

  if (!interactive && pageStrokes.length === 0) return null;

  const vw = Math.max(width, 1);
  const vh = Math.max(height, 1);

  return (
    <svg
      ref={svgRef}
      className={`pdf-ink-overlay${interactive ? ` is-active is-${activeTool}` : ''}${interactive && locked ? ' is-locked' : ''}`}
      viewBox={`0 0 ${vw} ${vh}`}
      preserveAspectRatio="none"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={finishPointer}
      onPointerCancel={finishPointer}
    >
      {pageStrokes.map((stroke) => (
        <path
          key={stroke.id}
          d={pointsToSmoothSvgPath(stroke.points, vw, vh)}
          fill="none"
          stroke={stroke.color}
          strokeWidth={stroke.width}
          strokeOpacity={stroke.opacity}
          strokeLinecap="round"
          strokeLinejoin="round"
          style={stroke.tool === 'highlighter' ? { mixBlendMode: 'multiply' } : undefined}
        />
      ))}
      {draftPoints && (activeTool === 'pen' || activeTool === 'highlighter') && (
        <path
          d={pointsToSmoothSvgPath(draftPoints, vw, vh)}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          strokeOpacity={activeTool === 'highlighter' ? 0.36 : 1.0}
          strokeLinecap="round"
          strokeLinejoin="round"
          style={activeTool === 'highlighter' ? { mixBlendMode: 'multiply' } : undefined}
        />
      )}
    </svg>
  );
}
