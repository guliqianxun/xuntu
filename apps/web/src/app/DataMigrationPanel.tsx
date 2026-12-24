import { useCallback, useEffect, useRef, useState } from 'react';
import { Badge, ChoiceCardGroup, SurfaceCard, type ChoiceCardOption } from '../ui';
import { CarryPanel } from './CarryPanel';
import { ImportedSettings, type PendingSettings } from './ImportedSettings';
import { PeerSyncPanel } from './PeerSyncPanel';
import { OPEN_SETTINGS_EVENT, type SettingsSection } from './ServerSettings';
import { api, ApiError } from './api';
import { DATA_MIGRATION_EVENT, emitRssChanged, type RuleConflict } from './library-contract';
import { useRuleConflictsView } from './rule-conflicts';
import {
  getCachedMigrationStatus,
  setCachedMigrationStatus,
  type MigrationConflict,
  type MigrationStatus,
  type MissingPdfItem,
} from './runtime-cache';

export type { MigrationStatus, MissingPdfItem };

export type ExportScope = 'metadata' | 'files' | 'full';

export type MigrationImportResult = {
  schema: string;
  scope: ExportScope;
  papers_added: number;
  papers_updated: number;
  collections_added: number;
  highlights_merged: number;
  guides_merged: number;
  agent_sessions_added: number;
  /** Rows the custom-field merge inserted, updated or deleted (groups, fields, values, rules). */
  custom_fields_updated: number;
  pdfs_restored: number;
  pdfs_already_present: number;
  web_assets_restored: number;
  artifacts_restored: number;
  settings_applied: boolean;
  settings_pending: PendingSettings | null;
  missing_pdf_count: number;
  conflict_count: number;
  /** Rule tables kept here because theirs differ: to keep or swap (RuleConflicts). */
  rule_conflicts: RuleConflict[];
  rules_version: number;
  warnings: string[];
};

export type LibraryRelinkResult = {
  scanned_files: number;
  hashed_files: number;
  matched_count: number;
  restored_ids: string[];
  still_missing_count: number;
  warnings: string[];
};

/** What a missing-PDF pane shows of a library paper (a LibraryPaper fits). */
type MissingPdfPaper = {
  id: string;
  title: string;
  filename: string;
  sha256: string;
  page_count: number;
};

export type AttachPdfResult = {
  status: 'restored' | 'already_present' | 'unmatched';
  paper?: MissingPdfPaper;
  sha256?: string;
  paper_id?: string;
};

