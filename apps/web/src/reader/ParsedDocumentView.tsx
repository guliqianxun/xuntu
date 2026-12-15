import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../app/api';
import { buildPdfCropUrl, sanitizeTargetKey } from './figure-editor-state';
import { validateAndCleanLatex } from '../ui/latex-validate';
import { useLatexMacros } from '../ui/latex-macros';
import { InlineMathText, MathView } from '../ui/MathView';
import type { PdfRect } from './paper-reader-state';
import './parsed-document-view.css';

export const FORMULA_OVERRIDES_EVENT = 'xuntu:formula-overrides-changed';

type FormulaOverrideEntry = {
  tex: string;
  source: 'manual' | 'vlm_api';
  updated_at: number | null;
};

type TopLeftBbox = {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
};

type ParsedBlock = {
  id: string;
  override_id?: string;
  kind: string;
  heading_level?: number | null;
  text: string;
  bbox?: TopLeftBbox | null;
  y_order?: number;
};

type ParsedTable = {
  id: string;
  caption: string;
  rows: string[][];
  bbox?: TopLeftBbox | null;
  y_order?: number;
};

type ParsedFigure = {
  id: string;
  label?: string;
  caption: string;
  bbox?: TopLeftBbox | null;
  y_order?: number;
};

type ParsedPage = {
  index: number;
  page: number;
  width: number;
  height: number;
  blocks: ParsedBlock[];
  tables: ParsedTable[];
  figures: ParsedFigure[];
};

export type ParsedDocumentPayload = {
  title: string;
  page_count: number;
  total_blocks: number;
  provenance?: {
    provider?: string;
    backend?: string;
    service_url?: string;
  };
  pages: ParsedPage[];
};

type RenderUnit =
  | { type: 'authors'; id: string; authors: ParsedBlock[]; yOrder: number; seq: number }
  | { type: 'block'; item: ParsedBlock; yOrder: number; seq: number }
  | { type: 'table'; item: ParsedTable; yOrder: number; seq: number }
  | { type: 'figure'; item: ParsedFigure; yOrder: number; seq: number };

const LATEX_SNIPPETS: { label: string; insert: string }[] = [
  { label: '分式', insert: '\\frac{}{}' },
  { label: '偏导', insert: '\\frac{\\partial }{\\partial t}' },
  { label: '求和', insert: '\\sum_{i=1}^{n} ' },
  { label: '期望', insert: '\\mathbb{E}_{}' },
  { label: '范数', insert: '\\| \\|_2' },
  { label: '粗体', insert: '\\mathbf{}' },
  { label: '梯度', insert: '\\nabla ' },
  { label: '上下标', insert: '_{}^{}' },
];

function bboxToPdfRect(bbox: TopLeftBbox | null | undefined, pageHeight: number): PdfRect | null {
  if (!bbox) return null;
  const x0 = Number(bbox.x0);
  const y0 = Number(bbox.y0);
  const x1 = Number(bbox.x1);
  const y1 = Number(bbox.y1);
  if (![x0, y0, x1, y1, pageHeight].every(Number.isFinite)) return null;
  const pdfY0 = Math.max(0, pageHeight - y1);
  const pdfY1 = Math.max(0, pageHeight - y0);
  if (!(x0 < x1 && pdfY0 < pdfY1)) return null;
  return [
    Math.round(x0 * 100) / 100,
    Math.round(pdfY0 * 100) / 100,
    Math.round(x1 * 100) / 100,
    Math.round(pdfY1 * 100) / 100,
  ];
}

function stripOuterMathDelimiters(text: string): string {
  let s = text.trim();
  if (s.startsWith('$$') && s.endsWith('$$') && s.length > 4) {
    s = s.slice(2, -2).trim();
  } else if (s.startsWith('\\[') && s.endsWith('\\]') && s.length > 4) {
    s = s.slice(2, -2).trim();
  } else if (s.startsWith('$') && s.endsWith('$') && s.length > 2) {
    s = s.slice(1, -1).trim();
  }
  s = s.replace(/(?:(?:\\qquad|\\quad)\s*){2,}\((\d+(?:\.\d+)?|[A-Z]\.\d+)\)\s*$/, '\\tag{$1}');
  return s.trim();
}

