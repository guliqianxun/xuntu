import { useMemo, useRef, useState } from 'react';
import { api } from '../app/api';
import { Badge } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import { parseBatchInputText } from './batch-import';
import type { Organization } from './library-state';
import { uploadSingleLocalFile } from './UploadPaper';
import { useFormatPlugins } from './useFormatPlugins';
import type { WebImportJob } from './WebImportDialog';
import './batch-import.css';

type BatchImportApiResult = {
  queued: WebImportJob[];
  rejected: { input: string; error: string }[];
  skipped_duplicates: number;
};

type BatchSummaryReport = {
  uploadedCount: number;
  uploadedIds: string[];
  queuedCount: number;
  skippedDuplicates: number;
  collectionName: string | null;
  collectionId: string | null;
  failures: { label: string; error: string }[];
};

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function BatchImportDialog({
  organization,
  defaultCollectionId = null,
  onClose,
  onMetadata,
  onJobsQueued,
  onCompleted,
}: {
  organization: Organization | null;
  defaultCollectionId?: string | null;
  onClose: () => void;
  /** An uploaded paper got its title and authors. */
  onMetadata: () => void;
  onJobsQueued: (jobs: WebImportJob[]) => void;
  onCompleted: (summary: BatchSummaryReport) => void;
}) {
  const { plugins, accept } = useFormatPlugins();
  const enabledBadges = plugins.filter((item) => item.enabled).map((item) => item.badge);
  const formatsHint = ['PDF', ...enabledBadges].join(' / ');

  const localCollections = useMemo(
    () => (organization?.collections ?? []).filter((item) => item.source === 'local'),
    [organization],
  );
  const initialCollectionId = useMemo(() => {
    if (defaultCollectionId && localCollections.some((c) => c.id === defaultCollectionId)) {
      return defaultCollectionId;
    }
    return '';
  }, [defaultCollectionId, localCollections]);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [linksText, setLinksText] = useState('');
  const [selectedCollectionId, setSelectedCollectionId] = useState(initialCollectionId);
  const [newCollectionName, setNewCollectionName] = useState('');
  const [archiveImages, setArchiveImages] = useState(true);
  const [busy, setBusy] = useState(false);
  const [progressText, setProgressText] = useState('');
  const [error, setError] = useState('');
  const [report, setReport] = useState<BatchSummaryReport | null>(null);

  const parsed = useMemo(() => parseBatchInputText(linksText), [linksText]);
  const totalReadyCount = files.length + parsed.valid.length;

  function addFiles(incoming: FileList | File[]) {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
      const next = [...prev];
      for (const file of list) {
        const key = `${file.name}:${file.size}:${file.lastModified}`;
        if (!seen.has(key)) {
          seen.add(key);
          next.push(file);
        }
      }
      return next;
    });
    setError('');
    setReport(null);
  }

  function removeFile(index: number) {
    setFiles((prev) => prev.filter((_, idx) => idx !== index));
  }

  async function resolveTargetCollection(): Promise<{ id: string | null; name: string | null }> {
    const trimmedNew = newCollectionName.trim();
    if (!trimmedNew) {
      if (!selectedCollectionId) return { id: null, name: null };
      const existing = localCollections.find((item) => item.id === selectedCollectionId);
      return { id: selectedCollectionId, name: existing?.name ?? null };
    }

    setProgressText(`正在准备分类「${trimmedNew}」…`);
    const freshOrg = await api<Organization>('/organization');
    const existingTop = freshOrg.collections.find(
      (item) =>
        item.source === 'local' &&
        !item.parent_id &&
        item.name.trim().toLowerCase() === trimmedNew.toLowerCase(),
    );
    if (existingTop) {
      return { id: existingTop.id, name: existingTop.name };
    }
    const createdOrg = await api<Organization>('/collections', {
      method: 'POST',
      body: JSON.stringify({
        base_version: freshOrg.version,
        name: trimmedNew,
        parent_id: null,
      }),
    });
    const created = createdOrg.collections.find(
      (item) =>
        item.source === 'local' &&
        !item.parent_id &&
        item.name.trim().toLowerCase() === trimmedNew.toLowerCase(),
    );
    return { id: created?.id ?? null, name: created?.name ?? trimmedNew };
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (totalReadyCount === 0) {
      setError('请先选择本地文档，或粘贴至少一条有效的链接 / DOI / arXiv 编号。');
      return;
    }
    if (parsed.valid.length > 50) {
      setError('单次最多提交 50 条链接 / DOI，请分批导入。');
      return;
    }

    setBusy(true);
    setError('');
    setReport(null);

    const failures: { label: string; error: string }[] = [];
    const uploadedIds: string[] = [];
    let queuedJobs: WebImportJob[] = [];
    let skippedDuplicates = parsed.duplicateCount;

    try {
      const targetCol = await resolveTargetCollection();

      // 1. Upload local PDFs / supported documents sequentially.
      for (let idx = 0; idx < files.length; idx += 1) {
        const file = files[idx];
        setProgressText(`正在导入本地文件 ${idx + 1} / ${files.length}：${file.name}`);
        try {
          const imported = await uploadSingleLocalFile(file, onMetadata);
          uploadedIds.push(imported.id);
        } catch (failure) {
          failures.push({ label: file.name, error: (failure as Error).message });
        }
      }

      // 2. File uploaded papers into target local collection (if selected/created).
      if (targetCol.id && uploadedIds.length > 0) {
        setProgressText(`正在将 ${uploadedIds.length} 篇本地文档归入「${targetCol.name}」…`);
        try {
          const freshOrg = await api<Organization>('/organization');
          await api('/organization/batch-memberships', {
            method: 'POST',
            body: JSON.stringify({
              base_version: freshOrg.version,
              paper_ids: uploadedIds,
              collection_ids: [targetCol.id],
              mode: 'add',
            }),
          });
        } catch (failure) {
          failures.push({
            label: `归入分类「${targetCol.name}」`,
            error: (failure as Error).message,
          });
        }
      }

      // 3. Submit valid links / DOIs / arXiv IDs to the async backend batch endpoint.
      if (parsed.valid.length > 0) {
        setProgressText(`正在提交 ${parsed.valid.length} 条链接 / DOI 后台抓取任务…`);
        const res = await api<BatchImportApiResult>('/web/import-batch', {
          method: 'POST',
          body: JSON.stringify({
            items: parsed.valid.map((item) => item.normalized),
            collection_id: targetCol.id,
            archive_images: archiveImages,
          }),
        });
        queuedJobs = res.queued || [];
        skippedDuplicates += res.skipped_duplicates || 0;
        for (const rej of res.rejected || []) {
          failures.push({ label: rej.input, error: rej.error });
        }
        if (queuedJobs.length > 0) {
          onJobsQueued(queuedJobs);
        }
      }

      for (const bad of parsed.invalid) {
        failures.push({ label: bad.raw, error: bad.error || '无法识别' });
      }

      const summary: BatchSummaryReport = {
        uploadedCount: uploadedIds.length,
        uploadedIds,
        queuedCount: queuedJobs.length,
        skippedDuplicates,
        collectionName: targetCol.name,
        collectionId: targetCol.id,
        failures,
      };
      onCompleted(summary);

      if (failures.length === 0) {
        onClose();
      } else {
        setReport(summary);
        setFiles([]);
        setLinksText('');
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      setProgressText('');
    }
  }

  return (
    <LibraryDialog
      title="批量导入（PDF + 链接 / DOI）"
      busy={busy}
      onClose={onClose}
      className="batch-import-dialog"
    >
      <p className="muted batch-import-lead">
        适合开题或专题整理：一次拖入一批本地 PDF，同时粘贴链接、DOI 或 arXiv
        编号，可选自动归入同一分类。找不到开放 PDF 的 DOI 会先存为题录，后续随时点「补齐
        PDF」绑定本地原文。
      </p>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {report ? (
        <div className="batch-import-report" role="status">
          <p>
            已完成：本地入库 <strong>{report.uploadedCount}</strong> 篇 · 已入队抓取{' '}
            <strong>{report.queuedCount}</strong> 条
            {report.collectionName ? ` · 目标分类「${report.collectionName}」` : ''}
            {report.skippedDuplicates > 0 ? ` · 去重 ${report.skippedDuplicates} 条` : ''}
          </p>
          {report.failures.length > 0 && (
            <div className="batch-import-failures">
              <strong>以下 {report.failures.length} 项未导入：</strong>
              <ul>
                {report.failures.map((item, idx) => (
                  <li key={`${item.label}-${idx}`}>
                    <code>{item.label}</code> — {item.error}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="batch-import-footer">
            <button type="button" className="button primary" onClick={onClose}>
              完成并返回文献库
            </button>
          </div>
        </div>
      ) : (
        <form className="batch-import-form" onSubmit={(event) => void handleSubmit(event)}>
          <section className="batch-import-section">
            <div className="batch-import-section-head">
              <strong>1. 本地文件（可多选或拖拽）</strong>
              <small className="muted">支持 {formatsHint}</small>
            </div>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={accept}
              hidden
              disabled={busy}
              onChange={(event) => {
                if (event.target.files) addFiles(event.target.files);
                event.target.value = '';
              }}
            />
            <div
              className={`batch-import-dropzone${dragActive ? ' is-drag-active' : ''}`}
              onDragOver={(event) => {
                event.preventDefault();
                if (!busy) setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={(event) => {
                event.preventDefault();
                setDragActive(false);
                if (!busy && event.dataTransfer.files?.length) {
                  addFiles(event.dataTransfer.files);
                }
              }}
            >
              <button
                type="button"
                className="button small"
                disabled={busy}
                onClick={() => fileInputRef.current?.click()}
              >
                选择多个本地文件
              </button>
              <span className="muted">
                {files.length > 0
                  ? `已选 ${files.length} 个文件`
                  : '或将一批 PDF / 文档直接拖到这里'}
              </span>
              {files.length > 0 && (
                <button
                  type="button"
                  className="text-button"
                  disabled={busy}
                  onClick={() => setFiles([])}
                >
                  清空
                </button>
              )}
            </div>
            {files.length > 0 && (
              <ul className="batch-import-file-list">
                {files.map((file, idx) => (
                  <li key={`${file.name}-${file.size}-${idx}`}>
                    <span className="batch-import-file-name" title={file.name}>
                      {file.name}
                    </span>
                    <small className="muted">{formatFileSize(file.size)}</small>
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      aria-label={`移除 ${file.name}`}
                      onClick={() => removeFile(idx)}
                    >
                      移除
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="batch-import-section">
            <div className="batch-import-section-head">
              <strong>2. 链接 / DOI / arXiv 清单（每行一条）</strong>
              <small className="muted">自动去重与识别，单次最多 50 条</small>
            </div>
            <textarea
              rows={6}
              disabled={busy}
              value={linksText}
              onChange={(event) => {
                setLinksText(event.target.value);
                if (error) setError('');
              }}
              placeholder={[
                '10.1038/s41586-023-06185-3',
                'https://doi.org/10.1175/WAF-D-22-0123.1',
                'arXiv:2307.09288',
                'https://arxiv.org/abs/2405.12345',
                'https://lilianweng.github.io/posts/2023-06-23-agent/',
              ].join('\n')}
            />
            {(parsed.valid.length > 0 ||
              parsed.invalid.length > 0 ||
              parsed.duplicateCount > 0) && (
              <div className="batch-import-parse-bar">
                {parsed.valid.length > 0 && (
                  <Badge tone="ok">
                    已识别 {parsed.valid.length} 条（
                    {[
                      parsed.counts.doi ? `DOI ${parsed.counts.doi}` : '',
                      parsed.counts.arxiv ? `arXiv ${parsed.counts.arxiv}` : '',
                      parsed.counts.pdf_url ? `PDF 链接 ${parsed.counts.pdf_url}` : '',
                      parsed.counts.url ? `网页 ${parsed.counts.url}` : '',
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                    ）
                  </Badge>
                )}
                {parsed.duplicateCount > 0 && (
                  <small className="muted">已自动去重 {parsed.duplicateCount} 条</small>
                )}
                {parsed.invalid.length > 0 && (
                  <Badge tone="warn">无法识别 {parsed.invalid.length} 行（将跳过）</Badge>
                )}
              </div>
            )}
            {parsed.invalid.length > 0 && (
              <details className="batch-import-invalid-details">
                <summary>查看无法识别的 {parsed.invalid.length} 行</summary>
                <ul>
                  {parsed.invalid.map((item, idx) => (
                    <li key={`${item.raw}-${idx}`}>
                      <code>{item.raw}</code>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </section>

          <section className="batch-import-section">
            <div className="batch-import-section-head">
              <strong>3. 归入「我的分类」（可选）</strong>
              <small className="muted">本批本地文件与后台抓取完成后都会自动归入</small>
            </div>
            <div className="batch-import-collection-row">
              <select
                aria-label="选择已有分类"
                disabled={busy || Boolean(newCollectionName.trim())}
                value={selectedCollectionId}
                onChange={(event) => setSelectedCollectionId(event.target.value)}
              >
                <option value="">不指定分类</option>
                {localCollections.map((col) => (
                  <option key={col.id} value={col.id}>
                    {col.name}
                  </option>
                ))}
              </select>
              <input
                type="text"
                aria-label="或新建分类名称"
                placeholder="或输入新分类名（如：开题文献）"
                maxLength={80}
                disabled={busy}
                value={newCollectionName}
                onChange={(event) => setNewCollectionName(event.target.value)}
              />
            </div>
            <label className="batch-import-checkbox">
              <input
                type="checkbox"
                checked={archiveImages}
                disabled={busy}
                onChange={(event) => setArchiveImages(event.target.checked)}
              />
              <span>网页快照同时归档配图到本地</span>
            </label>
          </section>

          {busy && progressText && (
            <p className="muted batch-import-progress" role="status">
              {progressText}
            </p>
          )}

          <div className="batch-import-footer">
            <button type="button" className="button" disabled={busy} onClick={onClose}>
              取消
            </button>
            <button
              type="submit"
              className="button primary"
              disabled={busy || totalReadyCount === 0}
            >
              {busy
                ? '正在导入…'
                : totalReadyCount > 0
                  ? `开始批量导入（${totalReadyCount} 项）`
                  : '开始批量导入'}
            </button>
          </div>
        </form>
      )}
    </LibraryDialog>
  );
}