export async function attachMissingPdfFile(file: File, paperId?: string): Promise<AttachPdfResult> {
  const params = new URLSearchParams({ filename: file.name || 'paper.pdf' });
  if (paperId) params.set('paper_id', paperId);
  return api<AttachPdfResult>(`/migration/attach-pdf?${params.toString()}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/pdf' },
    body: file,
  });
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function parseContentDispositionFilename(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const utfMatch = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (utfMatch?.[1]) {
    try {
      return decodeURIComponent(utfMatch[1].trim());
    } catch {
      // Fallback below if malformed percent sequence.
    }
  }
  const plainMatch = header.match(/filename="?([^";]+)"?/i);
  return plainMatch?.[1]?.trim() || fallback;
}

function notifyLibraryMigrated() {
  window.dispatchEvent(new CustomEvent(DATA_MIGRATION_EVENT));
  emitRssChanged();
}

export function DataMigrationPanel({
  onNavigateSection,
  onClose,
}: {
  onNavigateSection?: (section: SettingsSection) => void;
  onClose?: () => void;
}) {
  const RuleConflicts = useRuleConflictsView();
  const [status, setStatus] = useState<MigrationStatus | null>(() => getCachedMigrationStatus());
  const [loadingStatus, setLoadingStatus] = useState(() => !getCachedMigrationStatus());
  const [busyAction, setBusyAction] = useState<
    null | 'export' | 'carry' | 'sync' | 'import' | 'relink-library' | 'attach-files'
  >(null);
  const [progressText, setProgressText] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [exportScope, setExportScope] = useState<ExportScope>('metadata');
  const [exportParseArtifacts, setExportParseArtifacts] = useState(true);
  const [exportAgent, setExportAgent] = useState(true);
  const [exportSettings, setExportSettings] = useState(true);

  const [importAgent, setImportAgent] = useState(true);
  const [importSettings, setImportSettings] = useState(false);
  const [importResult, setImportResult] = useState<MigrationImportResult | null>(null);
  const [relinkResult, setRelinkResult] = useState<LibraryRelinkResult | null>(null);

  const importFileRef = useRef<HTMLInputElement>(null);
  const multiPdfRef = useRef<HTMLInputElement>(null);
  const folderPdfRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const input = folderPdfRef.current;
    if (!input) return;
    input.setAttribute('webkitdirectory', '');
    input.setAttribute('directory', '');
  }, []);

  const refreshStatus = useCallback(async () => {
    if (!getCachedMigrationStatus()) {
      setLoadingStatus(true);
    }
    try {
      const next = await api<MigrationStatus>('/migration/status');
      setCachedMigrationStatus(next);
      setStatus(next);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setLoadingStatus(false);
    }
  }, []);

  useEffect(() => {
    void refreshStatus();
  }, [refreshStatus]);

  const runExport = () =>
    downloadBundle(
      'export',
      new URLSearchParams({
        scope: exportScope,
        include_parse_artifacts: String(exportParseArtifacts),
        include_agent: String(exportAgent),
        include_settings: String(exportSettings),
      }),
    );

  async function dismissConflict(conflict: MigrationConflict) {
    setError('');
    try {
      await api(`/migration/conflicts/${conflict.paper_id}/${conflict.name}`, {
        method: 'DELETE',
      });
      await refreshStatus();
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function downloadBundle(action: 'export' | 'carry', params: URLSearchParams) {
    setBusyAction(action);
    setError('');
    setNotice('');
    try {
      const response = await fetch(`/api/migration/export?${params.toString()}`);
      if (!response.ok) {
        const body = await response
          .json()
          .catch(() => ({ detail: `导出失败 (${response.status})` }));
        throw new ApiError(response.status, body.detail);
      }
      const blob = await response.blob();
      const filename = parseContentDispositionFilename(
        response.headers.get('Content-Disposition'),
        `xuntu-${params.get('scope')}.zip`,
      );
      const url = URL.createObjectURL(blob);
      try {
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.append(link);
        link.click();
        link.remove();
      } finally {
        URL.revokeObjectURL(url);
      }
      setNotice(`已导出迁移包：${filename}（${formatBytes(blob.size)}）`);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function runImportZip(file: File) {
    setBusyAction('import');
    setError('');
    setNotice('');
    setImportResult(null);
    try {
      const params = new URLSearchParams({
        include_agent: String(importAgent),
        include_settings: String(importSettings),
      });
      const result = await api<MigrationImportResult>(`/migration/import?${params.toString()}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
      });
      setImportResult(result);
      const parts: string[] = [];
      if (result.papers_added) parts.push(`新增文献 ${result.papers_added} 篇`);
      if (result.papers_updated) parts.push(`更新文献 ${result.papers_updated} 篇`);
      if (result.collections_added) parts.push(`合并分类 ${result.collections_added} 个`);
      if (result.highlights_merged) parts.push(`合并标注 ${result.highlights_merged} 条`);
      if (result.guides_merged) parts.push(`合并研读指南 ${result.guides_merged} 份`);
      if (result.custom_fields_updated)
        parts.push(`合并字段数据 ${result.custom_fields_updated} 条`);
      if (result.pdfs_restored) parts.push(`恢复 PDF ${result.pdfs_restored} 份`);
      if (result.web_assets_restored) parts.push(`恢复网页图片 ${result.web_assets_restored} 张`);
      if (result.artifacts_restored)
        parts.push(`恢复解析/笔记附件 ${result.artifacts_restored} 个`);
      if (result.conflict_count)
        parts.push(`两边都改过 ${result.conflict_count} 份（较早的那份也留着）`);
      setNotice(
        parts.length > 0
          ? `迁移包导入完成：${parts.join('，')}。`
          : '迁移包已核验合并（本地内容均已是最新，未产生重复写入）。',
      );
      notifyLibraryMigrated();
      await refreshStatus();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusyAction(null);
      if (importFileRef.current) importFileRef.current.value = '';
    }
  }

  async function runAttachCandidateFiles(fileList: FileList | null, filterByMissingSize: boolean) {
    if (!fileList || fileList.length === 0) return;
    const allPdfs = Array.from(fileList).filter(
      (file) => file.name.toLowerCase().endsWith('.pdf') || file.type === 'application/pdf',
    );
    if (allPdfs.length === 0) {
      setError('所选文件或目录中没有找到 .pdf 文件');
      return;
    }

    const missing = status?.missing_papers || [];
    const knownSizes = new Set(missing.filter((item) => item.bytes > 0).map((item) => item.bytes));
    const canPreFilter =
      filterByMissingSize && missing.length > 0 && missing.every((item) => item.bytes > 0);
    const candidates = canPreFilter ? allPdfs.filter((file) => knownSizes.has(file.size)) : allPdfs;

    if (candidates.length === 0) {
      setNotice(`已扫描 ${allPdfs.length} 个 PDF 文件，没有文件大小与缺失文献匹配的候选项。`);
      if (multiPdfRef.current) multiPdfRef.current.value = '';
      if (folderPdfRef.current) folderPdfRef.current.value = '';
      return;
    }

    setBusyAction('attach-files');
    setError('');
    setNotice('');
    setRelinkResult(null);
    let restoredCount = 0;
    let alreadyCount = 0;
    let unmatchedCount = 0;
    const failures: string[] = [];

    try {
      for (let idx = 0; idx < candidates.length; idx += 1) {
        const candidate = candidates[idx];
        setProgressText(
          `正在按 SHA-256 核验并匹配 (${idx + 1}/${candidates.length})：${candidate.name}`,
        );
        try {
          const res = await attachMissingPdfFile(candidate);
          if (res.status === 'restored') restoredCount += 1;
          else if (res.status === 'already_present') alreadyCount += 1;
          else unmatchedCount += 1;
        } catch (failure) {
          failures.push(`${candidate.name}: ${(failure as Error).message}`);
        }
      }
      const summaryParts: string[] = [];
      if (restoredCount > 0) summaryParts.push(`成功补齐 ${restoredCount} 篇 PDF`);
      if (alreadyCount > 0) summaryParts.push(`已存在 ${alreadyCount} 篇`);
      if (unmatchedCount > 0) summaryParts.push(`未命中当前缺失文献 ${unmatchedCount} 个`);
      if (canPreFilter && allPdfs.length > candidates.length) {
        summaryParts.push(`已跳过体积不匹配的 ${allPdfs.length - candidates.length} 个文件`);
      }
      setNotice(summaryParts.join(' · ') || '已完成 PDF 匹配检查');
      if (failures.length > 0) {
        setError(`部分 PDF 未能读取：${failures.slice(0, 3).join('；')}`);
      }
      if (restoredCount > 0 || alreadyCount > 0) {
        notifyLibraryMigrated();
      }
      await refreshStatus();
    } finally {
      setProgressText('');
      setBusyAction(null);
      if (multiPdfRef.current) multiPdfRef.current.value = '';
      if (folderPdfRef.current) folderPdfRef.current.value = '';
    }
  }

  async function runRelinkLibrary() {
    setBusyAction('relink-library');
    setError('');
    setNotice('');
    setRelinkResult(null);
    try {
      const result = await api<LibraryRelinkResult>('/migration/relink-library', {
        method: 'POST',
      });
      setRelinkResult(result);
      setNotice(
        result.matched_count > 0
          ? `已从服务器文献库匹配并恢复 ${result.matched_count} 篇缺失 PDF（扫描 ${result.scanned_files} 个文件）。`
          : `已扫描服务器文献库 ${result.scanned_files} 个 PDF，未发现与缺失摘要匹配的文件。`,
      );
      if (result.matched_count > 0) {
        notifyLibraryMigrated();
      }
      await refreshStatus();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  const busy = busyAction !== null;
  const exportScopeOptions: readonly ChoiceCardOption<ExportScope>[] = [
    {
      value: 'metadata',
      label: `仅元数据与笔记 (${status ? formatBytes(status.estimated_metadata_bytes) : '—'})`,
      description: '分类、标注、指南与快照，不含 PDF 原件',
      recommended: true,
    },
    {
      value: 'files',
      label: `仅 PDF 与媒体 (${status ? formatBytes(status.estimated_files_bytes) : '—'})`,
      description: '原始 PDF 与网页归档图片',
    },
    {
      value: 'full',
      label: `完整迁移包 (${status ? formatBytes(status.estimated_full_bytes) : '—'})`,
      description: '元数据与 PDF 原文一次打包',
    },
  ];

  return (
    <>
      <div className="app-dialog-body migration-panel">
        <section className="migration-summary-strip" aria-label="当前工作区数据概览">
          <div className="migration-stat">
            <span>文献条目</span>
            <strong>{status ? `${status.paper_count} 篇` : '…'}</strong>
            {status && (
              <small>
                PDF {status.pdf_count} · 网页 {status.web_count}
              </small>
            )}
          </div>
          <div className="migration-stat">
            <span>分类与笔记</span>
            <strong>
              {status ? `${status.collections_count} / ${status.highlights_count}` : '…'}
            </strong>
            {status && (
              <small>
                指南 {status.guides_count} · 助手对话 {status.agent_sessions_count}
              </small>
            )}
          </div>
          <div className="migration-stat">
            <span>元数据包</span>
            <strong>{status ? formatBytes(status.estimated_metadata_bytes) : '…'}</strong>
            <small>不含原始 PDF</small>
          </div>
          <div className="migration-stat">
            <span>PDF 与媒体</span>
            <strong>{status ? formatBytes(status.estimated_files_bytes) : '…'}</strong>
            {status && (
              <small className={status.missing_pdf_count > 0 ? 'is-warn' : undefined}>
                {status.missing_pdf_count > 0
                  ? `待补齐 ${status.missing_pdf_count} 篇`
                  : `完整 ${status.present_pdf_count}/${status.pdf_count}`}
              </small>
            )}
          </div>
        </section>

        <CarryPanel
          busy={busy}
          exporting={busyAction === 'carry'}
          formatBytes={formatBytes}
          onExport={(params) => void downloadBundle('carry', params)}
        />

        <PeerSyncPanel
          busy={busy}
          formatBytes={formatBytes}
          onBusy={(next) => setBusyAction(next ? 'sync' : null)}
          onSynced={() => {
            notifyLibraryMigrated();
            void refreshStatus();
          }}
        />

        <SurfaceCard as="section" padding="md" className="migration-card">
          <div className="migration-card-head">
            <h3>导出迁移包</h3>
          </div>

          <ChoiceCardGroup
            ariaLabel="选择导出范围"
            variant="detailed"
            columns={3}
            disabled={busy}
            options={exportScopeOptions}
            value={exportScope}
            onChange={setExportScope}
          />

          {exportScope !== 'files' && (
            <div className="migration-checks">
              <label>
                <input
                  type="checkbox"
                  checked={exportParseArtifacts}
                  disabled={busy}
                  onChange={(event) => setExportParseArtifacts(event.target.checked)}
                />
                <span>包含 PDF 解析缓存</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={exportAgent}
                  disabled={busy}
                  onChange={(event) => setExportAgent(event.target.checked)}
                />
                <span>包含「寻之」历史会话</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={exportSettings}
                  disabled={busy}
                  onChange={(event) => setExportSettings(event.target.checked)}
                />
                <span>包含模型池与解析配置</span>
              </label>
            </div>
          )}

          <div className="migration-card-actions">
            <Badge tone="ok" size="sm">
              不导出明文 API 密钥
            </Badge>
            <button
              type="button"
              className="button primary"
              disabled={busy || loadingStatus}
              onClick={() => void runExport()}
            >
              {busyAction === 'export' ? '正在打包导出…' : '导出迁移包 (.zip)'}
            </button>
          </div>
        </SurfaceCard>

        <SurfaceCard as="section" padding="md" className="migration-card">
          <div className="migration-card-head">
            <h3>导入迁移包</h3>
          </div>

          <div className="migration-checks">
            <label>
              <input
                type="checkbox"
                checked={importAgent}
                disabled={busy}
                onChange={(event) => setImportAgent(event.target.checked)}
              />
              <span>合并「寻之」会话记录</span>
            </label>
            <label>
              <input
                type="checkbox"
                checked={importSettings}
                disabled={busy}
                onChange={(event) => setImportSettings(event.target.checked)}
              />
              <span>同步导入模型与解析配置</span>
            </label>
          </div>

          <input
            ref={importFileRef}
            type="file"
            accept=".zip,application/zip"
            hidden
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void runImportZip(file);
            }}
          />
          <div className="migration-card-actions">
            <span className="muted">最大 2 GB（.zip）</span>
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => importFileRef.current?.click()}
            >
              {busyAction === 'import' ? '正在校验并导入…' : '选择 .zip 迁移包导入'}
            </button>
          </div>

          {importResult && (
            <div className="migration-result-box">
              <strong>导入完成（{importResult.scope}）</strong>
              <p>
                新增 {importResult.papers_added} · 更新 {importResult.papers_updated} · 分类{' '}
                {importResult.collections_added} · 标注 {importResult.highlights_merged} · 指南{' '}
                {importResult.guides_merged} · 字段 {importResult.custom_fields_updated} · 恢复 PDF{' '}
                {importResult.pdfs_restored} · 网页图片 {importResult.web_assets_restored}
                {importResult.missing_pdf_count > 0
                  ? ` · 待补齐 ${importResult.missing_pdf_count} 篇`
                  : ''}
              </p>
              {importResult.warnings.length > 0 && (
                <ul>
                  {importResult.warnings.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {importResult?.settings_pending && (
            <ImportedSettings
              pending={importResult.settings_pending}
              onNavigateSection={onNavigateSection}
            />
          )}
          {importResult && (
            <RuleConflicts
              conflicts={importResult.rule_conflicts}
              version={importResult.rules_version}
              onTaken={notifyLibraryMigrated}
            />
          )}

          {!!status?.conflicts?.length && (
            <div className="migration-result-box">
              <strong>两边都改过</strong>
              <p>已用较晚的那份，另一份留在这里。指南可以下载后在文档的「导入记录」里换回来。</p>
              <ul className="migration-conflicts">
                {status.conflicts.map((conflict) => (
                  <li key={`${conflict.paper_id}/${conflict.name}`}>
                    <span title={conflict.title}>
                      {conflict.kind === 'guide' ? '指南' : '自由笔记'} · {conflict.title}
                    </span>
                    <a
                      className="text-button"
                      href={`/api/migration/conflicts/${conflict.paper_id}/${conflict.name}`}
                      download
                    >
                      下载另一份
                    </a>
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      onClick={() => void dismissConflict(conflict)}
                    >
                      不要了
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </SurfaceCard>

        <SurfaceCard
          as="section"
          padding="md"
          className={`migration-card ${
            status && status.missing_pdf_count > 0 ? 'is-attention' : ''
          }`}
        >
          <div className="migration-card-head">
            <h3>
              PDF 源文件补齐
              {status && status.missing_pdf_count > 0 && (
                <Badge tone="warn">待补齐 {status.missing_pdf_count} 篇</Badge>
              )}
            </h3>
          </div>

          {status && status.missing_pdf_count > 0 ? (
            <ul className="migration-missing-list">
              {status.missing_papers.slice(0, 20).map((item) => (
                <li key={item.id}>
                  <div>
                    <strong title={item.title}>{item.title}</strong>
                    <small>
                      {item.filename} · {formatBytes(item.bytes)} · sha256:
                      {item.sha256.slice(0, 12)}
                    </small>
                  </div>
                  <Badge tone="warn">待补齐</Badge>
                </li>
              ))}
              {status.missing_pdf_count > 20 && (
                <li className="migration-more-note">
                  其余 {status.missing_pdf_count - 20} 篇缺失文献也将一并参与匹配…
                </li>
              )}
            </ul>
          ) : (
            <p className="migration-all-linked">所有 PDF 源文件已完整关联。</p>
          )}

          <input
            ref={multiPdfRef}
            type="file"
            accept=".pdf,application/pdf"
            multiple
            hidden
            onChange={(event) => void runAttachCandidateFiles(event.target.files, false)}
          />
          <input
            ref={folderPdfRef}
            type="file"
            multiple
            hidden
            onChange={(event) => void runAttachCandidateFiles(event.target.files, true)}
          />

          <div className="migration-relink-actions">
            <button
              type="button"
              className="button small"
              disabled={busy}
              onClick={() => multiPdfRef.current?.click()}
            >
              选择多个 PDF
            </button>
            <button
              type="button"
              className="button small"
              disabled={busy}
              onClick={() => folderPdfRef.current?.click()}
            >
              扫描本地文件夹
            </button>
            <button
              type="button"
              className="button small"
              disabled={busy || !status?.library_path_configured}
              title={
                status?.library_path_configured
                  ? '扫描服务器已配置的文献库并自动匹配 SHA-256'
                  : '请先在「存储路径」设置服务器文献库'
              }
              onClick={() => void runRelinkLibrary()}
            >
              {busyAction === 'relink-library' ? '匹配中…' : '扫描服务器文献库'}
            </button>
            {status && !status.library_path_configured && onNavigateSection && (
              <button
                type="button"
                className="text-button"
                onClick={() => onNavigateSection('paths')}
              >
                配置路径 →
              </button>
            )}
          </div>

          {progressText && (
            <p className="muted" role="status">
              {progressText}
            </p>
          )}
          {relinkResult && relinkResult.warnings.length > 0 && (
            <div className="migration-result-box">
              <ul>
                {relinkResult.warnings.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            </div>
          )}
        </SurfaceCard>

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="server-settings-notice" role="status">
            {notice}
          </p>
        )}
      </div>
      <footer className="app-dialog-footer">
        <div>SHA-256 内容指纹校验</div>
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() => void refreshStatus()}
        >
          刷新统计
        </button>
        {onClose && (
          <button type="button" className="button" disabled={busy} onClick={onClose}>
            关闭
          </button>
        )}
      </footer>
    </>
  );
}

export function MissingPdfRecoveryPane({
  paper,
  onRestored,
}: {
  paper: MissingPdfPaper;
  onRestored: () => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function handleFile(file: File) {
    setBusy(true);
    setError('');
    try {
      await attachMissingPdfFile(file, paper.id);
      onRestored();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = '';
    }
  }

  return (
    <section className="missing-pdf-workspace" aria-label="PDF 原文待补齐">
      <div className="missing-pdf-card">
        <Badge tone="warn">等待关联 PDF 原文</Badge>
        <h2>{paper.title}</h2>
        <dl className="missing-pdf-meta">
          <div>
            <dt>原文件名</dt>
            <dd>{paper.filename}</dd>
          </div>
          <div>
            <dt>SHA-256</dt>
            <dd>
              <code>{paper.sha256}</code>
            </dd>
          </div>
          <div>
            <dt>页数</dt>
            <dd>{paper.page_count} 页</dd>
          </div>
        </dl>
        <input
          ref={inputRef}
          type="file"
          accept=".pdf,application/pdf"
          hidden
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void handleFile(file);
          }}
        />
        <div className="missing-pdf-actions">
          <button
            type="button"
            className="button primary"
            disabled={busy}
            onClick={() => inputRef.current?.click()}
          >
            {busy ? '正在校验指纹并关联…' : '选择原始 PDF 文件补齐'}
          </button>
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() =>
              window.dispatchEvent(
                new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'migration' } }),
              )
            }
          >
            打开「数据迁移」批量导入 PDF 包 / 扫描目录
          </button>
        </div>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
    </section>
  );
}
