import { useEffect, useMemo, useRef, useState } from 'react';
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist';
import { positionPages } from '../reader/pdf-positions.mjs';
import type { ReadingSource } from './reading-guide';

function SourceCrop({
  pdf,
  source,
  pageIndex,
  rects,
  compact,
}: {
  pdf: PDFDocumentProxy | null;
  source: ReadingSource;
  pageIndex: number;
  rects: number[][];
  compact: boolean;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [error, setError] = useState('');
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!pdf || !canvas) return;
    let cancelled = false;
    let render: RenderTask | undefined;
    setReady(false);
    setError('');
    void (async () => {
      try {
        const page = await pdf.getPage(pageIndex + 1);
        if (cancelled) return;
        const viewport = page.getViewport({ scale: 1 });
        const areas = rects.map((rect) => viewport.convertToViewportRectangle(rect));
        const left = Math.max(0, Math.min(...areas.map((rect) => Math.min(rect[0], rect[2]))) - 2);
        const top = Math.max(0, Math.min(...areas.map((rect) => Math.min(rect[1], rect[3]))) - 2);
        const right = Math.min(
          viewport.width,
          Math.max(...areas.map((rect) => Math.max(rect[0], rect[2]))) + 2,
        );
        const bottom = Math.min(
          viewport.height,
          Math.max(...areas.map((rect) => Math.max(rect[1], rect[3]))) + 2,
        );
        const width = right - left,
          height = bottom - top;
        if (!Number.isFinite(width + height) || width <= 0 || height <= 0)
          throw new Error('原文区域不可显示');
        // Render only the crop, with a bounded backing canvas even for huge PDF pages.
        const scale = Math.min(3, (compact ? 420 : 1100) / width, 1600 / height);
        canvas.width = Math.ceil(width * scale);
        canvas.height = Math.ceil(height * scale);
        canvas.style.aspectRatio = `${width} / ${height}`;
        const context = canvas.getContext('2d');
        if (!context) throw new Error('无法显示原文');
        render = page.render({
          canvas,
          canvasContext: context,
          viewport: page.getViewport({ scale }),
          transform: [1, 0, 0, 1, -left * scale, -top * scale],
          background: '#ffffff',
        });
        await render.promise;
        if (!cancelled) setReady(true);
      } catch (failure) {
        if (!cancelled) setError(failure instanceof Error ? failure.message : '原文预览失败');
      }
    })();
    return () => {
      cancelled = true;
      render?.cancel();
    };
  }, [pdf, pageIndex, rects, compact]);
  return (
    <div className={`reading-source-crop ${compact ? 'compact' : ''}`}>
      {!ready && !error && <small>正在载入原文…</small>}
      {error && <small role="status">原文预览不可用，请跳转核对。</small>}
      <canvas
        ref={canvasRef}
        role="img"
        aria-label={`PDF 第 ${pageIndex + 1} 页${source.kind === 'equation' ? '公式' : '原文'}区域`}
        hidden={!ready}
      />
    </div>
  );
}

export function ReadingSourcePreview({
  source,
  pdf,
  onOpen,
  compact = false,
  liveAnnotationExists,
  onConfirmPin,
  pinBusy = false,
  onSendToCanvas,
}: {
  source: ReadingSource;
  pdf: PDFDocumentProxy | null;
  onOpen: (source: ReadingSource) => void;
  compact?: boolean;
  liveAnnotationExists?: boolean;
  onConfirmPin?: (source: ReadingSource) => void;
  pinBusy?: boolean;
  /** 「送入专题画布…」 for a locked source (#54). */
  onSendToCanvas?: (from: Element, anchorId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  // Keep the geometry arrays stable while notes or graph positions change.
  const pages = useMemo(
    () => (source.position ? positionPages(source.position) : []),
    [source.position],
  );
  const clipped = !!source.quote && source.quote.length > (compact ? 100 : 420);
  const visual = !!pages.length && (source.kind !== 'text' || !source.quote);
  const confirmed = source.evidenceState === 'confirmed';
  const detachedHighlight = Boolean(source.annotationId && liveAnnotationExists === false);
  const stateBadge = confirmed
    ? detachedHighlight
      ? '出处已锁定 · 原高亮已清理'
      : '出处已锁定'
    : source.annotationId
      ? detachedHighlight
        ? '草稿 · 原高亮已删'
        : '草稿 · 跟随高亮'
      : source.position || source.webAnchor
        ? '草稿选区'
        : '';
  return (
    <article
      className={`reading-source-preview ${compact ? 'compact' : ''} ${confirmed ? 'is-confirmed' : ''}`}
    >
      {!compact && (stateBadge || source.machineText) && (
        <div className="reading-source-meta">
          {stateBadge && (
            <span
              className={`source-state-badge ${confirmed ? 'is-confirmed' : detachedHighlight ? 'is-detached' : 'is-draft'}`}
            >
              {stateBadge}
            </span>
          )}
          {source.machineText && <small className="source-unverified">机器识别文字 · 未核验</small>}
        </div>
      )}
      {compact && source.machineText && (
        <small className="source-unverified">机器识别文字 · 未核验</small>
      )}
      {visual ? (
        <>
          {(expanded ? pages : pages.slice(0, 1)).map((page) => (
            <SourceCrop
              key={page.pageIndex}
              pdf={pdf}
              source={source}
              pageIndex={page.pageIndex}
              rects={page.rects}
              compact={compact}
            />
          ))}
          {pages.length > 1 && !compact && (
            <button className="reading-link" onClick={() => setExpanded(!expanded)}>
              {expanded ? '收起原文' : `展开全部 ${pages.length} 页原文`}
            </button>
          )}
        </>
      ) : source.quote ? (
        <>
          <blockquote>
            {clipped && !expanded ? `${source.quote.slice(0, compact ? 100 : 420)}…` : source.quote}
          </blockquote>
          {clipped && !compact && (
            <button className="reading-link" onClick={() => setExpanded(!expanded)}>
              {expanded ? '收起摘录' : '展开完整摘录'}
            </button>
          )}
        </>
      ) : (
        <p className="reading-source-missing">仅有页码定位；可通过选文或框选补充原文片段。</p>
      )}
      {!compact && (
        <div className="reading-source-footer">
          <button
            className="reading-source"
            onClick={() => onOpen(source)}
            aria-label={
              source.webAnchor
                ? `定位原文 · 段落 ${source.webAnchor.blockId}`
                : `定位原文 · PDF 第 ${source.page} 页`
            }
          >
            定位原文{' '}
            <span>
              {source.webAnchor
                ? `${source.webAnchor.blockId}${source.webAnchor.lineRange ? ` · L${source.webAnchor.lineRange[0]}-${source.webAnchor.lineRange[1]}` : ''} ↗`
                : `p. ${source.page}${pages.length > 1 ? `–${pages.at(-1)!.pageIndex + 1}` : ''} ↗`}
            </span>
          </button>
          {onConfirmPin && (source.position || source.webAnchor) && !confirmed && (
            <button
              className="reading-pin-source"
              disabled={pinBusy}
              title="把这段引文和它在原文里的位置固定下来；之后删改页面高亮，也能回到这里"
              onClick={() => onConfirmPin(source)}
            >
              {pinBusy ? '锁定中…' : '锁定出处'}
            </button>
          )}
          {onSendToCanvas && confirmed && source.anchorId && (
            <button
              className="reading-pin-source"
              title="把这条锁定的出处送入专题画布；它的原话不会再变"
              onClick={(event) => onSendToCanvas(event.currentTarget, source.anchorId!)}
            >
              送入专题画布…
            </button>
          )}
        </div>
      )}
    </article>
  );
}
