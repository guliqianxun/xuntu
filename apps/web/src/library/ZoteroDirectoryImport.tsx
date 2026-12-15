import { useEffect, useRef, useState } from 'react';
import { api, ApiError } from '../app/api';
import { NoticeBanner } from '../ui';
import { collectionOptions } from './library-state';
import { planZoteroUpload, selectZoteroDirectory, type ZoteroPreview } from './zotero-directory';

type SelectedDirectory = ReturnType<typeof selectZoteroDirectory<File>>;

export function ZoteroDirectoryImport({
  onBusy,
  onRefreshed,
}: {
  onBusy: (busy: boolean) => void;
  onRefreshed: () => void;
}) {
  const [selected, setSelected] = useState<SelectedDirectory | null>(null);
  const [preview, setPreview] = useState<ZoteroPreview | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [completed, setCompleted] = useState<Set<string>>(new Set());
  const [failures, setFailures] = useState<Map<string, string>>(new Map());
  const [current, setCurrent] = useState('');
  const [stopping, setStopping] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const stop = useRef(false);
  const session = useRef('');
  useEffect(
    () => () => {
      controller.current?.abort();
      if (session.current)
        void api(`/zotero/uploads/${session.current}`, { method: 'DELETE' }).catch(() => {});
    },
    [],
  );

  async function choose(files: File[]) {
    if (!files.length) return;
    setError('');
    setMessage('');
    setPreview(null);
    setSelected(null);
    setCompleted(new Set());
    setFailures(new Map());
    if (session.current) {
      void api(`/zotero/uploads/${session.current}`, { method: 'DELETE' }).catch(() => {});
      session.current = '';
    }
    try {
      const directory = selectZoteroDirectory(files);
      setSelected(directory);
      setBusy('preview');
      onBusy(true);
      controller.current = new AbortController();
      const result = await api<ZoteroPreview>('/zotero/uploads', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: directory.database,
        signal: controller.current.signal,
      });
      session.current = result.session_id;
      setPreview(result);
    } catch (failure) {
      if (!(failure instanceof DOMException && failure.name === 'AbortError')) {
        setError((failure as Error).message);
      }
    } finally {
      setBusy('');
      onBusy(false);
    }
  }

  const plan = preview && selected ? planZoteroUpload(preview, selected.files) : [];
  const available = plan.filter((item) => !item.reason);
  const pending = available.filter((item) => !completed.has(item.attachment_id));
  const skipped = plan.filter((item) => item.reason);
  const totalBytes = pending.reduce((sum, item) => sum + item.file!.size, 0);

  async function upload() {
    if (!preview) return;
    setBusy('upload');
    onBusy(true);
    setError('');
    setMessage('');
    setStopping(false);
    stop.current = false;
    let finished = completed.size;
    let failed = 0;
    try {
      await api(`/zotero/uploads/${preview.session_id}/start`, { method: 'POST' });
      for (const item of pending) {
        if (stop.current) break;
        setCurrent(item.title || item.file!.name);
        try {
          await api(
            `/zotero/uploads/${preview.session_id}/attachments?${new URLSearchParams({ attachment_id: item.attachment_id })}`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/pdf' },
              body: item.file!,
            },
          );
          finished += 1;
          setCompleted((previous) => new Set(previous).add(item.attachment_id));
          setFailures((previous) => {
            const next = new Map(previous);
            next.delete(item.attachment_id);
            return next;
          });
        } catch (failure) {
          if (failure instanceof ApiError && [409, 410].includes(failure.status)) throw failure;
          failed += 1;
          setFailures((previous) =>
            new Map(previous).set(item.attachment_id, (failure as Error).message),
          );
          // A network failure usually affects the entire remaining batch; keep it resumable.
          if (!(failure instanceof ApiError) || failure.status >= 500) throw failure;
        }
      }
      setMessage(
        `${stop.current ? '已暂停' : failed ? '本轮导入结束' : '导入完成'}：${finished} 个附件已处理，${skipped.length} 个跳过${failed ? `，${failed} 个失败，可重试` : ''}。相同 PDF 会合并为一篇文档。`,
      );
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setCurrent('');
      setBusy('');
      onBusy(false);
      onRefreshed();
    }
  }

  return (
    <section className="directory-import" aria-label="从这台电脑选择 Zotero 目录">
      <NoticeBanner tone="info">
        选择含 zotero.sqlite 与 storage 的 Zotero 目录（选择前请先关闭 Zotero；原目录只读不修改）
      </NoticeBanner>
      <label className="directory-picker">
        <span>选择 Zotero 数据目录</span>
        <input
          type="file"
          multiple
          ref={(input) => {
            if (input) input.setAttribute('webkitdirectory', '');
          }}
          aria-label="选择 Zotero 数据目录"
          disabled={!!busy}
          onChange={(event) => {
            void choose(Array.from(event.target.files || []));
            event.target.value = '';
          }}
        />
      </label>
      {busy === 'preview' && (
        <p role="status">
          正在读取 {selected?.name} 的分类…{' '}
          <button className="button small" onClick={() => controller.current?.abort()}>
            取消读取
          </button>
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {preview && (
        <>
          <div className="directory-summary">
            <strong>{selected?.name}</strong>
            <span>{preview.collections.filter((item) => item.parent_id).length} 个分类</span>
            <span>{available.length} 个可导入 PDF</span>
            <span>{skipped.length} 个跳过</span>
          </div>
          <details>
            <summary>查看分类结构</summary>
            <ul className="directory-details">
              {collectionOptions(preview.collections).map((item) => (
                <li key={item.id}>{item.path}</li>
              ))}
            </ul>
          </details>
          {!!skipped.length && (
            <details>
              <summary>查看跳过的附件（{skipped.length}）</summary>
              <ul className="directory-details">
                {skipped.map((item) => (
                  <li key={item.attachment_id}>
                    {item.title || item.relative_path || item.attachment_id}：{item.reason}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {!!failures.size && (
            <details open>
              <summary>失败的附件（{failures.size}）</summary>
              <ul className="directory-details">
                {plan
                  .filter((item) => failures.has(item.attachment_id))
                  .map((item) => (
                    <li key={item.attachment_id}>
                      {item.title || item.file?.name}：{failures.get(item.attachment_id)}
                    </li>
                  ))}
              </ul>
            </details>
          )}
          <p className="muted">
            保留多级分类和多重归属；重复 PDF
            自动去重，已有阅读记录保留。未下载或存放在目录之外的链接附件会跳过。
          </p>
          {(busy === 'upload' || completed.size > 0) && (
            <div className="directory-progress" role="status">
              <progress
                max={Math.max(available.length, 1)}
                value={completed.size}
                aria-label="附件导入进度"
              />
              <span>
                {completed.size} / {available.length} 个附件已处理{current ? ` · ${current}` : ''}
              </span>
            </div>
          )}
          {message && <p role="status">{message}</p>}
          <div className="directory-actions">
            <button
              className="button primary"
              disabled={!!busy || (!!message && !pending.length)}
              onClick={() => void upload()}
            >
              {busy === 'upload'
                ? '正在导入…'
                : completed.size || failures.size
                  ? '继续导入 / 重试失败项'
                  : '开始导入'}
            </button>
            {busy === 'upload' ? (
              <button
                className="button"
                disabled={stopping}
                onClick={() => {
                  stop.current = true;
                  setStopping(true);
                }}
              >
                {' '}
                {stopping ? '当前附件完成后暂停…' : '暂停'}{' '}
              </button>
            ) : (
              <span className="muted">
                待传 {pending.length} 个 PDF · {(totalBytes / 1024 / 1024).toFixed(1)} MB
              </span>
            )}
          </div>
          <p className="muted">
            导入期间请保持页面打开。暂停后可继续；关闭页面或服务重启后，重新选择目录即可重试。
          </p>
        </>
      )}
    </section>
  );
}
