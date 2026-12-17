import { api } from './api';

export type AppInfoData = {
  name: string;
  version: string;
  license: string;
  paths: {
    data: string;
    library: string;
    library_available: boolean;
    zotero_database: string;
    zotero_database_available: boolean;
  };
  parsing: { native_engine: string; retained_machine_engine: string; new_jobs_enabled: boolean };
};

export type DiscoveredModelOption = {
  id: string;
  label: string;
};

export type MissingPdfItem = {
  id: string;
  title: string;
  filename: string;
  sha256: string;
  bytes: number;
  page_count: number;
};

export type MigrationStatus = {
  schema: string;
  paper_count: number;
  pdf_count: number;
  web_count: number;
  present_pdf_count: number;
  missing_pdf_count: number;
  missing_papers: MissingPdfItem[];
  collections_count: number;
  highlights_count: number;
  guides_count: number;
  agent_sessions_count: number;
  estimated_metadata_bytes: number;
  estimated_pdf_bytes: number;
  estimated_web_asset_bytes: number;
  estimated_files_bytes: number;
  estimated_full_bytes: number;
  library_path_configured: boolean;
  conflicts: MigrationConflict[];
};

/** Written on both machines since they last met: the later one is in place, this is the other. */
export type MigrationConflict = {
  paper_id: string;
  title: string;
  kind: 'guide' | 'notes';
  name: string;
};

let appInfoCache: AppInfoData | null = null;
let appInfoInflight: Promise<AppInfoData> | null = null;
let appInfoEpoch = 0;

let settingsCache: unknown = null;
let settingsInflight: Promise<unknown> | null = null;
let settingsEpoch = 0;

let discoveredModelsCache: Record<string, DiscoveredModelOption[]> = {};
let migrationStatusCache: MigrationStatus | null = null;

function awaitWithSignal<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) {
    return Promise.reject(new DOMException('Aborted', 'AbortError'));
  }
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener('abort', onAbort);
        resolve(value);
      },
      (err) => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      },
    );
  });
}

export function getCachedAppInfo(): AppInfoData | null {
  return appInfoCache;
}

export function setCachedAppInfo(value: AppInfoData): void {
  appInfoEpoch += 1;
  appInfoCache = value;
}

export async function fetchAppInfoCached(
  signal?: AbortSignal,
  force = false,
): Promise<AppInfoData> {
  if (force || !appInfoInflight) {
    const epoch = ++appInfoEpoch;
    const req = api<AppInfoData>('/app-info')
      .then((value) => {
        if (epoch === appInfoEpoch) {
          appInfoCache = value;
        }
        return value;
      })
      .finally(() => {
        if (appInfoInflight === req) {
          appInfoInflight = null;
        }
      });
    appInfoInflight = req;
  }
  return awaitWithSignal(appInfoInflight, signal);
}

export function getCachedSettings<T>(): T | null {
  return (settingsCache as T | null) ?? null;
}

export function setCachedSettings<T>(value: T): void {
  settingsEpoch += 1;
  settingsCache = value;
}

export async function fetchSettingsCached<T>(signal?: AbortSignal, force = false): Promise<T> {
  if (force || !settingsInflight) {
    const epoch = ++settingsEpoch;
    const req = api<T>('/settings')
      .then((value) => {
        if (epoch === settingsEpoch) {
          settingsCache = value;
        }
        return value;
      })
      .finally(() => {
        if (settingsInflight === req) {
          settingsInflight = null;
        }
      });
    settingsInflight = req;
  }
  return awaitWithSignal(settingsInflight as Promise<T>, signal);
}

export function getCachedDiscoveredModels(): Record<string, DiscoveredModelOption[]> {
  return discoveredModelsCache;
}

export function setCachedDiscoveredModelsForProfile(
  profileId: string,
  models: DiscoveredModelOption[],
): void {
  discoveredModelsCache = {
    ...discoveredModelsCache,
    [profileId]: models,
  };
}

export function clearCachedDiscoveredModelsForProfile(profileId: string): void {
  if (!(profileId in discoveredModelsCache)) return;
  const next = { ...discoveredModelsCache };
  delete next[profileId];
  discoveredModelsCache = next;
}

export function getCachedMigrationStatus(): MigrationStatus | null {
  return migrationStatusCache;
}

export function setCachedMigrationStatus(value: MigrationStatus): void {
  migrationStatusCache = value;
}

export function resetRuntimeCache(): void {
  appInfoEpoch += 1;
  appInfoCache = null;
  appInfoInflight = null;
  settingsEpoch += 1;
  settingsCache = null;
  settingsInflight = null;
  discoveredModelsCache = {};
  migrationStatusCache = null;
}
