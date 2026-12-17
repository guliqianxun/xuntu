import { useEffect, useRef, useState } from 'react';
import { Badge, NoticeBanner, SectionBlock, SurfaceCard } from '../ui';
import { api } from './api';
import { languageTag } from './i18n';

export type LicenseStatusData = {
  status: 'community' | 'active' | 'expired' | 'invalid';
  is_pro: boolean;
  plan: string;
  plan_label: string;
  features: string[];
  holder_name: string;
  holder_email: string;
  license_id: string;
  seats: number;
  issued_at: number | null;
  expires_at: number | null;
  key_id: string;
  key_preview: string;
  issuer_configured: boolean;
  error: string | null;
};

function formatDate(ts: number | null): string {
  if (!ts || !Number.isFinite(ts)) return '永久有效';
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleDateString(languageTag(), {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  });
}

export function LicensePanel({
  onPendingKeyChange,
}: {
  onPendingKeyChange?: (hasPendingKey: boolean) => void;
} = {}) {
  const [status, setStatus] = useState<LicenseStatusData | null>(null);
  const [loading, setLoading] = useState(true);
  const [keyInput, setKeyInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const hasKey = keyInput.trim().length > 0;
  const onPendingKeyChangeRef = useRef(onPendingKeyChange);
  onPendingKeyChangeRef.current = onPendingKeyChange;

  useEffect(() => {
    return () => {
      onPendingKeyChangeRef.current?.(false);
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    api<LicenseStatusData>('/license', { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setStatus(data);
        setError(data.error || '');
      })
      .catch((err: Error) => {
        if (controller.signal.aborted || err.name === 'AbortError') return;
        setError(err.message || '无法读取本机授权状态');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, []);

  async function handleActivate() {
    const trimmed = keyInput.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const next = await api<LicenseStatusData>('/license/activate', {
        method: 'POST',
        body: JSON.stringify({ license_key: trimmed }),
      });
      setStatus(next);
      setKeyInput('');
      onPendingKeyChange?.(false);
      setNotice(`已离线激活「${next.plan_label}」，无需联网即可持久生效。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : '离线激活失败');
    } finally {
      setBusy(false);
    }
  }

  async function handleDeactivate() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const next = await api<LicenseStatusData>('/license', { method: 'DELETE' });
      setStatus(next);
      setNotice('已移除本机离线授权，当前已切回社区免费版。');
    } catch (err) {
      setError(err instanceof Error ? err.message : '移除授权失败');
    } finally {
      setBusy(false);
    }
  }

  const badgeTone = status?.is_pro
    ? 'ok'
    : status?.status === 'expired' || status?.status === 'invalid'
      ? 'warn'
      : 'neutral';

  return (
    <SectionBlock
      title="桌面端离线授权（Pro License）"
      badge={
        <Badge tone={badgeTone} size="xs">
          {loading ? '检测中' : status?.plan_label || '社区免费版'}
        </Badge>
      }
    >
      <SurfaceCard tone="subtle" padding="sm" className="app-license-card">
        {status?.is_pro ? (
          <>
            <dl className="app-info-list app-info-list--compact">
              <div>
                <dt>当前方案</dt>
                <dd>{status.plan_label}</dd>
              </div>
              {(status.holder_name || status.holder_email) && (
                <div>
                  <dt>授权持有人</dt>
                  <dd>{[status.holder_name, status.holder_email].filter(Boolean).join(' · ')}</dd>
                </div>
              )}
              <div>
                <dt>有效期</dt>
                <dd>{formatDate(status.expires_at)}</dd>
              </div>
              {status.key_preview && (
                <div>
                  <dt>授权码摘要</dt>
                  <dd className="app-license-mono">{status.key_preview}</dd>
                </div>
              )}
            </dl>
            <div className="app-license-actions">
              <button
                type="button"
                className="button small"
                disabled={busy}
                onClick={() => void handleDeactivate()}
              >
                {busy ? '处理中…' : '移除本机授权'}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="app-help" style={{ marginTop: 0 }}>
              粘贴以 <code>XUNTU1.</code> 开头的离线授权码即可在本地通过 Ed25519
              公钥直接验签激活，全程零联网请求、不上传任何本机数据。
            </p>
            {status && !status.issuer_configured && (
              <NoticeBanner tone="info">
                当前开发构建尚未嵌入发行公钥。发布前运行{' '}
                <code>uv run python scripts/xuntu_license_cli.py keygen</code>{' '}
                生成密钥对并配置公钥即可启用。
              </NoticeBanner>
            )}
            <label className="app-field app-license-field">
              离线授权码
              <textarea
                rows={3}
                value={keyInput}
                disabled={busy}
                spellCheck={false}
                placeholder="XUNTU1.eyJ2IjoxLC..."
                onChange={(event) => {
                  const nextValue = event.target.value;
                  setKeyInput(nextValue);
                  onPendingKeyChange?.(nextValue.trim().length > 0);
                  setError('');
                  setNotice('');
                }}
              />
            </label>
            <div className="app-license-actions">
              <button
                type="button"
                className={`button small${hasKey ? ' primary' : ''}`}
                disabled={busy || keyInput.trim().length < 16}
                onClick={() => void handleActivate()}
              >
                {busy ? '验签激活中…' : '激活离线授权'}
              </button>
            </div>
          </>
        )}
        {notice && <NoticeBanner tone="ok">{notice}</NoticeBanner>}
        {error && <NoticeBanner tone="danger">{error}</NoticeBanner>}
      </SurfaceCard>
    </SectionBlock>
  );
}
