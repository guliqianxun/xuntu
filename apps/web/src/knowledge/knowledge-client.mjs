// Share concurrent readers, while HTTP private/no-cache revalidates completed reads.
// No TTL can hide a save in another browser or a changed source snapshot.
const pending = new Map();
const epochs = new Map();

export class KnowledgeError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : JSON.stringify(detail));
    this.status = status;
  }
}

export async function requestKnowledge(path, options = {}) {
  const root = path.split('/knowledge')[0];
  const method = options.method || 'GET';
  const url = path + (path.includes('?') ? '&' : '?') + 'view=reader';
  const { signal, ...sharedOptions } = options;
  const invalidate = () => epochs.set(root, (epochs.get(root) || 0) + 1);
  if (method !== 'GET') invalidate();
  const epoch = epochs.get(root) || 0;
  const key = `${epoch}:${url}`;
  let promise = method === 'GET' ? pending.get(key) : null;
  if (!promise) {
    promise = (async () => {
      try {
        const response = await fetch(url, {
          ...sharedOptions,
          headers: { 'Content-Type': 'application/json', ...options.headers },
          // A consumer leaving the paper must not cancel another consumer's read.
          ...(method === 'GET' ? {} : { signal }),
        });
        const result = await response.json();
        if (!response.ok) throw new KnowledgeError(response.status, result.detail);
        if (method === 'GET' && epoch !== (epochs.get(root) || 0))
          return requestKnowledge(path, sharedOptions);
        return result;
      } finally {
        if (method !== 'GET') invalidate();
        else pending.delete(key);
      }
    })();
    if (method === 'GET') pending.set(key, promise);
  }
  const result = await promise;
  signal?.throwIfAborted();
  // The legacy graph editor and React must not share mutable record objects.
  return structuredClone(result);
}
