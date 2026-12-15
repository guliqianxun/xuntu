import type { TextLayerMode } from './automatic-text-layer';
import { useEffect, useRef, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import type { MachineTextLayout } from './machine-text-selection';
import { ReaderIcon } from './ReaderIcon';
import {
  searchPdfText,
  searchQuery,
  type PdfSearchProgress,
  type PdfSearchResult,
} from './pdf-text-search';
import './pdf-text-search.css';

type Props = {
  pdf: PDFDocumentProxy | null;
  active: boolean;
  machineEnabled: boolean;
  textLayerMode?: TextLayerMode;
  machineLayout: MachineTextLayout | null;
  machineError: string;
  machineLoading?: boolean;
  onNavigate: (page: number) => void;
};
type SearchState = {
  pdf: PDFDocumentProxy;
  query: string;
  layout: MachineTextLayout | null;
  attempt: number;
  textLayerMode: TextLayerMode;
  progress?: PdfSearchProgress;
  result?: PdfSearchResult;
  error?: string;
};

function pageNumbers(pages: number[]): string {
  return pages.slice(0, 20).join('、') + (pages.length > 20 ? ` 等 ${pages.length} 页` : '');
}

export function PdfTextSearch({
  pdf,
  active,
  machineEnabled,
  textLayerMode = 'machine',
  machineLayout,
  machineError,
  machineLoading,
  onNavigate,
}: Props) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [state, setState] = useState<SearchState | null>(null);
  const [selected, setSelected] = useState(-1);
  const [attempt, setAttempt] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const needle = searchQuery(query);
  const layout = machineEnabled ? machineLayout : null;
  const waitingForMachine = machineLoading ?? (machineEnabled && !layout && !machineError);
  const current =
    active &&
    open &&
    !waitingForMachine &&
    state?.pdf === pdf &&
    state.query === needle &&
    state.layout === layout &&
    state.attempt === attempt &&
    state.textLayerMode === textLayerMode
      ? state
      : null;
  const result = current?.result;
  const progress = result ?? current?.progress;

  useEffect(() => {
    if (!active) return;
    const shortcut = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'f')
        return;
      const target = event.target;
      if (
        target instanceof Element &&
        target !== input.current &&
        target.closest(
          'input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]',
        )
      )
        return;
      event.preventDefault();
      setOpen(true);
      input.current?.focus();
      input.current?.select();
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [active]);

  useEffect(() => {
    if (open && active) input.current?.focus();
  }, [open, active]);

  useEffect(() => {
    setSelected(-1);
    if (!open || !active || !pdf || !needle || waitingForMachine) return;
    const controller = new AbortController();
    const identity = { pdf, query: needle, layout, attempt, textLayerMode };
    setState(identity);
    searchPdfText(pdf, needle, {
      signal: controller.signal,
      machineLayout: layout,
      textLayerMode,
      onProgress: (progress) => {
        if (!controller.signal.aborted) setState({ ...identity, progress });
      },
    }).then(
      (result) => {
        if (!controller.signal.aborted) setState({ ...identity, result });
      },
      (error: unknown) => {
        if (!controller.signal.aborted)
          setState({
            ...identity,
            error: error instanceof Error ? error.message : '正文查找失败。',
          });
      },
    );
    return () => controller.abort();
  }, [pdf, open, active, needle, layout, waitingForMachine, attempt, textLayerMode]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }

  function move(direction: number) {
    if (!result?.results.length) return;
    const next =
      selected < 0
        ? direction > 0
          ? 0
          : result.results.length - 1
        : (selected + direction + result.results.length) % result.results.length;
    setSelected(next);
    onNavigate(result.results[next].page);
  }

  const match = result?.results[Math.max(0, selected)];
  return (
    <div className="pdf-text-search">
      <button
        ref={button}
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
          aria-label="查找 PDF 正文"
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
                ref={input}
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
              className="button small"
              aria-label="上一处正文匹配"
              disabled={!result?.results.length}
              onClick={() => move(-1)}
            >
              ↑
            </button>
            <button
              className="button small"
              aria-label="下一处正文匹配"
              disabled={!result?.results.length}
              onClick={() => move(1)}
            >
              ↓
            </button>
            <button className="button small" aria-label="关闭正文查找" onClick={close}>
              ×
            </button>
          </div>
          <p className="muted">
            {machineEnabled
              ? textLayerMode === 'auto'
                ? '按阅读页自动选择原生或识别文字（识别结果未核验）。'
                : '支持页查机器文字（未核验），其余页查 PDF 原生文字。'
              : '查找整篇 PDF 原生文字；图片内文字不在此范围，可开启已有机器文字。不调用模型或解析服务。'}{' '}
            不区分大小写，连续空白按一个空格查找。
          </p>
          {!pdf && <p role="status">等待 PDF 载入…</p>}
          {waitingForMachine && <p role="status">正在准备可查找文字…</p>}
          {machineError && <p role="status">识别文字不可用，当前查找原生文字。</p>}
          {current?.error && (
            <p className="error" role="alert">
              {current.error}
            </p>
          )}
          {pdf && needle && !waitingForMachine && !current?.error && !result && (
            <p role="status">
              正在读取与查找：{progress?.scanned ?? 0} / {pdf.numPages} 页；已找到{' '}
              {progress?.matches ?? 0} 处。
            </p>
          )}
          {result && (
            <p role="status">
              {result.matches
                ? `找到 ${result.matches} 处${selected >= 0 ? `，当前第 ${selected + 1} 处` : '；按 Enter 定位第一处'}。`
                : result.failedPages.length ||
                    result.emptyNativePages.length ||
                    result.emptyMachinePages.length
                  ? '已读取文字中未找到匹配；以下页面缺失文字或读取失败，不能据此判断全文无匹配。'
                  : '已查找全部页面的可提取文字，未找到匹配。'}
            </p>
          )}
          {!!progress?.failedPages.length && (
            <p className="error">
              读取失败页：{pageNumbers(progress.failedPages)}。这些页未完成查找。
              {result && (
                <button className="button small" onClick={() => setAttempt((value) => value + 1)}>
                  重试失败页
                </button>
              )}
            </p>
          )}
          {!!progress?.emptyNativePages.length && (
            <p>
              未提取到原生文字的页：{pageNumbers(progress.emptyNativePages)}
              。可能是扫描或图片页；可尝试开启已有机器文字或框选阅读。
            </p>
          )}
          {!!progress?.emptyMachinePages.length && (
            <p>
              机器文字为空的页：{pageNumbers(progress.emptyMachinePages)}
              。本模式未搜索这些页的原生文字。
            </p>
          )}
          {result && result.matches > result.results.length && (
            <p>
              共 {result.matches} 处，仅保留前 {result.results.length} 处供切换；请缩小关键词范围。
            </p>
          )}
          {match && (
            <div className="pdf-text-search-match">
              <p>
                第 {match.page} 页 ·{' '}
                {match.source === 'machine' ? '机器文字 · 未核验' : 'PDF 原生文字'} ·
                仅定位到页，不标示字形位置
              </p>
              <p>
                {match.before}
                <mark>{match.text}</mark>
                {match.after}
              </p>
              {selected < 0 && (
                <button className="button small" onClick={() => move(1)}>
                  定位此页
                </button>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
