import assert from 'node:assert/strict';
import { requestKnowledge, KnowledgeError } from '../src/knowledge/knowledge-client.mjs';

const original = globalThis.fetch;
const requests = [];
globalThis.fetch = (url, options) =>
  new Promise((resolve) => requests.push({ url, options, resolve }));
const respond = (index, value, status = 200) =>
  requests[index].resolve({
    ok: status === 200,
    status,
    json: async () => value,
  });
try {
  const controller = new AbortController();
  const departed = requestKnowledge('/api/papers/one/knowledge', { signal: controller.signal });
  const active = requestKnowledge('/api/papers/one/knowledge');
  const other = requestKnowledge('/api/papers/two/knowledge');
  assert.equal(requests.length, 2, 'Concurrent consumers share one request per paper');
  assert.match(requests[0].url, /view=reader/);
  controller.abort();
  respond(0, { version: 1, notes: {} });
  respond(1, { version: 5, notes: {} });
  await assert.rejects(departed, { name: 'AbortError' });
  assert.equal((await active).version, 1);
  assert.equal((await other).version, 5);

  const fresh = requestKnowledge('/api/papers/one/knowledge');
  assert.equal(requests.length, 3, 'A later read revalidates, including other-window changes');
  const shared = requestKnowledge('/api/papers/one/knowledge');
  respond(2, { version: 2, notes: {} });
  const a = await fresh,
    b = await shared;
  a.notes.mutated = true;
  assert.deepEqual(b.notes, {}, 'Consumers cannot mutate each other’s records');

  const oldRead = requestKnowledge('/api/papers/one/knowledge');
  const save = requestKnowledge('/api/papers/one/knowledge', { method: 'PUT', body: '{}' });
  respond(4, { version: 3, notes: {} });
  await save;
  respond(3, { version: 2, notes: {} });
  // Let the superseded read enqueue its validation after the completed mutation.
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.length, 6);
  respond(5, { version: 3, notes: {} });
  assert.equal((await oldRead).version, 3, 'A late read cannot restore a pre-save version');

  const failed = requestKnowledge('/api/papers/one/knowledge');
  respond(6, { detail: 'source changed' }, 409);
  await assert.rejects(failed, (error) => error instanceof KnowledgeError && error.status === 409);
  const retry = requestKnowledge('/api/papers/one/knowledge');
  respond(7, { version: 4 });
  assert.equal((await retry).version, 4, 'Failed requests are evicted');
  const history = requestKnowledge('/api/papers/one/knowledge?history=note-1');
  assert.equal(requests[8].url, '/api/papers/one/knowledge?history=note-1&view=reader');
  respond(8, { revisions: { old: {} } });
  await history;
} finally {
  globalThis.fetch = original;
}
console.log('Shared knowledge requests, cancellation, revalidation and mutation races passed');
