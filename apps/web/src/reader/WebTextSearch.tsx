import { useEffect, useMemo, useRef, useState } from 'react';
import { ReaderIcon } from './ReaderIcon';
import { searchWebSnapshotBlocks, type WebBlock } from './web-article-state';
import './pdf-text-search.css';

const KIND_LABELS: Record<WebBlock['kind'], string> = {
  heading: '标题',
  paragraph: '正文',
  blockquote: '引文',
  code_block: '代码块',
  math_block: '公式',
  table: '表格',
  list: '列表',
  figure: '图注',
};

export function WebTextSearch({
  blocks,
  active,
  onNavigate,
}: {
  blocks: WebBlock[];
  active: boolean;
  onNavigate: (blockId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  const result = useMemo(
    () => (open && active ? searchWebSnapshotBlocks(blocks, query) : null),
    [blocks, query, open, active],
  );

  useEffect(() => {
    setSelected(-1);
  }, [query, blocks]);

  useEffect(() => {
    if (!active) return;
    const shortcut = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'f')
        return;
      const target = event.target;
      if (
        target instanceof Element &&
        target !== inputRef.current &&
        target.closest(
          'input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]',
        )
      )
        return;
      event.preventDefault();
      setOpen(true);
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [active]);

  useEffect(() => {
    if (open && active) inputRef.current?.focus();
  }, [open, active]);

  function close() {
    setOpen(false);
    buttonRef.current?.focus();
  }

  function move(direction: number) {
    if (!result?.matches.length) return;
    const next =
      selected < 0
        ? direction > 0
          ? 0
          : result.matches.length - 1
        : (selected + direction + result.matches.length) % result.matches.length;
    setSelected(next);
    onNavigate(result.matches[next].blockId);
  }

  const match = result && result.matches.length > 0 ? result.matches[Math.max(0, selected)] : null;

  return (
    <div className="pdf-text-search">
      <button
        ref={buttonRef}
        type="button"
        className="reader-icon-button"
        aria-label="查找正文"
        title="查找正文（Ctrl / ⌘ + F）"
        aria-expanded={open && active}
        onClick={() => setOpen((value) => !value)}
      >
        <ReaderIcon name="search" />
      </button>
      {open && active && (
        <section
          className="pdf-text-search-panel"
          aria-label="查找文档正文"
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.preventDefault();
              event.stopPropagation();
              close();
            }
          }}
        >
          <div className="pdf-text-search-controls">
            <label>
              查找文字
              <input
                ref={inputRef}
                type="search"
                value={query}
                maxLength={200}
                placeholder="输入原文关键词或短语"
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    move(event.shiftKey ? -1 : 1);
                  }
                }}
              />
            </label>
            <button
              type="button"
              className="button small"
              aria-label="上一处正文匹配"
              disabled={!result?.matches.length}
              onClick={() => move(-1)}
            >
              ↑
            </button>
            <button
              type="button"
              className="button small"
              aria-label="下一处正文匹配"
              disabled={!result?.matches.length}
              onClick={() => move(1)}
            >
              ↓
            </button>
            <button
              type="button"
              className="button small"
              aria-label="关闭正文查找"
              onClick={close}
            >
              ×
            </button>
          </div>
          <p className="muted">
            查找整篇网页/文档快照的所有语义块（含标题、正文、代码、公式、表格与图注）。不区分大小写。
          </p>
          {result && result.query && (
            <p role="status">
              {result.totalMatches
                ? `找到 ${result.totalMatches} 处${selected >= 0 ? `，当前第 ${selected + 1} 处` : '；按 Enter 定位第一处'}。`
                : '已查找全部语义块，未找到匹配。'}
            </p>
          )}
          {result && result.totalMatches > result.matches.length && (
            <p>
              共 {result.totalMatches} 处，仅保留前 {result.matches.length}{' '}
              处供切换；请缩小关键词范围。
            </p>
          )}
          {match && (
            <div className="pdf-text-search-match">
              <p>
                {KIND_LABELS[match.blockKind]} · {match.blockId}
              </p>
              <p>
                {match.before}
                <mark>{match.text}</mark>
                {match.after}
              </p>
              {selected < 0 && (
                <button type="button" className="button small" onClick={() => move(1)}>
                  定位此处
                </button>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
