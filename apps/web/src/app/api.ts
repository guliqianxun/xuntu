import { localizeResponse, serverText } from './i18n.ts';

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  /** The rows a refused save names, by table, and why (#80). */
  readonly rows: Record<string, { id: string; message: string }[]>;

  constructor(status: number, detail: unknown, rows: ApiError['rows'] = {}) {
    const message =
      typeof detail === 'string'
        ? detail
        : detail &&
            typeof detail === 'object' &&
            'message' in detail &&
            typeof detail.message === 'string'
          ? detail.message
          : '请检查输入内容';
    super(serverText(message));
    this.status = status;
    this.detail = detail;
    this.rows = rows;
  }
}

async function request<T>(path: string, options: RequestInit | undefined, localize: boolean) {
  const response = await fetch('/api' + path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: `请求失败 (${response.status})` }));
    throw new ApiError(response.status, body.detail, body.rows);
  }
  if (response.status === 204) return undefined as T;
  const body: T = await response.json();
  return localize ? localizeResponse(body) : body;
}

export function api<T>(path: string, options?: RequestInit): Promise<T> {
  return request<T>(path, options, true);
}

/** `api` for user data (field labels, share packs): the response is never translated. */
export function apiRaw<T>(path: string, options?: RequestInit): Promise<T> {
  return request<T>(path, options, false);
}
