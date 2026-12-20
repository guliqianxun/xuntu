import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// critique.ts announces changes on `window`; node has EventTarget and CustomEvent built in.
globalThis.window = new EventTarget();
const events = [];
window.addEventListener('xuntu:critique-changed', (event) => events.push(event.detail));

const requests = [];
let reply = {};
globalThis.fetch = async (url, options) => {
  requests.push({
    url,
    method: options.method ?? 'GET',
    body: options.body && JSON.parse(options.body),
  });
  return { ok: true, status: 200, json: async () => reply };
};

const {
  CRITIQUE_CHANGED,
  deleteProblem,
  editProblem,
  markProblem,
  saveVerdict,
  saveVerdictGrades,
} = await import('../src/critique/critique.ts');
assert.equal(CRITIQUE_CHANGED, 'xuntu:critique-changed');

const problem = (id, highlight) => ({ id, highlight_id: highlight, severity: 'wrong' });

// ✗ / ？: one POST; the server keeps one 朱批 per highlight, the client picks it out by highlight.
reply = { verdict: null, problems: [problem('p1', 'hl-other'), problem('p2', 'hl-1')] };
assert.equal(await markProblem('paper 1', 'hl-1', 'doubtful'), 'p2');
assert.deepEqual(requests.at(-1), {
  url: '/api/papers/paper%201/problems',
  method: 'POST',
  body: { highlight_id: 'hl-1', severity: 'doubtful' },
});
assert.deepEqual(events.at(-1), { list: true }, 'a new mark changes the library count');

// A response without the mark is a failure, not a silent undefined.
reply = { verdict: null, problems: [] };
await assert.rejects(markProblem('paper 1', 'hl-1', 'wrong'), /朱批没有保存成功/);

// Seal and 判语 are sent separately; only the seal changes what the library list shows.
await saveVerdict('paper 1', { reason: '结论夸大' });
assert.deepEqual(requests.at(-1).body, { reason: '结论夸大' });
assert.deepEqual(events.at(-1), { list: false });
await saveVerdict('paper 1', { verdict: null });
assert.deepEqual(requests.at(-1).body, { verdict: null }, 'null clears the verdict');
assert.equal(requests.at(-1).method, 'PUT');
assert.deepEqual(events.at(-1), { list: true });

// A note edit must not reload the library; deleting a mark must.
await editProblem('paper 1', 'p/2', { note: '只比了两个旧基线' });
assert.equal(requests.at(-1).url, '/api/papers/paper%201/problems/p%2F2');
assert.equal(requests.at(-1).method, 'PATCH');
assert.deepEqual(events.at(-1), { list: false });
await deleteProblem('paper 1', 'p2');
assert.equal(requests.at(-1).method, 'DELETE');
assert.deepEqual(events.at(-1), { list: true });

// Saving the grades reloads the seal rows and the library list (a grade may have changed sides).
let gradeReloads = 0;
window.addEventListener('xuntu:verdict-grades-changed', () => gradeReloads++);
events.length = 0;
const grade = { key: '', seal: '精', label: '精读', negative: false, reference_only: true };
await saveVerdictGrades([grade]);
assert.deepEqual(requests.at(-1), {
  url: '/api/verdict-grades',
  method: 'PUT',
  body: { grades: [grade] },
});
assert.equal(gradeReloads, 1);
assert.deepEqual(events, [{ list: true }]);

// 判语 and 批语 are both handwritten lines: a textarea wraps at the panel width and takes Shift+Enter
// (an <input> stays on one line and runs off the right edge).
const panel = readFileSync(new URL('../src/critique/CritiquePanel.tsx', import.meta.url), 'utf8');
for (const label of ['判语', '批语']) {
  const field = panel.match(new RegExp(`<(\\w+)[^<>]*aria-label="${label}"[^<>]*>`));
  assert.ok(field, `${label} field found`);
  assert.equal(field[1], 'textarea', `${label} wraps and takes Shift+Enter`);
  assert.match(field[0], /rows=\{1\}/);
  assert.match(field[0], /onKeyDown=\{finishOnEnter\}/);
}

console.log(
  'Critique client checks passed: one POST per mark, split seal/判语 writes, list reloads only when the list changes, 判语/批语 wrap.',
);
