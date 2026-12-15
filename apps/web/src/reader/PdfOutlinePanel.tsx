import { useEffect, useMemo, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { hasInlineMath, InlineMathText } from '../ui/MathView';
import {
  activeOutlineId,
  readPdfOutline,
  sectionAnnotationCounts,
  sectionMarks,
  type PdfOutlineNode,
  type PdfOutlineResult,
} from './pdf-outline';
import type { NativeAnnotation } from './paper-reader-state';

type Props = {
  pdf: PDFDocumentProxy | null;
  currentPage: number;
  pageCount: number;
  annotations: NativeAnnotation[];
  onNavigate: (page: number, fraction?: number) => void;
};

export type OutlineMark = { id: string; color: string; quote: string; comment: string };

/** A section's marks: the reader's own note first, then the quoted original. */
export function OutlineMarks({
  marks,
  indent,
  onJump,
}: {
  marks: OutlineMark[];
  indent: number;
  onJump: (id: string) => void;
}) {
  if (!marks.length) return null;
  return (
    <ul className="pdf-outline-list outline-marks" style={{ paddingLeft: `${indent}px` }}>
      {marks.map((mark) => (
        <li key={mark.id}>
          <button
            type="button"
            className="outline-mark"
            style={{ borderLeftColor: mark.color }}
            title="定位到原文"
            onClick={() => onJump(mark.id)}
          >
            {mark.comment && <span className="outline-mark-note">{mark.comment}</span>}
            {mark.quote && (
              <span className="outline-mark-quote">
                {hasInlineMath(mark.quote) ? <InlineMathText text={mark.quote} /> : mark.quote}
              </span>
            )}
          </button>
        </li>
      ))}
    </ul>
  );
}

export function PdfOutlinePanel({ pdf, currentPage, pageCount, annotations, onNavigate }: Props) {
  const [outline, setOutline] = useState<PdfOutlineResult | null>(null);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!pdf) {
      setOutline(null);
      return;
    }
    let active = true;
    void readPdfOutline(pdf).then((result) => {
      if (active) setOutline(result);
    });
    return () => {
      active = false;
    };
  }, [pdf]);

  const activeId = useMemo(
    () => (outline ? activeOutlineId(outline.nodes, currentPage) : null),
    [outline, currentPage],
  );
  const counts = useMemo(
    () => (outline ? sectionAnnotationCounts(outline.nodes, annotations, pageCount) : new Map()),
    [outline, annotations, pageCount],
  );
  const marks = useMemo(
    () => (outline ? sectionMarks(outline.nodes, annotations) : new Map()),
    [outline, annotations],
  );

  function renderNodes(nodes: PdfOutlineNode[]) {
    return (
      <ul className="pdf-outline-list">
        {nodes.map((node) => {
          const hasChildren = node.children.length > 0;
          const isCollapsed = Boolean(collapsed[node.id]);
          const isCurrent = node.id === activeId;
          const markCount = counts.get(node.id) || 0;
          const indent = 8 + Math.min(node.level, 3) * 14;
          const own: NativeAnnotation[] = marks.get(node.id) ?? [];
          return (
            <li key={node.id} className="pdf-outline-item">
              <div
                className={`pdf-outline-row ${isCurrent ? 'is-current' : ''}`}
                style={{ paddingLeft: `${indent}px` }}
              >
                {hasChildren ? (
                  <button
                    type="button"
                    className="pdf-outline-toggle"
                    aria-label={isCollapsed ? `展开 ${node.title}` : `收起 ${node.title}`}
                    aria-expanded={!isCollapsed}
                    onClick={() => setCollapsed((prev) => ({ ...prev, [node.id]: !prev[node.id] }))}
                  >
                    {isCollapsed ? '▸' : '▾'}
                  </button>
                ) : (
                  <span className="pdf-outline-bullet" aria-hidden="true">
                    ·
                  </span>
                )}
                <button
                  type="button"
                  className="pdf-outline-jump"
                  aria-current={isCurrent ? 'location' : undefined}
                  onClick={() => onNavigate(node.page, node.fraction)}
                  title={`${node.title} · 第 ${node.page} 页`}
                >
                  <span className="pdf-outline-title">{node.title}</span>
                  <span className="pdf-outline-badges">
                    {markCount > 0 && (
                      <span
                        className="pdf-outline-mark-pill"
                        title={`本节附近有 ${markCount} 条标注`}
                      >
                        {markCount}
                      </span>
                    )}
                    <span className="pdf-outline-page">p.{node.page}</span>
                  </span>
                </button>
              </div>
              {!isCollapsed && (
                <OutlineMarks
                  indent={indent + 20}
                  marks={own.map((ann) => ({
                    id: ann.id,
                    color: ann.color,
                    comment: (ann.comment || '').trim(),
                    quote: ann.text || (ann.comment ? '' : '区域标注'),
                  }))}
                  onJump={(id) => {
                    const target = own.find((ann) => ann.id === id);
                    if (target) onNavigate(target.position.pageIndex + 1);
                  }}
                />
              )}
              {hasChildren && !isCollapsed && renderNodes(node.children)}
            </li>
          );
        })}
      </ul>
    );
  }

  if (!pdf || !outline) {
    return <p className="muted pdf-outline-empty">正在读取文档章节结构…</p>;
  }

  if (!outline.nodes.length) {
    return (
      <div className="pdf-outline-fallback">
        <p className="muted">此 PDF 未内嵌书签目录，可按页快速跳转：</p>
        <div className="pdf-outline-page-grid">
          {Array.from({ length: pageCount }, (_, idx) => idx + 1).map((num) => (
            <button
              key={num}
              type="button"
              className={`pdf-outline-page-chip ${num === currentPage ? 'is-current' : ''}`}
              onClick={() => onNavigate(num, 0)}
            >
              p.{num}
            </button>
          ))}
        </div>
      </div>
    );
  }

  return (
    <nav className="pdf-outline-panel" aria-label="文档章节目录">
      <div className="pdf-outline-header">
        <span className="muted">
          {outline.source === 'embedded' ? 'PDF 章节目录' : '自动识别章节'}
          {annotations.length > 0 && ' · 你的标注挂在所在章节下'}
        </span>
        {outline.nodes.some((n) => n.children.length > 0) && (
          <button
            type="button"
            className="text-button"
            onClick={() => {
              const anyOpen = outline.nodes.some((n) => n.children.length > 0 && !collapsed[n.id]);
              if (anyOpen) {
                const next: Record<string, boolean> = {};
                for (const n of outline.nodes) {
                  if (n.children.length > 0) next[n.id] = true;
                }
                setCollapsed(next);
              } else {
                setCollapsed({});
              }
            }}
          >
            {outline.nodes.some((n) => n.children.length > 0 && !collapsed[n.id])
              ? '仅看一级'
              : '展开全部'}
          </button>
        )}
      </div>
      {renderNodes(outline.nodes)}
    </nav>
  );
}
