import { useEffect, useState } from 'react';
import { Badge, SectionBlock } from '../ui';
import { LATEX_MACROS_CHANGED } from '../ui/latex-macros';
import { api } from './api';

type MacroRow = {
  paper_id: string;
  paper_title: string | null;
  name: string;
  definition: string;
  source: 'manual' | 'arxiv_source' | 'guess' | 'pack';
  evidence: string;
};

const SOURCE_LABEL: Record<MacroRow['source'], string> = {
  manual: '手动',
  arxiv_source: '作者源码',
  guess: '寻之推测',
  pack: '宏包导入',
};

/** The personal formula macro library: list, add, delete, and export / import as a pack. */
export function LatexMacroLibrary() {
  const [rows, setRows] = useState<MacroRow[]>([]);
  const [name, setName] = useState('');
  const [definition, setDefinition] = useState('');
  const [error, setError] = useState('');

  const reload = () =>
    api<{ items: MacroRow[] }>('/latex-macros')
      .then((res) => setRows(res.items))
      .catch((failure: Error) => setError(failure.message));

  useEffect(() => {
    void reload();
    window.addEventListener(LATEX_MACROS_CHANGED, reload);
    return () => window.removeEventListener(LATEX_MACROS_CHANGED, reload);
  }, []);

  async function run(action: () => Promise<unknown>) {
    setError('');
    try {
      await action();
      window.dispatchEvent(new Event(LATEX_MACROS_CHANGED));
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function exportPack() {
    const pack = await api<unknown>('/latex-macros/export');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(
      new Blob([JSON.stringify(pack, null, 2)], { type: 'application/json' }),
    );
    link.download = 'xuntu-latex-macros.json';
    link.click();
    URL.revokeObjectURL(link.href);
  }

  return (
    <SectionBlock
      title="公式宏库"
      badge={<Badge tone="neutral">{rows.length} 条</Badge>}
      action={
        <span className="latex-macro-actions">
          <button
            type="button"
            className="button small"
            disabled={!rows.some((row) => !row.paper_id)}
            onClick={() => exportPack().catch((failure: Error) => setError(failure.message))}
          >
            导出宏包
          </button>
          <label className="button small">
            导入宏包
            <input
              type="file"
              accept="application/json,.json"
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = '';
                if (file)
                  void run(async () =>
                    api('/latex-macros/import', { method: 'POST', body: await file.text() }),
                  );
              }}
            />
          </label>
        </span>
      }
    >
      <p className="latex-macro-hint">
        补充 KaTeX 不认识的 LaTeX 命令。全局宏对所有文献生效，单篇宏只对该文献生效并优先；
        让「寻之」修复公式时，它会从 arXiv 源码读取作者定义。导出宏包只含全局宏的名称与定义，
        可交给公版维护者合并，或在另一台设备导入。
      </p>
      <form
        className="latex-macro-form"
        onSubmit={(event) => {
          event.preventDefault();
          void run(async () => {
            await api('/latex-macros', {
              method: 'PUT',
              body: JSON.stringify({ name: name.trim(), definition: definition.trim() }),
            });
            setName('');
            setDefinition('');
          });
        }}
      >
        <input
          aria-label="命令名"
          placeholder="\E"
          pattern="\\[A-Za-z]{1,40}"
          title="反斜杠加字母，如 \E"
          required
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
        <input
          aria-label="定义"
          placeholder="\mathbb{E}，参数写作 #1"
          required
          maxLength={600}
          value={definition}
          onChange={(event) => setDefinition(event.target.value)}
        />
        <button type="submit" className="button small">
          添加全局宏
        </button>
      </form>
      {rows.length > 0 && (
        <ul className="latex-macro-list">
          {rows.map((row) => (
            <li key={`${row.paper_id}:${row.name}`}>
              <code>
                {row.name} → {row.definition}
              </code>
              <span className="latex-macro-meta">
                {row.paper_id ? `单篇 · ${row.paper_title || row.paper_id}` : '全局'} ·{' '}
                {SOURCE_LABEL[row.source] ?? row.source}
              </span>
              <button
                type="button"
                className="button small"
                aria-label={`删除 ${row.name}`}
                onClick={() =>
                  void run(() =>
                    api(
                      `/latex-macros?name=${encodeURIComponent(row.name)}&paper_id=${encodeURIComponent(row.paper_id)}`,
                      { method: 'DELETE' },
                    ),
                  )
                }
              >
                删除
              </button>
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </SectionBlock>
  );
}
