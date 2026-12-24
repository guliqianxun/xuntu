import { NoticeBanner, SurfaceCard } from '../ui';
import type { RuntimeSettings } from './ServerSettings';

/** The cloud parsing service: it has no address of its own, so the reader has to give one. */
export function CloudParseCard({
  view,
  serverAddress,
  loading,
  disabled,
  onChange,
}: {
  view: RuntimeSettings;
  /** The address the server's environment gives, for when the field is left blank. */
  serverAddress: string;
  loading: boolean;
  disabled: boolean;
  onChange: (patch: Partial<RuntimeSettings>) => void;
}) {
  const noAddress = !loading && !view.cloud_parse_url?.trim() && !serverAddress;
  return (
    <SurfaceCard tone="subtle" padding="md" className="service-cloud-card">
      <NoticeBanner tone="info">
        已标注「仅限本地」的文献会自动拦截云端哈希校验与上传。
      </NoticeBanner>
      <label className="app-field" style={{ margin: '10px 0 8px' }}>
        云端解析服务地址
        <input
          type="url"
          aria-label="云端解析服务地址"
          value={view.cloud_parse_url || ''}
          disabled={disabled}
          placeholder={
            serverAddress ? `留空使用 ${serverAddress}` : '需要填写，例如 https://cloud.example.com'
          }
          onChange={(event) => onChange({ cloud_parse_url: event.target.value })}
        />
      </label>
      {noAddress && (
        <NoticeBanner tone="warn">
          {view.parser_mode === 'cloud_only'
            ? '还没有填写云端解析服务地址，不会发送请求，也不能解析。请先填写地址。'
            : '还没有填写云端解析服务地址，不会发送请求，直接用下面的视觉解析模型解析。'}
        </NoticeBanner>
      )}
      <label className="server-setting-check">
        <input
          type="checkbox"
          checked={Boolean(view.cloud_upload_on_miss)}
          disabled={disabled || view.parser_mode === 'cloud_only'}
          onChange={(event) => onChange({ cloud_upload_on_miss: event.target.checked })}
        />
        未命中云端缓存时上传 PDF 原文解析
      </label>
    </SurfaceCard>
  );
}
