import { useState } from 'react';
import { api } from './api';
import { FORMAT_PLUGINS_EVENT } from './library-contract';
import { setCachedSettings } from './runtime-cache';
import { AI_SETTINGS_EVENT, type SettingsSection } from './ServerSettings';

/** Settings of an imported package that were not applied, because these models would lose their key. */
export type PendingSettings = {
  version: number;
  values: Record<string, unknown>;
  needs_key: { id: string; name: string; address: string }[];
};

/** Shows what they would change; they are saved only when the reader says so. */
export function ImportedSettings({
  pending,
  onNavigateSection,
}: {
  pending: PendingSettings;
  onNavigateSection?: (section: SettingsSection) => void;
}) {
  const [state, setState] = useState<'asking' | 'saving' | 'applied' | 'declined'>('asking');
  const [error, setError] = useState('');

  async function apply() {
    setState('saving');
    setError('');
    try {
      const { version, values } = pending;
      setCachedSettings(
        await api('/settings', { method: 'PUT', body: JSON.stringify({ version, values }) }),
      );
      window.dispatchEvent(new CustomEvent(AI_SETTINGS_EVENT));
      window.dispatchEvent(new CustomEvent(FORMAT_PLUGINS_EVENT));
      setState('applied');
    } catch (failure) {
      setError((failure as Error).message);
      setState('asking');
    }
  }

  if (state === 'declined') return null;
  return (
    <div className="migration-result-box is-warn" role="region" aria-label="迁移包里的模型配置">
      <strong>{state === 'applied' ? '模型配置已应用' : '模型配置还没有应用'}</strong>
      <p>
        {state === 'applied'
          ? '下面这些模型要重新填写密钥才能用，已存的密钥不会发到这些地址。'
          : '应用以后，下面这些模型的地址和存密钥时不同。已存的密钥不会发过去，要重新填写。请先核对地址。'}
      </p>
      <ul>
        {pending.needs_key.map((item, index) => (
          <li key={index}>
            {item.name && `${item.name} · `}
            <code>{item.address}</code>
          </li>
        ))}
      </ul>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="migration-card-actions">
        {state === 'applied' ? (
          onNavigateSection && (
            <button type="button" className="button" onClick={() => onNavigateSection('models')}>
              去填写密钥
            </button>
          )
        ) : (
          <>
            <button
              type="button"
              className="button"
              disabled={state === 'saving'}
              onClick={() => setState('declined')}
            >
              不应用
            </button>
            <button
              type="button"
              className="button"
              disabled={state === 'saving'}
              onClick={() => void apply()}
            >
              {state === 'saving' ? '正在应用…' : '应用这份配置'}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
