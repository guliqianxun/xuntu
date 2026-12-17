import { localizeResponse, serverText } from './i18n.ts';

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown) {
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
  }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch('/api' + path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: `请求失败 (${response.status})` }));
    throw new ApiError(response.status, body.detail);
  }
  return response.status === 204 ? (undefined as T) : localizeResponse(await response.json());
}