function buildOrderedPageUnits(p: ParsedPage): RenderUnit[] {
  const units: RenderUnit[] = [];
  let seq = 0;

  let idx = 0;
  while (idx < p.blocks.length) {
    const blk = p.blocks[idx];
    if (blk.kind === 'author') {
      const group: ParsedBlock[] = [];
      while (idx < p.blocks.length && p.blocks[idx].kind === 'author') {
        group.push(p.blocks[idx]);
        idx += 1;
      }
      units.push({
        type: 'authors',
        id: `authors-${p.page}-${group[0].id}`,
        authors: group,
        yOrder: group[0].y_order ?? group[0].bbox?.y0 ?? 120,
        seq: seq++,
      });
      continue;
    }
    units.push({
      type: 'block',
      item: blk,
      yOrder: blk.y_order ?? blk.bbox?.y0 ?? 5000 + seq,
      seq: seq++,
    });
    idx += 1;
  }

  for (const fig of p.figures) {
    units.push({
      type: 'figure',
      item: fig,
      yOrder: fig.y_order ?? fig.bbox?.y0 ?? 4000 + seq,
      seq: seq++,
    });
  }

  for (const tbl of p.tables) {
    units.push({
      type: 'table',
      item: tbl,
      yOrder: tbl.y_order ?? tbl.bbox?.y0 ?? 4500 + seq,
      seq: seq++,
    });
  }

  const textUnits = units.filter((u) => u.type === 'block' || u.type === 'authors');
  const floatUnits = units
    .filter((u) => u.type === 'figure' || u.type === 'table')
    .sort((a, b) => a.yOrder - b.yOrder || a.seq - b.seq);

  if (!floatUnits.length) return textUnits;
  if (!textUnits.length) return floatUnits;

  const topFloats = floatUnits.filter((f) => f.yOrder < p.height * 0.42);
  const bottomFloats = floatUnits.filter((f) => f.yOrder >= p.height * 0.42);

  if (p.page === 1) {
    let headerEnd = 0;
    while (
      headerEnd < textUnits.length &&
      (textUnits[headerEnd].type === 'authors' ||
        (textUnits[headerEnd].type === 'block' &&
          (textUnits[headerEnd] as { type: 'block'; item: ParsedBlock }).item.heading_level === 1))
    ) {
      headerEnd += 1;
    }
    return [
      ...textUnits.slice(0, headerEnd),
      ...topFloats,
      ...textUnits.slice(headerEnd),
      ...bottomFloats,
    ];
  }

  return [...topFloats, ...textUnits, ...bottomFloats];
}

