import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/app/crypto-compat.ts', import.meta.url), 'utf8');
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText;
function boot(crypto) {
  const context = { exports: {}, crypto, Uint8Array };
  runInNewContext(compiled, context);
  return context;
}

const missing = boot(undefined);
assert.equal(missing.crypto, undefined, 'Do not invent a random source when crypto is absent');
assert.equal(missing.exports.installRandomUUID(undefined), false);
const noRandomSource = {};
boot(noRandomSource);
assert.equal(noRandomSource.randomUUID, undefined, 'Never fall back to nonsecure randomness');

const native = {
  randomUUID() {
    assert.equal(this, native);
    return 'native-uuid';
  },
  getRandomValues() {
    assert.fail('A native randomUUID must not be replaced');
  },
};
const nativeMethod = native.randomUUID;
const nativeContext = boot(native);
assert.equal(native.randomUUID, nativeMethod);
assert.equal(native.randomUUID(), 'native-uuid');
assert.equal(nativeContext.exports.installRandomUUID(native), false);

const captured = [];
const insecureOriginCrypto = {
  getRandomValues(bytes) {
    assert.equal(this, insecureOriginCrypto, 'Retain the Crypto receiver');
    assert.equal(bytes.length, 16, 'Each UUID obtains 128 fresh random bits');
    captured.push(bytes);
    bytes.fill(captured.length === 1 ? 0xff : 0);
    return bytes;
  },
};
const fallback = boot(insecureOriginCrypto);
const first = insecureOriginCrypto.randomUUID();
const second = insecureOriginCrypto.randomUUID();
assert.equal(first, 'ffffffff-ffff-4fff-bfff-ffffffffffff');
assert.equal(second, '00000000-0000-4000-8000-000000000000');
assert.notEqual(captured[0], captured[1], 'Never reuse a previous random buffer');
for (const uuid of [first, second])
  assert.match(uuid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
const installed = insecureOriginCrypto.randomUUID;
assert.equal(fallback.exports.installRandomUUID(insecureOriginCrypto), false);
assert.equal(insecureOriginCrypto.randomUUID, installed, 'Bootstrap is idempotent');

const failingSource = {
  getRandomValues() {
    throw new Error('Secure randomness unavailable');
  },
};
boot(failingSource);
assert.throws(() => failingSource.randomUUID(), /Secure randomness unavailable/);

const main = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8');
assert.ok(
  main.startsWith("import './app/crypto-compat';"),
  'Install compatibility before the app and its legacy note graph modules start',
);
console.log(
  'Crypto compatibility: native preservation, secure UUID v4, absent crypto and bootstrap passed',
);
