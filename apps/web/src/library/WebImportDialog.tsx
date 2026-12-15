import { useEffect, useRef, useState } from 'react';
import { api } from '../app/api';
import { SegmentedTabs } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import { uploadFormatFile, useFormatPlugins } from './useFormatPlugins';

type ImportedMaterial = { id: string };
export type WebImportJob = {
  job_id: string;
  url: string;
  title: string;
  job_kind?: string;
  status:
    'queued' | 'fetching' | 'archiving_images' | 'saving' | 'completed' | 'failed' | 'cancelled';
  progress: string;
  paper: { id: string; title: string; readable?: boolean } | null;
  error: string | null;
  finished_at?: number | null;
  created_at: number;
  updated_at: number;
};

export function WebImportDialog({
  onClose,
  onImported,
  onJobQueued,
}: {
  onClose: () => void;
  onImported: (material: ImportedMaterial) => void;
  onJobQueued?: (job: WebImportJob) => void;
}) {
  const [mode, setMode] = useState<'url' | 'file' | 'paste'>('url');
  const [url, setUrl] = useState('');
  const [title, setTitle] = useState('');
  const [format, setFormat] = useState('');
  const [content, setContent] = useState('');
  const [originUrl, setOriginUrl] = useState('');
  const [archiveImages, setArchiveImages] = useState(true);
  const [preferHtmlOnly, setPreferHtmlOnly] = useState(false);
  const { plugins } = useFormatPlugins();
  const isArxivUrl = /arxiv\.org\/(?:abs|pdf|html)\//i.test(url.trim());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [duplicateMatches, setDuplicateMatches] = useState<
    { id: string; title: string; filename: string; block_count?: number }[]
  >([]);
  const fileRef = useRef<HTMLInputElement>(null);

  const enabledPlugins = plugins.filter((item) => item.enabled);
  const pasteablePlugins = enabledPlugins.filter((item) => item.supports_paste !== false);
  const enabledExtensions = enabledPlugins.flatMap((item) => item.extensions);
  const enabledAccept = enabledExtensions.join(',');
  const activePastePlugin =
    pasteablePlugins.find((item) => item.id === format) || pasteablePlugins[0] || null;

  useEffect(() => {
    const pasteableIds = pasteablePlugins.map((item) => item.id);
    if (pasteableIds.length > 0 && !pasteableIds.includes(format)) {
      setFormat(pasteableIds[0]);
    }
  }, [pasteablePlugins, format]);

  async function enqueueUrl(replacePaperId: string | null) {
    setBusy(true);
    setError('');
    try {
      const job = await api<WebImportJob>('/web/import-url', {
        method: 'POST',
        body: JSON.stringify({
          url: url.trim(),
          title: title.trim(),
          archive_images: archiveImages,
          replace_paper_id: replacePaperId,
          prefer_html_only: Boolean(isArxivUrl && preferHtmlOnly),
        }),
      });
      setDuplicateMatches([]);
      if (onJobQueued) {
        onJobQueued(job);
      } else if (job.paper) {
        onImported(job.paper);
      } else {
        onClose();
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function submitUrl(event: React.FormEvent) {
    event.preventDefault();
    const cleaned = url.trim();
    if (!cleaned) return;
    setBusy(true);
    setError('');
    try {
      const check = await api<{
        duplicates: { id: string; title: string; filename: string; block_count?: number }[];
      }>(
        `/web/check-duplicate?url=${encodeURIComponent(cleaned)}&prefer_html_only=${
          isArxivUrl && preferHtmlOnly ? 'true' : 'false'
        }`,
      );
      if (check.duplicates && check.duplicates.length > 0) {
        setDuplicateMatches(check.duplicates);
        setBusy(false);
        return;
      }
    } catch (failure) {
      setError((failure as Error).message);
      setBusy(false);
      return;
    }
    await enqueueUrl(null);
  }

  async function submitContent(
    rawText: string,
    fmt: string,
    customTitle: string,
    sourceUrl: string,
  ) {
    if (!rawText.trim()) {
      setError('请先选择文件或粘贴文章正文内容。');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const material = await api<ImportedMaterial>('/web/import-content', {
        method: 'POST',
        body: JSON.stringify({
          content: rawText,
          format: fmt,
          title: customTitle.trim(),
          origin_url: sourceUrl.trim(),
        }),
      });
      onImported(material);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleFile(file: File) {
    const lower = file.name.toLowerCase();
    const matchedPlugin = plugins.find((item) =>
      item.extensions.some((ext) => lower.endsWith(ext)),
    );
    if (!matchedPlugin) {
      setError(`暂不支持该文件格式：${file.name}`);
      return;
    }
    if (!matchedPlugin.enabled) {
      setError(
        `格式插件「${matchedPlugin.name}」未启用，请先在右上角「设置 → 文档格式插件」中开启。`,
      );
      return;
    }
    if (matchedPlugin.is_binary) {
      setBusy(true);
      setError('');
      try {
        onImported(await uploadFormatFile(file, title));
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setBusy(false);
      }
      return;
    }
    const raw = await file.text();
    const fallbackTitle = title.trim() || file.name.replace(/\.[^.]+$/, '');
    await submitContent(raw, matchedPlugin.id, fallbackTitle, originUrl);
  }

  return (
    <LibraryDialog
      title="导入网页 / 多格式文档"
      busy={busy}
      onClose={onClose}
      className="web-import-dialog"
    >
      <SegmentedTabs
        items={[
          { id: 'url', label: 'URL 抓取归档' },
          { id: 'file', label: '本地文档文件' },
          { id: 'paste', label: '剪藏粘贴' },
        ]}
        value={mode}
        onChange={(nextMode) => {
          setMode(nextMode);
          setError('');
          if (nextMode !== 'url') setDuplicateMatches([]);
        }}
        variant="pills"
        aria-label="文档导入方式"
        withViewTransition={false}
      />

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {mode === 'url' && (
        <form className="web-import-form" onSubmit={(event) => void submitUrl(event)}>
          <label>
            文章网址（仅公网 HTTP/HTTPS）
            <input
              type="url"
              required
              placeholder="https://lilianweng.github.io/posts/..."
              value={url}
              disabled={busy}
              onChange={(event) => {
                setUrl(event.target.value);
                if (duplicateMatches.length) setDuplicateMatches([]);
              }}
            />
          </label>
          {duplicateMatches.length > 0 && (
            <div className="web-duplicate-prompt" role="alert">
              <strong>文献库中已有相同网址的文章：</strong>
              <p className="muted">
                《{duplicateMatches[0].title}》（{duplicateMatches[0].filename}
                {duplicateMatches[0].block_count
                  ? ` · ${duplicateMatches[0].block_count} 个语义块`
                  : ''}
                ）
              </p>
              <div className="web-duplicate-actions">
                <button
                  type="button"
                  className="button small primary"
                  disabled={busy}
                  onClick={() => void enqueueUrl(duplicateMatches[0].id)}
                >
                  覆盖更新原文章
                </button>
                <button
                  type="button"
                  className="button small"
                  disabled={busy}
                  onClick={() => void enqueueUrl(null)}
                >
                  保留两者并新增
                </button>
                <button
                  type="button"
                  className="button small"
                  disabled={busy}
                  onClick={() => setDuplicateMatches([])}
                >
                  取消
                </button>
              </div>
            </div>
          )}
          <label>
            自定义标题（留空则自动识别网页标题）
            <input
              type="text"
              placeholder="可选"
              value={title}
              disabled={busy}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <label className="web-import-checkbox">
            <input
              type="checkbox"
              checked={archiveImages}
              disabled={busy}
              onChange={(event) => setArchiveImages(event.target.checked)}
            />
            同时将正文配图归档到本机（离线可看，防外链失效）
          </label>
          {isArxivUrl && (
            <div className="web-import-arxiv-hint">
              <p>已识别 arXiv 链接：默认下载 PDF 并同步 HTML 图表与公式</p>
              <label className="web-import-checkbox">
                <input
                  type="checkbox"
                  checked={preferHtmlOnly}
                  disabled={busy}
                  onChange={(event) => setPreferHtmlOnly(event.target.checked)}
                />
                仅抓取 HTML 网页快照（不下载 PDF）
              </label>
            </div>
          )}
          <footer>
            <button type="submit" className="button primary" disabled={busy || !url.trim()}>
              {busy ? '正在提交后台抓取…' : '加入后台抓取队列'}
            </button>
          </footer>
        </form>
      )}

      {mode === 'file' && (
        <div className="web-import-form">
          {enabledPlugins.length === 0 ? (
            <p className="muted">
              当前未启用任何本地格式插件。请在顶部「设置 → 文档格式插件」中开启所需格式。
            </p>
          ) : (
            <>
              <label>
                自定义标题（可选）
                <input
                  type="text"
                  placeholder="留空则使用正文标题或文件名"
                  value={title}
                  disabled={busy}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </label>
              <label>
                原文链接（可选，仅作出处留档）
                <input
                  type="url"
                  placeholder="https://..."
                  value={originUrl}
                  disabled={busy}
                  onChange={(event) => setOriginUrl(event.target.value)}
                />
              </label>
              <input
                ref={fileRef}
                type="file"
                accept={enabledAccept}
                hidden
                disabled={busy}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  if (file) void handleFile(file);
                }}
              />
              <footer>
                <button
                  type="button"
                  className="button primary"
                  disabled={busy}
                  onClick={() => fileRef.current?.click()}
                >
                  {busy
                    ? '正在导入…'
                    : `选择文件（${enabledPlugins.map((item) => item.extensions[0]).join(' / ')}）`}
                </button>
              </footer>
            </>
          )}
        </div>
      )}

      {mode === 'paste' && (
        <form
          className="web-import-form"
          onSubmit={(event) => {
            event.preventDefault();
            void submitContent(content, format, title, originUrl);
          }}
        >
          {pasteablePlugins.length === 0 ? (
            <p className="muted">
              当前未启用任何可粘贴文本格式插件。请在顶部「设置 →
              文档格式插件」中开启文本类插件（二进制文档请使用「本地文档文件」标签页上传）。
            </p>
          ) : (
            <>
              <div className="web-import-row">
                <label>
                  内容格式
                  <select
                    value={activePastePlugin?.id || ''}
                    disabled={busy}
                    onChange={(event) => setFormat(event.target.value)}
                  >
                    {pasteablePlugins.map((plugin) => (
                      <option key={plugin.id} value={plugin.id}>
                        {plugin.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  原文链接（可选）
                  <input
                    type="url"
                    placeholder="https://..."
                    value={originUrl}
                    disabled={busy}
                    onChange={(event) => setOriginUrl(event.target.value)}
                  />
                </label>
              </div>
              <label>
                文档标题（可选）
                <input
                  type="text"
                  placeholder="留空则自动识别"
                  value={title}
                  disabled={busy}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </label>
              <label>
                粘贴正文内容
                <textarea
                  rows={8}
                  required
                  placeholder={activePastePlugin?.paste_placeholder || '粘贴文档正文内容…'}
                  value={content}
                  disabled={busy}
                  onChange={(event) => setContent(event.target.value)}
                />
              </label>
              <footer>
                <button type="submit" className="button primary" disabled={busy || !content.trim()}>
                  {busy ? '正在生成快照…' : '导入并开始研读'}
                </button>
              </footer>
            </>
          )}
        </form>
      )}
    </LibraryDialog>
  );
}
