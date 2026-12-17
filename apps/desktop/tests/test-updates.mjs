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
  });
  const updater = createUpdater({
    autoUpdater,
    mode,
    stopBackend: async () => log.push('stop'),
    relaunch: () => log.push('relaunch'),
    notify: () => {},
  });
  return { autoUpdater, log, updater };
}

test('checking never downloads, and the backend stops before the installer starts', async () => {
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

  await updater.install();
  assert.deepEqual(log, ['download', 'stop', 'install']);
  autoUpdater.emit('error', new Error('cancelled'));
  assert.equal(log.at(-1), 'relaunch', 'a failed install brings the app back');
});

test('a portable copy is told about the version but never downloads it', async () => {
  const { log, updater } = setup({ mode: 'manual' });
  await updater.check();
  assert.equal(updater.getState().version, '9.9.9');
  await updater.download();
  assert.deepEqual(log, []);
});

test('being offline is silent unless the user asked', async () => {
  const { autoUpdater, updater } = setup();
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
