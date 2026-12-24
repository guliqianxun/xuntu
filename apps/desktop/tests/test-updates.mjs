import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const { createUpdater, resolveUpdateMode } = require('../electron/updates.cjs');

test('only a copy our own installer put in place may replace itself', () => {
  const has = (wanted) => (p) => p === wanted;
  const win = { isPackaged: true, platform: 'win32', env: {}, execPath: 'C:\\apps\\xuntu\\xuntu.exe' };
  const uninstaller = 'C:\\apps\\xuntu\\Uninstall xuntu.exe';
  assert.equal(resolveUpdateMode({ ...win, existsSync: has(uninstaller) }), 'auto');
  assert.equal(resolveUpdateMode({ ...win, existsSync: () => false }), 'manual');

  const linux = { isPackaged: true, platform: 'linux', env: {}, execPath: '/opt/xuntu/xuntu' };
  const dpkg = '/var/lib/dpkg/info/xuntu-desktop.list';
  assert.equal(resolveUpdateMode({ ...linux, existsSync: has(dpkg) }), 'auto');
  assert.equal(resolveUpdateMode({ ...linux, existsSync: () => false }), 'manual');
  assert.equal(
    resolveUpdateMode({ ...linux, execPath: '/home/a/xuntu/xuntu', existsSync: () => true }),
    'manual',
  );
  assert.equal(
    resolveUpdateMode({ ...linux, env: { APPIMAGE: '/home/a/x.AppImage' }, existsSync: () => false }),
    'auto',
  );
  assert.equal(
    resolveUpdateMode({ isPackaged: true, platform: 'darwin', env: {}, execPath: '/x' }),
    'manual',
  );
  assert.equal(resolveUpdateMode({ ...win, isPackaged: false, existsSync: () => true }), 'off');
});

function setup({ mode = 'auto', available = true } = {}) {
  const log = [];
  const autoUpdater = Object.assign(new EventEmitter(), {
    checkForUpdates: async () => ({ isUpdateAvailable: available, updateInfo: { version: '9.9.9' } }),
    downloadUpdate: async () => log.push('download'),
    quitAndInstall: () => log.push('install'),
    httpExecutor: {
      createRequest: (_options, callback) => {
        const request = Object.assign(new EventEmitter(), { abort: () => log.push('abort') });
        request.respond = (statusCode) => callback({ statusCode });
        return request;
      },
    },
  });
  const updater = createUpdater({
    autoUpdater,
    mode,
    quit: () => log.push('quit'),
    relaunch: () => log.push('relaunch'),
    notify: () => {},
  });
  return { autoUpdater, log, updater };
}

test('checking never downloads, and installing is a quit that starts the installer at its end', async () => {
  const { autoUpdater, log, updater } = setup();
  assert.equal(autoUpdater.autoDownload, false);
  assert.equal(autoUpdater.autoInstallOnAppQuit, false);

  await updater.install();
  await updater.download();
  assert.deepEqual(log, [], 'steps out of order do nothing');

  await updater.check({ silent: true });
  assert.equal(updater.getState().phase, 'available');
  assert.deepEqual(log, []);

  await updater.download();
  assert.equal(updater.getState().phase, 'ready');
  await updater.check();
  assert.equal(updater.getState().phase, 'ready', 'a daily check does not drop a finished download');

  updater.installIfAsked();
  assert.deepEqual(log, ['download'], 'a plain quit installs nothing');
  await updater.install();
  assert.deepEqual(log, ['download', 'quit']);
  assert.equal(updater.getState().phase, 'installing');
  updater.installIfAsked(); // the backend has stopped
  assert.deepEqual(log, ['download', 'quit', 'install']);
  autoUpdater.emit('error', new Error('cancelled'));
  assert.equal(log.at(-1), 'relaunch', 'a failed install brings the app back');
});

test('a page that stays takes the install back, and nothing else (#90)', async () => {
  const { log, updater } = setup();
  await updater.check();
  updater.stayed(); // a page kept its window on a reload: there is no install to take back
  assert.equal(updater.getState().phase, 'available');
  await updater.download();
  await updater.install();
  updater.stayed();
  assert.equal(updater.getState().phase, 'ready', 'can be installed again');
  updater.installIfAsked();
  assert.deepEqual(log, ['download', 'quit'], 'the next quit installs nothing');
});

test('an installer that throws brings the app back on this version (#90)', async () => {
  const { autoUpdater, log, updater } = setup();
  autoUpdater.quitAndInstall = () => {
    throw new Error('spawn failed');
  };
  await updater.check();
  await updater.download();
  await updater.install();
  updater.installIfAsked();
  assert.equal(log.at(-1), 'relaunch');
});

test('a portable copy is told about the version but never downloads it', async () => {
  const { log, updater } = setup({ mode: 'manual' });
  await updater.check();
  assert.equal(updater.getState().version, '9.9.9');
  await updater.download();
  assert.deepEqual(log, []);
});

