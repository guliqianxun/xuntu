import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  SIDECAR_CSP,
  classifyNavigation,
  resolveDataRoots,
  resolveSidecarBinary,
  shouldUseWaylandHint,
} = require('../electron/paths.cjs');

test('resolveDataRoots resolves default OS paths on Windows, macOS, and Linux', () => {
  const win = resolveDataRoots({
    platform: 'win32',
    env: { LOCALAPPDATA: 'C:\\Users\\alice\\AppData\\Local' },
    homedir: 'C:\\Users\\alice',
    existsSync: () => false,
  });
  assert.equal(win.dataDir, 'C:\\Users\\alice\\AppData\\Local\\xuntu\\data');
  assert.equal(win.libraryDir, 'C:\\Users\\alice\\AppData\\Local\\xuntu\\library');
  assert.equal(win.legacyMigrated, false);

  const mac = resolveDataRoots({
    platform: 'darwin',
    env: {},
    homedir: '/Users/alice',
    existsSync: () => false,
  });
  assert.equal(mac.dataDir, '/Users/alice/Library/Application Support/xuntu/data');
  assert.equal(mac.libraryDir, '/Users/alice/Library/Application Support/xuntu/library');

  const linux = resolveDataRoots({
    platform: 'linux',
    env: { XDG_DATA_HOME: '/home/alice/.data' },
    homedir: '/home/alice',
    existsSync: () => false,
  });
  assert.equal(linux.dataDir, '/home/alice/.data/xuntu/data');
  assert.equal(linux.libraryDir, '/home/alice/.data/xuntu/library');
});

test('resolveDataRoots preserves existing legacy Tauri io.xuntu.desktop database', () => {
  const legacyDb = '/home/alice/.local/share/io.xuntu.desktop/data/xuntu.sqlite3';
  const res = resolveDataRoots({
    platform: 'linux',
    env: {},
    homedir: '/home/alice',
    existsSync: (p) => p === legacyDb,
  });
  assert.equal(res.dataDir, '/home/alice/.local/share/io.xuntu.desktop/data');
  assert.equal(res.libraryDir, '/home/alice/.local/share/io.xuntu.desktop/library');
  assert.equal(res.legacyMigrated, true);
});

test('resolveDataRoots honors XUNTU_DATA and XUNTU_LIBRARY overrides', () => {
  const res = resolveDataRoots({
    platform: 'linux',
    env: { XUNTU_DATA: '/srv/custom/data' },
    homedir: '/home/alice',
    existsSync: () => false,
  });
  assert.equal(res.dataDir, '/srv/custom/data');
  assert.equal(res.libraryDir, '/srv/custom/library');
});

test('resolveSidecarBinary prefers env override then packaged resources across platforms', () => {
  const winOverride = resolveSidecarBinary({
    platform: 'win32',
    env: { XUNTU_SIDECAR_BIN: 'D:\\custom\\xuntu-sidecar.exe' },
    resourcesPath: 'C:\\Program Files\\xuntu\\resources',
    isFile: (p) => p === 'D:\\custom\\xuntu-sidecar.exe',
  });
  assert.equal(winOverride.path, 'D:\\custom\\xuntu-sidecar.exe');

  const macPackaged = resolveSidecarBinary({
    platform: 'darwin',
    env: {},
    resourcesPath: '/Applications/xuntu.app/Contents/Resources',
    appPath: '/Applications/xuntu.app/Contents/Resources/app.asar',
    execPath: '/Applications/xuntu.app/Contents/MacOS/xuntu',
    isFile: (p) => p === '/Applications/xuntu.app/Contents/Resources/sidecar/xuntu-sidecar',
  });
  assert.equal(macPackaged.path, '/Applications/xuntu.app/Contents/Resources/sidecar/xuntu-sidecar');

  const linuxMissing = resolveSidecarBinary({
    platform: 'linux',
    env: {},
    resourcesPath: '/opt/xuntu/resources',
    appPath: '/opt/xuntu/resources/app.asar',
    execPath: '/opt/xuntu/xuntu',
    isFile: () => false,
  });
  assert.equal(linuxMissing.path, null);
  assert.ok(linuxMissing.candidates.includes('/opt/xuntu/resources/sidecar/xuntu-sidecar'));
});

test('classifyNavigation enforces same-origin allow, external browser open, and file drop deny', () => {
  const origin = 'http://127.0.0.1:18010';
  const splash = 'file:///opt/xuntu/splash/index.html';

  assert.equal(classifyNavigation('http://127.0.0.1:18010/papers/123', origin, splash), 'allow');
  assert.equal(classifyNavigation(splash, origin, splash), 'allow');
  assert.equal(classifyNavigation('https://arxiv.org/abs/2401.00001', origin, splash), 'external');
  assert.equal(classifyNavigation('http://127.0.0.1:9999/other', origin, splash), 'external');
  assert.equal(classifyNavigation('file:///Users/alice/paper.pdf', origin, splash), 'deny');
  assert.equal(classifyNavigation('javascript:alert(1)', origin, splash), 'deny');
});

test('shouldUseWaylandHint activates only on Linux Wayland sessions unless opted out', () => {
  assert.equal(shouldUseWaylandHint('win32', { WAYLAND_DISPLAY: 'wayland-0' }), false);
  assert.equal(shouldUseWaylandHint('darwin', { XDG_SESSION_TYPE: 'wayland' }), false);
  assert.equal(shouldUseWaylandHint('linux', { XDG_SESSION_TYPE: 'x11' }), false);
  assert.equal(shouldUseWaylandHint('linux', { XDG_SESSION_TYPE: 'wayland' }), true);
  assert.equal(
    shouldUseWaylandHint('linux', { WAYLAND_DISPLAY: 'wayland-0', XUNTU_ELECTRON_OZONE: 'x11' }),
    false,
  );
});

test('every shell text has an English and a Japanese version', () => {
  const { ENGLISH, JAPANESE, shellText } = require('../electron/text.cjs');
  const source = readFileSync(new URL('../electron/main.cjs', import.meta.url), 'utf8');
  const used = [...source.matchAll(/'([^'\n]*\p{Script=Han}[^'\n]*)'/gu)].map((match) => match[1]);
  assert.deepEqual([...new Set(used)].sort(), Object.keys(ENGLISH).sort());
  assert.deepEqual(Object.keys(JAPANESE), Object.keys(ENGLISH));
  assert.equal(shellText('zh-CN', '编辑'), '编辑');
  assert.equal(shellText('ja', '编辑'), '編集');
  assert.equal(
    shellText('fr', '启动后端进程失败：{0}', 'EACCES $&'),
    'The service could not be started: EACCES $&',
  );
});

test('SIDECAR_CSP keeps every script directive to same-origin files only (#32)', () => {
  // CSP is case-insensitive; script-src-elem / -attr override script-src, and with
  // script-src present default-src never applies to scripts.
  const directives = SIDECAR_CSP.toLowerCase()
    .split(';')
    .map((part) => part.trim().split(/\s+/));
  assert.deepEqual(
    directives.filter(([name]) => name.startsWith('script-src')),
    [['script-src', "'self'"]],
  );
});
