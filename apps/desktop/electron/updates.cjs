'use strict';

const fs = require('node:fs');
const path = require('node:path');

/**
 * How this copy of the app can be updated.
 * 'auto'   installed by our NSIS / .deb / AppImage package: download and install in place
 * 'manual' portable zip / tar.gz, or macOS (unsigned builds cannot replace themselves): tell and link
 * 'off'    running from source
 */
function resolveUpdateMode({
  isPackaged,
  platform = process.platform,
  env = process.env,
  execPath = process.execPath,
  existsSync = fs.existsSync,
}) {
  if (!isPackaged) return 'off';
  if (platform === 'win32') {
    const { dir, name } = path.win32.parse(execPath);
    return existsSync(path.win32.join(dir, `Uninstall ${name}.exe`)) ? 'auto' : 'manual';
  }
  if (platform === 'linux') {
    if (env.APPIMAGE) return 'auto';
    const fromDeb =
      execPath.startsWith('/opt/xuntu/') && existsSync('/var/lib/dpkg/info/xuntu-desktop.list');
    return fromDeb ? 'auto' : 'manual';
  }
  return 'manual';
}

/**
 * Nothing is downloaded or installed unless the user asks for it; only the version check is automatic.
 * `stopBackend` must finish before the installer starts, or the sidecar's files stay locked.
 */
function createUpdater({ autoUpdater, mode, stopBackend, relaunch, notify }) {
  let state = { mode, phase: 'idle', version: null, percent: 0, error: null };
  const set = (patch) => {
    state = { ...state, ...patch };
    notify(state);
  };

  if (mode !== 'off') {
    autoUpdater.autoDownload = false;
    autoUpdater.autoInstallOnAppQuit = false;
    // ponytail: always the whole installer; publish .blockmap files and drop this if size matters.
    autoUpdater.disableDifferentialDownload = true;
    // electron-updater sends a persistent per-install id by default. Never identify the user.
    autoUpdater.requestHeaders = { 'x-user-staging-id': '00000000-0000-0000-0000-000000000000' };
    autoUpdater.on('download-progress', ({ percent }) => {
      const whole = Math.floor(percent);
      if (state.phase === 'downloading' && whole !== state.percent) set({ percent: whole });
    });
    autoUpdater.on('error', (error) => {
      console.error('XUNTU_UPDATE_ERR', error?.message || error);
      // The backend is already stopped by then, so come back up on the current version.
      if (state.phase === 'installing') relaunch();
    });
  }

  return {
    getState: () => state,

    async check({ silent = false } = {}) {
      if (mode === 'off' || !['idle', 'latest', 'available', 'error'].includes(state.phase)) return;
      const before = state;
      set({ phase: 'checking', error: null });
      try {
        const result = await autoUpdater.checkForUpdates();
        set(
          result?.isUpdateAvailable
            ? { phase: 'available', version: result.updateInfo.version }
            : { phase: 'latest', version: null },
        );
      } catch {
        // Being offline is normal for a local app: only say so when the user asked.
        set(silent ? before : { phase: 'error', error: 'check' });
      }
    },

    async download() {
      if (mode !== 'auto' || state.phase !== 'available') return;
      set({ phase: 'downloading', percent: 0, error: null });
      try {
        await autoUpdater.downloadUpdate();
        set({ phase: 'ready' });
      } catch {
        set({ phase: 'available', error: 'download' });
      }
    },

    async install() {
      if (mode !== 'auto' || state.phase !== 'ready') return;
      set({ phase: 'installing' });
      await stopBackend();
      autoUpdater.quitAndInstall(true, true);
    },
  };
}

module.exports = { createUpdater, resolveUpdateMode };