test('being offline is silent unless the user asked', async () => {
  const { autoUpdater, log, updater } = setup();
  autoUpdater.emit('error', new Error('net::ERR_INTERNET_DISCONNECTED'));
  assert.deepEqual(log, [], 'an error outside an install does not restart the app');
  autoUpdater.checkForUpdates = async () => {
    throw new Error('net::ERR_INTERNET_DISCONNECTED');
  };
  await updater.check({ silent: true });
  assert.equal(updater.getState().phase, 'idle');
  await updater.check();
  assert.equal(updater.getState().phase, 'error');
});

test('the updater never sends an id that tells installs apart', () => {
  const { autoUpdater } = setup();
  assert.match(autoUpdater.requestHeaders['x-user-staging-id'], /^[0-]+$/);
});

test('updates download only the changed blocks, one range per request', () => {
  const { autoUpdater } = setup();
  assert.notEqual(autoUpdater.disableDifferentialDownload, true);
  const { build } = require('../package.json');
  // GitHub's storage answers a multi-range request with 501, so ask for one range at a time.
  assert.equal(build.publish.useMultipleRangeRequest, false);
  assert.equal(build.nsis.differentialPackage, true);
});

test('a proxy that ignores Range costs one header, not the installer once per block', () => {
  const { autoUpdater, log } = setup();
  const errors = [];
  const answered = [];
  const ask = (headers, statusCode) => {
    const request = autoUpdater.httpExecutor.createRequest({ headers }, (r) => answered.push(r.statusCode));
    request.on('error', (e) => errors.push(e.message));
    request.respond(statusCode);
  };

  ask({ range: 'bytes=0-9' }, 206);
  ask({}, 200);
  assert.deepEqual(answered, [206, 200]);
  assert.deepEqual(errors, []);

  ask({ range: 'bytes=0-9' }, 200);
  assert.deepEqual(answered, [206, 200], 'the whole-file answer is never read');
  assert.equal(log.at(-1), 'abort');
  assert.equal(errors.length, 1, 'electron-updater sees an error and falls back to one full download');

  ask({ Range: 'bytes=0-9' }, 200);
  assert.equal(errors.length, 2, 'whatever the header casing');
});

test('the notes of the new version stay with it until the install, and go when there is none', async () => {
  const { autoUpdater, updater } = setup();
  autoUpdater.checkForUpdates = async () => ({
    isUpdateAvailable: true,
    updateInfo: { version: '9.9.9', releaseNotes: '  ### 新增\n- **快**  \n' },
  });
  assert.equal(updater.getState().releaseNotes, null);
  await updater.check();
  assert.equal(updater.getState().releaseNotes, '### 新增\n- **快**');

  let release;
  autoUpdater.downloadUpdate = () => new Promise((resolve) => (release = resolve));
  const downloading = updater.download();
  assert.equal(updater.getState().phase, 'downloading');
  assert.equal(updater.getState().releaseNotes, '### 新增\n- **快**');
  release();
  await downloading;
  assert.equal(updater.getState().phase, 'ready');
  assert.equal(updater.getState().releaseNotes, '### 新增\n- **快**');
  await updater.install();
  assert.equal(updater.getState().phase, 'installing');
  assert.equal(updater.getState().releaseNotes, '### 新增\n- **快**');

  const again = setup();
  again.autoUpdater.checkForUpdates = autoUpdater.checkForUpdates;
  await again.updater.check();
  again.autoUpdater.checkForUpdates = async () => ({ isUpdateAvailable: false, updateInfo: {} });
  await again.updater.check();
  assert.equal(again.updater.getState().phase, 'latest');
  assert.equal(again.updater.getState().releaseNotes, null);
});

test('notes from the feed are taken only as text, and only so much of it', async () => {
  const notesOf = async (releaseNotes) => {
    const { autoUpdater, updater } = setup();
    autoUpdater.checkForUpdates = async () => ({
      isUpdateAvailable: true,
      updateInfo: { version: '9.9.9', releaseNotes },
    });
    await updater.check();
    return updater.getState().releaseNotes;
  };
  assert.equal(await notesOf(null), null);
  assert.equal(await notesOf(undefined), null);
  assert.equal(await notesOf('  \n '), null);
  assert.equal(await notesOf(42), null);
  assert.equal(await notesOf({ note: 'x' }), null);
  assert.equal(
    await notesOf([{ version: '9.9.9', note: '- 新' }, { note: null }, 'junk', { version: '9.9.8', note: '- 旧' }]),
    '- 新\n\n- 旧',
  );
  assert.equal(await notesOf([{ note: null }]), null);
  const long = await notesOf('字'.repeat(100_000));
  assert.equal(long.length, 32_768, 'cut to the limit, mark included');
  assert.ok(long.startsWith('字字字') && long.endsWith('…'));
  const emoji = await notesOf(`${'a'.repeat(32_766)}😀😀`);
  assert.ok(emoji.length <= 32_768);
  assert.doesNotMatch(emoji, /[\uD800-\uDBFF](?![\uDC00-\uDFFF])/, 'no half of a character');
});
