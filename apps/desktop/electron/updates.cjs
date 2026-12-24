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

const MAX_NOTES = 32_768;

/**
 * electron-updater hands over whatever the feed says: a string, a list of { version, note }, or
 * anything at all from a broken feed. Only text reaches the window, and only so much of it.
 */
function normalizeReleaseNotes(raw) {
  const parts = Array.isArray(raw) ? raw.map((item) => item?.note) : [raw];
  const text = parts
    .filter((part) => typeof part === 'string' && part.trim())
    .map((part) => part.trim())
    .join('\n\n');
  if (!text) return null;
  if (text.length <= MAX_NOTES) return text;
  // Never end on half of a character that takes two UTF-16 units.
  return `${text.slice(0, MAX_NOTES - 1).replace(/[\uD800-\uDBFF]$/, '')}…`;
}

/**
 * Nothing is downloaded or installed unless the user asks for it; only the version check is automatic.
 * Installing is a quit that ends differently: `install` quits the usual way (every page leaves, and
 * asks where it asks), and `installIfAsked` starts the installer once the backend has stopped, so
 * the sidecar's files are no longer locked. Phase 'installing' is what marks such a quit.
 */
function createUpdater({ autoUpdater, mode, quit, relaunch, notify }) {
  let state = {
    mode,
    phase: 'idle',
    version: null,
    releaseNotes: null,
    percent: 0,
    error: null,
  };
  const set = (patch) => {
    state = { ...state, ...patch };
    notify(state);
  };

  if (mode !== 'off') {
    autoUpdater.autoDownload = false;
    autoUpdater.autoInstallOnAppQuit = false;
    // Only changed blocks are downloaded (NSIS, AppImage). When that cannot work (no cached old
    // installer, no published blockmap, a proxy dropping Range), electron-updater logs
    // "Cannot download differentially, fallback to full download" and fetches the whole file;
    // either way the result must match the feed's sha512 before it is installed.
    // Each changed block is its own Range request, and electron-updater reads whatever comes back.
    // A proxy that drops Range would send the whole installer for every block (166 times for a
    // typical update) before the checksum fails; stop at the headers so it falls back right away.
    const executor = autoUpdater.httpExecutor;
    const createRequest = executor.createRequest.bind(executor);
    executor.createRequest = (options, callback) => {
      const request = createRequest(options, (response) => {
        const ranged = options.headers?.range || options.headers?.Range;
        if (!ranged || response.statusCode !== 200) return callback(response);
        console.error('XUNTU_UPDATE_ERR Range ignored, falling back to a full download');
        request.abort();
        request.emit('error', new Error('Range request answered with the whole file'));
      });
      return request;
    };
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
            ? {
                phase: 'available',
                version: result.updateInfo.version,
                releaseNotes: normalizeReleaseNotes(result.updateInfo.releaseNotes),
              }
            : { phase: 'latest', version: null, releaseNotes: null },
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

    install() {
      if (mode !== 'auto' || state.phase !== 'ready') return;
      set({ phase: 'installing' });
      quit();
    },

    /** A page kept its window, which calls off the quit, and the install with it. */
    stayed() {
      if (state.phase === 'installing') set({ phase: 'ready' });
    },

    /** The backend has stopped and the app is about to exit. */
    installIfAsked() {
      if (state.phase !== 'installing') return;
      try {
        autoUpdater.quitAndInstall(true, true);
      } catch (error) {
        console.error('XUNTU_UPDATE_ERR', error?.message || error);
        relaunch();
      }
    },
  };
}

module.exports = { createUpdater, resolveUpdateMode };
