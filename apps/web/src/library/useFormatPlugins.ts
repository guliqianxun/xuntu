import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { FORMAT_PLUGINS_EVENT, type FormatPluginInfo } from './library-state';

type FormatPluginsState = {
  plugins: FormatPluginInfo[];
  accept: string;
};

type FormatPluginsResponse = {
  plugins: FormatPluginInfo[];
  accept: string;
};

const DEFAULT_STATE: FormatPluginsState = {
  plugins: [],
  accept: 'application/pdf,.pdf',
};

let cachedState: FormatPluginsState | null = null;
let inflight: Promise<FormatPluginsState> | null = null;

function fetchFormatPlugins(force = false): Promise<FormatPluginsState> {
  if (!force && cachedState) return Promise.resolve(cachedState);
  if (!force && inflight) return inflight;
  inflight = api<FormatPluginsResponse>('/format-plugins')
    .then((res) => {
      cachedState = {
        plugins: res.plugins || [],
        accept: res.accept ? `application/pdf,${res.accept}` : 'application/pdf,.pdf',
      };
      return cachedState;
    })
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

export function useFormatPlugins(): FormatPluginsState {
  const [state, setState] = useState<FormatPluginsState>(() => cachedState || DEFAULT_STATE);

  useEffect(() => {
    let active = true;
    const sync = (force = false) => {
      fetchFormatPlugins(force)
        .then((next) => {
          if (active) setState(next);
        })
        .catch(() => {
          // Keep current state on transient errors.
        });
    };
    sync(false);
    const onChanged = () => {
      cachedState = null;
      sync(true);
    };
    window.addEventListener(FORMAT_PLUGINS_EVENT, onChanged);
    return () => {
      active = false;
      window.removeEventListener(FORMAT_PLUGINS_EVENT, onChanged);
    };
  }, []);

  return state;
}

export async function uploadFormatFile(file: File, title = ''): Promise<{ id: string }> {
  const params = new URLSearchParams({ filename: file.name });
  if (title.trim()) params.set('title', title.trim());
  return api<{ id: string }>(`/web/import-file?${params.toString()}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  });
}
