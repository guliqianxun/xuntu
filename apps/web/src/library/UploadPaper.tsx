import { useRef, useState } from 'react';
import { api } from '../app/api';
import { uploadFormatFile, useFormatPlugins } from './useFormatPlugins';

type ImportedPaper = { id: string; doi?: string | null; arxiv_id?: string | null };

/** One lookup at a time: Crossref and arXiv turn away a burst of them. */
let metadataQueue: Promise<unknown> = Promise.resolve();

/**
 * Uploads a file. A PDF that carries a DOI or an arXiv id then has its title, authors and venue
 * filled in behind the scenes; one that cannot be looked up keeps what was read from the file.
 */
export async function uploadSingleLocalFile(
  file: File,
  onMetadata: () => void,
): Promise<ImportedPaper> {
  const lower = file.name.toLowerCase();
  const isPdf = lower.endsWith('.pdf') || file.type === 'application/pdf';
  if (!isPdf) return uploadFormatFile(file);
  const paper = await api<ImportedPaper>(
    `/papers/upload?filename=${encodeURIComponent(file.name)}&parse=false`,
    { method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: file },
  );
  if (paper.doi || paper.arxiv_id) {
    const url = `/papers/${encodeURIComponent(paper.id)}/metadata/extract?automatic=true`;
    metadataQueue = metadataQueue
      .then(() => api(url, { method: 'POST' }))
      .then(onMetadata)
      .catch(() => undefined);
  }
  return paper;
}

export function UploadPaper({
  onImported,
  onBatchImported,
  onMetadata,
}: {
  onImported: (paper: ImportedPaper) => void;
  /** An uploaded paper got its title and authors; the list is out of date. */
  onMetadata: () => void;
  onBatchImported?: (summary: {
    importedIds: string[];
    failed: { name: string; error: string }[];
  }) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState('');
  const [error, setError] = useState('');
  const { plugins, accept } = useFormatPlugins();

  const enabledBadges = plugins.filter((item) => item.enabled).map((item) => item.badge);
  const allFormatsText = ['PDF', ...enabledBadges].join(' / ');

  async function uploadFiles(files: File[]) {
    if (files.length === 0) return;
    setBusy(true);
    setError('');
    try {
      if (files.length === 1) {
        setProgress('正在导入文档…');
        const paper = await uploadSingleLocalFile(files[0], onMetadata);
        onImported(paper);
        return;
      }

      const importedIds: string[] = [];
      const failed: { name: string; error: string }[] = [];
      for (let idx = 0; idx < files.length; idx += 1) {
        const file = files[idx];
        setProgress(`正在导入 ${idx + 1} / ${files.length}…`);
        try {
          const paper = await uploadSingleLocalFile(file, onMetadata);
          importedIds.push(paper.id);
        } catch (failure) {
          failed.push({ name: file.name, error: (failure as Error).message });
        }
      }

      if (onBatchImported) {
        onBatchImported({ importedIds, failed });
      } else if (importedIds.length > 0) {
        onImported({ id: importedIds[0] });
      }
      if (failed.length > 0) {
        const preview = failed
          .slice(0, 2)
          .map((item) => `${item.name}（${item.error}）`)
          .join('；');
        setError(
          `部分文件导入失败（${failed.length}/${files.length}）：${preview}${
            failed.length > 2 ? '…' : ''
          }`,
        );
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      setProgress('');
      if (input.current) input.current.value = '';
    }
  }

  return (
    <div className="pdf-upload">
      <input
        ref={input}
        type="file"
        multiple
        accept={accept}
        aria-label="选择文档文件（可多选）"
        disabled={busy}
        hidden
        onChange={(event) => {
          const selectedFiles = event.target.files ? Array.from(event.target.files) : [];
          if (selectedFiles.length > 0) void uploadFiles(selectedFiles);
        }}
      />
      <button
        className="button primary"
        title={`支持多选；当前已启用格式：${allFormatsText}`}
        disabled={busy}
        onClick={() => input.current?.click()}
      >
        {busy ? progress || '正在导入文档…' : '上传文档'}
      </button>
      <span className="muted">
        支持多选 PDF 及已启用文档；批量混导链接/DOI 请点右侧「导入 ▾」。
      </span>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