export function ParsedDocumentView({
  paperId,
  parseVersion,
  currentPage,
  compact = false,
  onJumpToPage,
}: {
  paperId: string;
  parseVersion?: string | null;
  currentPage: number;
  compact?: boolean;
  onJumpToPage: (page: number, rect?: PdfRect | null, label?: string) => void;
}) {
  const macros = useLatexMacros();
  const [doc, setDoc] = useState<ParsedDocumentPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [onlyCurrentPage, setOnlyCurrentPage] = useState(false);
  const [activeBlockId, setActiveBlockId] = useState<string | null>(null);
  const [svgPreviewIds, setSvgPreviewIds] = useState<Record<string, boolean>>({});
  const [formulaOverrides, setFormulaOverrides] = useState<Record<string, FormulaOverrideEntry>>(
    {},
  );
  const [editingEqId, setEditingEqId] = useState<string | null>(null);
  const [draftTex, setDraftTex] = useState('');
  const [eqSaveBusy, setEqSaveBusy] = useState(false);
  const [eqSaveError, setEqSaveError] = useState('');
  const eqInputRef = useRef<HTMLTextAreaElement>(null);
  const pageRefs = useRef<Map<number, HTMLElement>>(new Map());
  const lastScrolledPage = useRef<number>(currentPage);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError('');
    void Promise.all([
      api<ParsedDocumentPayload>(
        `/papers/${encodeURIComponent(paperId)}/parse-result?format=document`,
      ),
      api<{ items?: Record<string, FormulaOverrideEntry> }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides`,
      ).catch(() => ({ items: {} })),
    ])
      .then(([payload, ovRes]) => {
        if (!alive) return;
        setDoc(payload);
        setFormulaOverrides(ovRes.items || {});
      })
      .catch((failure: Error) => {
        if (!alive) return;
        setDoc(null);
        setError(failure.message || '暂无法加载结构化解析全文');
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [paperId, parseVersion]);

  useEffect(() => {
    const onOverridesChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ paperId?: string }>).detail;
      if (detail?.paperId && detail.paperId !== paperId) return;
      api<{ items?: Record<string, FormulaOverrideEntry> }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides`,
      )
        .then((res) => setFormulaOverrides(res.items || {}))
        .catch(() => {});
    };
    window.addEventListener(FORMULA_OVERRIDES_EVENT, onOverridesChanged);
    return () => window.removeEventListener(FORMULA_OVERRIDES_EVENT, onOverridesChanged);
  }, [paperId]);

  useEffect(() => {
    if (!compact || onlyCurrentPage || !doc) return;
    if (lastScrolledPage.current === currentPage) return;
    lastScrolledPage.current = currentPage;
    const node = pageRefs.current.get(currentPage);
    if (node) {
      node.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [compact, onlyCurrentPage, currentPage, doc]);

  const visiblePages = useMemo(() => {
    if (!doc) return [];
    if (onlyCurrentPage) {
      return doc.pages.filter((p) => p.page === currentPage);
    }
    return doc.pages;
  }, [doc, onlyCurrentPage, currentPage]);

  function overrideKeyForBlock(blk: ParsedBlock): string {
    return sanitizeTargetKey(`eq:${blk.override_id || blk.id}`);
  }

  function startEditEquation(blk: ParsedBlock) {
    const key = overrideKeyForBlock(blk);
    const existing = formulaOverrides[key];
    setEditingEqId(blk.id);
    setDraftTex(existing?.tex ?? stripOuterMathDelimiters(blk.text));
    setEqSaveError('');
  }

  function insertSnippet(snippet: string) {
    const el = eqInputRef.current;
    if (!el) {
      setDraftTex((prev) => prev + snippet);
      return;
    }
    const start = el.selectionStart ?? draftTex.length;
    const end = el.selectionEnd ?? draftTex.length;
    const next = draftTex.slice(0, start) + snippet + draftTex.slice(end);
    setDraftTex(next);
    window.requestAnimationFrame(() => {
      el.focus();
      const caret = start + snippet.length;
      el.setSelectionRange(caret, caret);
    });
  }

  async function saveEquationOverride(blk: ParsedBlock, nextTex: string) {
    const key = overrideKeyForBlock(blk);
    setEqSaveBusy(true);
    setEqSaveError('');
    try {
      const res = await api<{
        tex: string;
        source: 'manual' | 'vlm_api';
        updated_at: number | null;
      }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides?target=${encodeURIComponent(key)}`,
        {
          method: 'PUT',
          body: JSON.stringify({ tex: nextTex.trim(), source: 'manual' }),
        },
      );
      setFormulaOverrides((prev) => {
        const next = { ...prev };
        if (!res.tex) delete next[key];
        else next[key] = { tex: res.tex, source: res.source, updated_at: res.updated_at };
        return next;
      });
      window.dispatchEvent(new CustomEvent(FORMULA_OVERRIDES_EVENT, { detail: { paperId } }));
      setEditingEqId(null);
    } catch (failure) {
      setEqSaveError((failure as Error).message || '保存失败');
    } finally {
      setEqSaveBusy(false);
    }
  }

  if (loading) {
    return (
      <div className="parsed-doc-shell">
        <p className="parsed-doc-status">正在加载结构化解析全文…</p>
      </div>
    );
  }

  if (error || !doc) {
    return (
      <div className="parsed-doc-shell">
        <p className="parsed-doc-status is-error">{error || '暂无已完成的标准解析结果。'}</p>
      </div>
    );
  }

  return (
    <div className={`parsed-doc-shell ${compact ? 'is-compact' : ''}`} aria-label="解析全文视图">
      <div className="parsed-doc-header">
        <div className="parsed-doc-meta">
          <span className="parsed-doc-badge">
            {doc.provenance?.backend || doc.provenance?.provider || 'VLM 解析'}
          </span>
          <span className="parsed-doc-count">
            {doc.page_count} 页 · {doc.total_blocks} 块
          </span>
        </div>
        <div className="parsed-doc-actions">
          <button
            type="button"
            className={`parsed-doc-pill ${onlyCurrentPage ? 'is-active' : ''}`}
            aria-pressed={onlyCurrentPage}
            onClick={() => setOnlyCurrentPage((v) => !v)}
          >
            {onlyCurrentPage ? `仅第 ${currentPage} 页` : '全部页'}
          </button>
          <a
            className="parsed-doc-pill"
            href={`/api/papers/${encodeURIComponent(paperId)}/parse-result?format=markdown`}
          >
            导出 MD
          </a>
        </div>
      </div>

      <div className="parsed-doc-scroll">
        {visiblePages.map((p) => {
          const orderedUnits = buildOrderedPageUnits(p);
          return (
            <section
              key={p.page}
              ref={(el) => {
                if (el) pageRefs.current.set(p.page, el);
                else pageRefs.current.delete(p.page);
              }}
              className={`parsed-doc-page ${p.page === currentPage ? 'is-current-page' : ''}`}
            >
              <header className="parsed-doc-page-head">
                <button
                  type="button"
                  className="parsed-doc-page-jump"
                  onClick={() => onJumpToPage(p.page, null, `第 ${p.page} 页`)}
                >
                  第 {p.page} 页
                </button>
                <span className="parsed-doc-page-stats">
                  {p.blocks.length} 段{p.figures.length > 0 ? ` · ${p.figures.length} 图` : ''}
                  {p.tables.length > 0 ? ` · ${p.tables.length} 表` : ''}
                </span>
              </header>

              <div className="parsed-doc-blocks">
                {orderedUnits.map((unit) => {
                  if (unit.type === 'authors') {
                    return (
                      <div key={unit.id} className="parsed-doc-authors-grid">
                        {unit.authors.map((a) => {
                          const lines = a.text
                            .split('\n')
                            .map((s) => s.trim())
                            .filter(Boolean);
                          const name = lines[0] || a.text;
                          const rest = lines.slice(1);
                          return (
                            <div
                              key={a.id}
                              className="parsed-doc-author-card"
                              onClick={() =>
                                onJumpToPage(p.page, bboxToPdfRect(a.bbox, p.height), name)
                              }
                            >
                              <div className="parsed-doc-author-name">{name}</div>
                              {rest.map((line, li) => (
                                <div key={li} className="parsed-doc-author-meta">
                                  {line}
                                </div>
                              ))}
                            </div>
                          );
                        })}
                      </div>
                    );
                  }

                  if (unit.type === 'figure') {
                    const fig = unit.item;
                    const rect = bboxToPdfRect(fig.bbox, p.height);
                    const useSvg = Boolean(svgPreviewIds[fig.id]);
                    const imgUrl = rect
                      ? buildPdfCropUrl(paperId, p.page, rect, 2.8, {
                          format: useSvg ? 'svg' : 'png',
                        })
                      : null;
                    const svgDownloadUrl = rect
                      ? buildPdfCropUrl(paperId, p.page, rect, 3, { format: 'svg', download: true })
                      : null;
                    const pdfDownloadUrl = rect
                      ? buildPdfCropUrl(paperId, p.page, rect, 3, { format: 'pdf', download: true })
                      : null;
                    return (
                      <figure
                        key={fig.id}
                        className={`parsed-doc-figure-card ${activeBlockId === fig.id ? 'is-active' : ''}`}
                        onClick={() => {
                          setActiveBlockId(fig.id);
                          onJumpToPage(
                            p.page,
                            rect,
                            fig.label || fig.caption || `第 ${p.page} 页插图`,
                          );
                        }}
                      >
                        {rect && (
                          <div
                            className="parsed-doc-item-tools"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <span className="parsed-doc-item-tag">
                              {useSvg ? '矢量 SVG 预览' : fig.label || '原图'}
                            </span>
                            <div className="parsed-doc-item-btns">
                              <button
                                type="button"
                                className={`parsed-doc-mini-btn ${useSvg ? 'is-active' : ''}`}
                                onClick={() =>
                                  setSvgPreviewIds((prev) => ({
                                    ...prev,
                                    [fig.id]: !prev[fig.id],
                                  }))
                                }
                                title="尝试从 PDF 原生路径提取并切换矢量 SVG 预览"
                              >
                                {useSvg ? '切回原图' : '转矢量 SVG'}
                              </button>
                              {svgDownloadUrl && (
                                <a className="parsed-doc-mini-btn" href={svgDownloadUrl}>
                                  下载 SVG
                                </a>
                              )}
                              {pdfDownloadUrl && (
                                <a
                                  className="parsed-doc-mini-btn"
                                  href={pdfDownloadUrl}
                                  title="100% 无损原生 PDF 矢量裁剪，可直接用于 LaTeX / Illustrator"
                                >
                                  无损矢量 PDF
                                </a>
                              )}
                            </div>
                          </div>
                        )}
                        {imgUrl && (
                          <img
                            src={imgUrl}
                            alt={fig.caption || fig.label || `第 ${p.page} 页插图`}
                            loading="lazy"
                          />
                        )}
                        {(fig.caption || fig.label) && (
                          <figcaption className="parsed-doc-caption">
                            <InlineMathText text={fig.caption || fig.label || ''} bareLatex />
                          </figcaption>
                        )}
                      </figure>
                    );
                  }

                  if (unit.type === 'table') {
                    const tbl = unit.item;
                    const rect = bboxToPdfRect(tbl.bbox, p.height);
                    const header = tbl.rows[0] || [];
                    const body = tbl.rows.slice(1);
                    return (
                      <figure
                        key={tbl.id}
                        className={`parsed-doc-table-card ${activeBlockId === tbl.id ? 'is-active' : ''}`}
                        onClick={() => {
                          setActiveBlockId(tbl.id);
                          onJumpToPage(p.page, rect, tbl.caption || `第 ${p.page} 页表格`);
                        }}
                      >
                        {tbl.caption && (
                          <figcaption className="parsed-doc-caption">
                            <InlineMathText text={tbl.caption} bareLatex />
                          </figcaption>
                        )}
                        <div className="parsed-doc-table-wrap">
                          <table>
                            {header.length > 0 && (
                              <thead>
                                <tr>
                                  {header.map((cell, ci) => (
                                    <th key={ci}>
                                      <InlineMathText text={cell} bareLatex />
                                    </th>
                                  ))}
                                </tr>
                              </thead>
                            )}
                            <tbody>
                              {body.map((row, ri) => (
                                <tr key={ri}>
                                  {row.map((cell, ci) => (
                                    <td key={ci}>
                                      <InlineMathText text={cell} bareLatex />
                                    </td>
                                  ))}
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </figure>
                    );
                  }

                  const blk = unit.item;
                  const rect = bboxToPdfRect(blk.bbox, p.height);
                  const isActive = activeBlockId === blk.id;
                  const handleClick = () => {
                    setActiveBlockId(blk.id);
                    onJumpToPage(p.page, rect, blk.text.slice(0, 28));
                  };

                  if (blk.kind === 'heading') {
                    const level = blk.heading_level || 2;
                    if (level === 1) {
                      return (
                        <h1
                          key={blk.id}
                          className={`parsed-doc-block is-title ${isActive ? 'is-active' : ''}`}
                          onClick={handleClick}
                          title="点击定位到 PDF 原文"
                        >
                          <InlineMathText text={blk.text} />
                        </h1>
                      );
                    }
                    if (level === 2) {
                      return (
                        <h2
                          key={blk.id}
                          className={`parsed-doc-block is-h2 ${isActive ? 'is-active' : ''}`}
                          onClick={handleClick}
                          title="点击定位到 PDF 原文"
                        >
                          <InlineMathText text={blk.text} />
                        </h2>
                      );
                    }
                    return (
                      <h3
                        key={blk.id}
                        className={`parsed-doc-block is-h3 ${isActive ? 'is-active' : ''}`}
                        onClick={handleClick}
                        title="点击定位到 PDF 原文"
                      >
                        <InlineMathText text={blk.text} />
                      </h3>
                    );
                  }

                  if (blk.kind === 'equation') {
                    const ovKey = overrideKeyForBlock(blk);
                    const override = formulaOverrides[ovKey];
                    const effectiveTex = override?.tex ?? stripOuterMathDelimiters(blk.text);
                    const isEditing = editingEqId === blk.id;
                    const draftValidation = isEditing
                      ? validateAndCleanLatex(draftTex, macros)
                      : null;
                    return (
                      <div
                        key={blk.id}
                        className={`parsed-doc-block is-equation ${isActive ? 'is-active' : ''} ${isEditing ? 'is-editing' : ''}`}
                        onClick={isEditing ? undefined : handleClick}
                        title={isEditing ? undefined : '点击定位到 PDF 原文公式'}
                      >
                        <div className="parsed-doc-item-tools" onClick={(e) => e.stopPropagation()}>
                          <span className="parsed-doc-item-tag">
                            {override ? '已订正公式' : 'LaTeX 公式'}
                          </span>
                          <div className="parsed-doc-item-btns">
                            {!isEditing && (
                              <button
                                type="button"
                                className="parsed-doc-mini-btn"
                                onClick={() => startEditEquation(blk)}
                              >
                                ✎ 编辑公式
                              </button>
                            )}
                          </div>
                        </div>

                        <div className="parsed-doc-eq-render">
                          <MathView
                            tex={isEditing ? draftValidation?.cleanTex || draftTex : effectiveTex}
                            displayMode
                          />
                        </div>

                        {isEditing && (
                          <div
                            className="parsed-doc-eq-editor"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <div className="parsed-doc-eq-snippets">
                              {LATEX_SNIPPETS.map((sn) => (
                                <button
                                  key={sn.label}
                                  type="button"
                                  className="parsed-doc-mini-btn"
                                  onClick={() => insertSnippet(sn.insert)}
                                >
                                  {sn.label}
                                </button>
                              ))}
                            </div>
                            <textarea
                              ref={eqInputRef}
                              className="parsed-doc-eq-textarea"
                              rows={3}
                              value={draftTex}
                              onChange={(e) => setDraftTex(e.target.value)}
                              aria-label="编辑公式 LaTeX"
                            />
                            {draftValidation && draftValidation.status !== 'valid' && (
                              <p className="parsed-doc-eq-warn">
                                {draftValidation.reason || 'LaTeX 语法待检查'}
                              </p>
                            )}
                            {eqSaveError && <p className="parsed-doc-eq-warn">{eqSaveError}</p>}
                            <div className="parsed-doc-eq-actions">
                              <button
                                type="button"
                                className="parsed-doc-mini-btn is-primary"
                                disabled={eqSaveBusy || !draftTex.trim()}
                                onClick={() => void saveEquationOverride(blk, draftTex)}
                              >
                                {eqSaveBusy ? '保存中…' : '保存订正'}
                              </button>
                              {override && (
                                <button
                                  type="button"
                                  className="parsed-doc-mini-btn"
                                  disabled={eqSaveBusy}
                                  onClick={() => void saveEquationOverride(blk, '')}
                                >
                                  恢复原解析
                                </button>
                              )}
                              <button
                                type="button"
                                className="parsed-doc-mini-btn"
                                disabled={eqSaveBusy}
                                onClick={() => setEditingEqId(null)}
                              >
                                取消
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  }

                  if (blk.kind === 'code') {
                    return (
                      <pre
                        key={blk.id}
                        className={`parsed-doc-block is-code ${isActive ? 'is-active' : ''}`}
                        onClick={handleClick}
                      >
                        <code>{blk.text}</code>
                      </pre>
                    );
                  }

                  if (blk.kind === 'list_item') {
                    return (
                      <p
                        key={blk.id}
                        className={`parsed-doc-block is-list-item ${isActive ? 'is-active' : ''}`}
                        onClick={handleClick}
                      >
                        <InlineMathText text={blk.text} />
                      </p>
                    );
                  }

                  if (blk.kind === 'caption' || blk.kind === 'footnote') {
                    return (
                      <p
                        key={blk.id}
                        className={`parsed-doc-block is-note ${isActive ? 'is-active' : ''}`}
                        onClick={handleClick}
                      >
                        <InlineMathText text={blk.text} />
                      </p>
                    );
                  }

                  return (
                    <p
                      key={blk.id}
                      className={`parsed-doc-block is-paragraph ${isActive ? 'is-active' : ''}`}
                      onClick={handleClick}
                    >
                      <InlineMathText text={blk.text} />
                    </p>
                  );
                })}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
