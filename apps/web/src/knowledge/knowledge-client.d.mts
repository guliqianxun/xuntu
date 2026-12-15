export class KnowledgeError extends Error {
  status: number;
  constructor(status: number, detail: unknown);
}
export function requestKnowledge<T>(path: string, options?: RequestInit): Promise<T>;
