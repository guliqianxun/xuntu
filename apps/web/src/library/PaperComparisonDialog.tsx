import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { copyAsyncTextToClipboard } from '../app/clipboard';
import { LibraryDialog } from './LibraryDialog';
import type { LibraryPaper } from './library-state';
import './paper-comparison.css';

export type ComparisonEvidenceRef = {
  paper_id: string;
  citation_key: string;
  page: number;
  quote: string;
};

export type ComparisonCell = {
  summary: string;
  evidence_refs: ComparisonEvidenceRef[];
};

export type ComparisonColumn = {
  key: string;
  label: string;
  is_custom?: boolean;
};

export type ComparisonRow = {
  paper_id: string;
  title: string;
  authors?: string[];
  author?: string;
  year?: string | null;
  venue?: string | null;
  citation_key: string;
  doi?: string | null;
  media_kind?: string;
  cells: Record<string, ComparisonCell>;
};

export type ComparisonMatrix = {
  id: string;
  title: string;
  focus_question: string;
  paper_ids: string[];
  columns: ComparisonColumn[];
  rows: ComparisonRow[];
  synthesis_markdown: string;
  created_at: number;
  updated_at: number;
  provider?: string | null;
  model?: string | null;
};

export function PaperComparisonWorkspace({
  papers,
  initialSelectedIds,
  onOpenPaper,
  onAfterNavigate,
  onBusyChange,
}: {
  papers: LibraryPaper[];
  initialSelectedIds: string[];
  onOpenPaper: (paperId: string) => void;
  onAfterNavigate?: () => void;
  onBusyChange?: (busy: boolean) => void;
}) {
  const [selectedIds, setSelectedIds] = useState<string[]>(() => initialSelectedIds);
  // Papers the user gave a problem grade are hidden unless asked for or already picked.
  const [showFlagged, setShowFlagged] = useState(false);
  const flaggedCount = papers.filter((paper) => paper.critique?.grade?.negative).length;
  const candidates = papers.filter(
    (paper) => showFlagged || !paper.critique?.grade?.negative || selectedIds.includes(paper.id),
  );
  const [title, setTitle] = useState('');
  const [focus, setFocus] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [activeMatrix, setActiveMatrix] = useState<ComparisonMatrix | null>(null);
  const [savedMatrices, setSavedMatrices] = useState<ComparisonMatrix[]>([]);
  const [copiedBundle, setCopiedBundle] = useState(false);

  const initialKey = initialSelectedIds.join(',');
  useEffect(() => {
    if (initialSelectedIds.length > 0) {
      setSelectedIds(initialSelectedIds);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- initialKey is the value-equality key of initialSelectedIds
  }, [initialKey]);

  useEffect(() => {
    onBusyChange?.(busy);
  }, [busy, onBusyChange]);

  async function refreshHistory() {
    try {
      const data = await api<{ items: ComparisonMatrix[] }>('/comparisons');
      setSavedMatrices(data.items || []);
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  useEffect(() => {
    void refreshHistory();
  }, []);

  function togglePaper(paperId: string) {
    setSelectedIds((prev) =>
      prev.includes(paperId) ? prev.filter((id) => id !== paperId) : [...prev, paperId],
    );
  }

  async function runCompare(useAi: boolean) {
    if (selectedIds.length < 2) {
      setError('请至少选择 2 篇文献再生成对比矩阵。');
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const created = await api<ComparisonMatrix>('/comparisons', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          paper_ids: selectedIds,
          title: title.trim(),
          focus: focus.trim(),
          use_ai: useAi,
        }),
      });
      setActiveMatrix(created);
      setNotice(
        useAi
          ? '已完成有据 AI 跨文献对比分析，每条证据均锚定原始页码与摘录。'
          : '已按年份整理对比矩阵（可随时补充 AI 深度提炼或导出）。',
      );
      await refreshHistory();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function removeSaved(matrixId: string) {
    setError('');
    try {
      await api(`/comparisons/${encodeURIComponent(matrixId)}`, { method: 'DELETE' });
      if (activeMatrix?.id === matrixId) setActiveMatrix(null);
      await refreshHistory();
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function exportBundle(downloadFile: boolean) {
    if (!activeMatrix) return;
    setError('');
    try {
      if (downloadFile) {
        const resp = await fetch(`/api/comparisons/${encodeURIComponent(activeMatrix.id)}/export`);
        if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
        const markdown = await resp.text();
        const url = URL.createObjectURL(
          new Blob([markdown], { type: 'text/markdown;charset=utf-8' }),
        );
        const link = document.createElement('a');
        link.href = url;
        link.download = `${activeMatrix.id}.md`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } else {
        const { copied, text } = await copyAsyncTextToClipboard(async () => {
          const resp = await fetch(
            `/api/comparisons/${encodeURIComponent(activeMatrix.id)}/export`,
          );
          if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
          return resp.text();
        });
        if (!text.trim()) throw new Error('对比报告内容为空。');
        if (!copied) throw new Error('浏览器阻止了剪贴板写入，请点击「下载 .md」。');
        setCopiedBundle(true);
        setTimeout(() => setCopiedBundle(false), 1800);
      }
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  return (
    <div className="paper-comparison-dialog">
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="comparison-notice" role="status">
          {notice}
        </p>
      )}

      <div className="comparison-controls">
        <div className="comparison-inputs">
          <label className="app-field">
            <span>对比矩阵标题（可选）</span>
            <input
              value={title}
              placeholder="例如：短临降水扩散模型演进对比"
              disabled={busy}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <label className="app-field">
            <span>研究关注点（用于 AI 提炼自定义对比维度）</span>
            <input
              value={focus}
              placeholder="例如：物理先验融合方式、推理速度与极端强降水表现差异"
              disabled={busy}
              onChange={(event) => setFocus(event.target.value)}
            />
          </label>
        </div>

        <details className="comparison-picker" name="comparison-accordion" open={!activeMatrix}>
          <summary>选择参与对比的文献（已选 {selectedIds.length} 篇 / 至少 2 篇）</summary>
          {flaggedCount > 0 && (
            <label className="comparison-flagged-toggle">
              <input
                type="checkbox"
                checked={showFlagged}
                onChange={(event) => setShowFlagged(event.target.checked)}
              />
              显示问题文献（{flaggedCount} 篇，判定为「问题」等级）
            </label>
          )}
          <div className="comparison-paper-checklist">
            {candidates.map((paper) => {
              const checked = selectedIds.includes(paper.id);
              return (
                <label key={paper.id} className="comparison-paper-option">
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={busy}
                    onChange={() => togglePaper(paper.id)}
                  />
                  <span>
                    <strong>{paper.title}</strong>
                    <small>
                      {[
                        paper.critique?.grade?.negative && `⚠ ${paper.critique.grade.label}`,
                        paper.year,
                        paper.author || (paper.authors || [])[0],
                        paper.venue,
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </small>
                  </span>
                </label>
              );
            })}
          </div>
        </details>

        <div className="comparison-action-bar">
          <button
            type="button"
            className="button primary"
            disabled={busy || selectedIds.length < 2}
            onClick={() => void runCompare(false)}
          >
            {busy ? '生成中…' : '快速生成对比矩阵'}
          </button>
          <button
            type="button"
            className="button"
            disabled={busy || selectedIds.length < 2}
            onClick={() => void runCompare(true)}
          >
            {busy ? '分析中…' : 'AI 深度对比提炼'}
          </button>
          {activeMatrix && (
            <>
              <button type="button" className="button" onClick={() => void exportBundle(false)}>
                {copiedBundle ? '已复制 Markdown + BibTeX' : '复制 Markdown + BibTeX'}
              </button>
              <button type="button" className="button" onClick={() => void exportBundle(true)}>
                下载 .md 综述包
              </button>
            </>
          )}
        </div>
      </div>

      {activeMatrix && (
        <section className="comparison-result" aria-label="对比矩阵结果">
          <header className="comparison-result-header">
            <h3>{activeMatrix.title}</h3>
            <small>
              共 {activeMatrix.rows.length} 篇
              {activeMatrix.model ? ` · 由 ${activeMatrix.model} 辅助提炼` : ''}
            </small>
          </header>

          <div className="comparison-table-wrap">
            <table className="comparison-table">
              <thead>
                <tr>
                  <th>文献 / 年份</th>
                  {activeMatrix.columns.map((col) => (
                    <th key={col.key}>
                      {col.label}
                      {col.is_custom && <span className="asset-pill">AI 维度</span>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {activeMatrix.rows.map((row) => (
                  <tr key={row.paper_id}>
                    <th scope="row">
                      <button
                        type="button"
                        className="comparison-paper-link"
                        onClick={() => {
                          onAfterNavigate?.();
                          onOpenPaper(row.paper_id);
                        }}
                      >
                        <strong>{row.title}</strong>
                      </button>
                      <small className="comparison-paper-sub">
                        {[row.year || '年份未知', row.venue, `[${row.citation_key}]`]
                          .filter(Boolean)
                          .join(' · ')}
                      </small>
                    </th>
                    {activeMatrix.columns.map((col) => {
                      const cell = row.cells[col.key] || { summary: '—', evidence_refs: [] };
                      return (
                        <td key={`${row.paper_id}:${col.key}`}>
                          <p className="comparison-cell-text">{cell.summary}</p>
                          {cell.evidence_refs.length > 0 && (
                            <div className="comparison-ref-chips">
                              {cell.evidence_refs.map((ref, idx) => (
                                <button
                                  key={`${ref.page}:${idx}`}
                                  type="button"
                                  className="comparison-ref-chip"
                                  title={ref.quote}
                                  onClick={() => {
                                    onAfterNavigate?.();
                                    onOpenPaper(row.paper_id);
                                  }}
                                >
                                  p.{ref.page}
                                </button>
                              ))}
                            </div>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {activeMatrix.synthesis_markdown && (
            <div className="comparison-synthesis-prose">
              <h4>跨文献综合评述</h4>
              <pre>{activeMatrix.synthesis_markdown}</pre>
            </div>
          )}
        </section>
      )}

      {savedMatrices.length > 0 && (
        <details className="comparison-history" name="comparison-accordion">
          <summary>历史对比矩阵（{savedMatrices.length}）</summary>
          <ul>
            {savedMatrices.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    setActiveMatrix(item);
                    setSelectedIds(item.paper_ids);
                  }}
                >
                  {item.title}（{item.paper_ids.length} 篇）
                </button>
                <button
                  type="button"
                  className="button small paper-delete-btn"
                  onClick={() => void removeSaved(item.id)}
                >
                  删除
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function PaperComparisonDialog({
  papers,
  initialSelectedIds,
  onOpenPaper,
  onClose,
}: {
  papers: LibraryPaper[];
  initialSelectedIds: string[];
  onOpenPaper: (paperId: string) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);

  return (
    <LibraryDialog
      title="多篇文献对比矩阵"
      size="xl"
      busy={busy}
      onClose={onClose}
      className="paper-discovery-dialog"
    >
      <PaperComparisonWorkspace
        papers={papers}
        initialSelectedIds={initialSelectedIds}
        onOpenPaper={onOpenPaper}
        onAfterNavigate={onClose}
        onBusyChange={setBusy}
      />
    </LibraryDialog>
  );
}
