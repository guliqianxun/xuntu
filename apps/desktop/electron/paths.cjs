'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const LEGACY_TAURI_IDENTIFIER = 'io.xuntu.desktop';
const DEFAULT_APP_DIR_NAME = 'xuntu';

const SIDECAR_CSP =
  "default-src 'self'; " +
  "script-src 'self'; " +
  "style-src 'self' 'unsafe-inline'; " +
  "img-src 'self' data: blob:; " +
  "font-src 'self' data:; " +
  "connect-src 'self'; " +
  "worker-src 'self' blob:; " +
  "object-src 'none'; " +
  "base-uri 'self'; " +
  "frame-ancestors 'none'";

function sidecarExeName(platform = process.platform) {
  return platform === 'win32' ? 'xuntu-sidecar.exe' : 'xuntu-sidecar';
}

function getLocalDataBase({ platform = process.platform, env = process.env, homedir = os.homedir() } = {}) {
  const pathLib = platform === 'win32' ? path.win32 : path.posix;
  if (platform === 'win32') {
    return env.LOCALAPPDATA || pathLib.join(homedir, 'AppData', 'Local');
  }
  if (platform === 'darwin') {
    return pathLib.join(homedir, 'Library', 'Application Support');
  }
  return env.XDG_DATA_HOME || pathLib.join(homedir, '.local', 'share');
}

/**
 * Resolve Xuntu's persistent data & library directories.
 * Preserves any existing Tauri alpha directory (`io.xuntu.desktop/data/xuntu.sqlite3`)
 * so upgrading users never lose their library.
 */
function resolveDataRoots({
  platform = process.platform,
  env = process.env,
  homedir = os.homedir(),
  existsSync = fs.existsSync,
} = {}) {
  const pathLib = platform === 'win32' ? path.win32 : path.posix;

  if (env.XUNTU_DATA) {
    const dataDir = env.XUNTU_DATA;
    const libraryDir = env.XUNTU_LIBRARY || pathLib.join(pathLib.dirname(dataDir), 'library');
    return { dataDir, libraryDir, legacyMigrated: false };
  }

  const localBase = getLocalDataBase({ platform, env, homedir });
  const defaultRoot = pathLib.join(localBase, DEFAULT_APP_DIR_NAME);
  const legacyRoot = pathLib.join(localBase, LEGACY_TAURI_IDENTIFIER);

  const defaultDb = pathLib.join(defaultRoot, 'data', 'xuntu.sqlite3');
  const legacyDb = pathLib.join(legacyRoot, 'data', 'xuntu.sqlite3');

  const useLegacy = !existsSync(defaultDb) && existsSync(legacyDb);
  const activeRoot = useLegacy ? legacyRoot : defaultRoot;
  const dataDir = pathLib.join(activeRoot, 'data');
  const libraryDir = env.XUNTU_LIBRARY || pathLib.join(activeRoot, 'library');

  return { dataDir, libraryDir, legacyMigrated: useLegacy };
}

function isRegularFile(candidate) {
  try {
    return fs.statSync(candidate).isFile();
  } catch {
    return false;
  }
}

/**
 * Locate the bundled or dev `xuntu-sidecar` binary across Windows, macOS, and Linux layouts.
 */
function resolveSidecarBinary({
  platform = process.platform,
  env = process.env,
  resourcesPath = process.resourcesPath || '',
  appPath = '',
  execPath = process.execPath || '',
  isFile = isRegularFile,
} = {}) {
  const pathLib = platform === 'win32' ? path.win32 : path.posix;
  const exeName = sidecarExeName(platform);

  if (env.XUNTU_SIDECAR_BIN && isFile(env.XUNTU_SIDECAR_BIN)) {
    return { path: env.XUNTU_SIDECAR_BIN, candidates: [env.XUNTU_SIDECAR_BIN] };
  }

  const candidates = [];
  if (resourcesPath) {
    candidates.push(pathLib.join(resourcesPath, 'sidecar', exeName));
    candidates.push(pathLib.join(resourcesPath, exeName));
  }
  if (execPath) {
    const execDir = pathLib.dirname(execPath);
    candidates.push(pathLib.join(execDir, 'sidecar', exeName));
  }
  if (appPath) {
    candidates.push(pathLib.join(appPath, 'sidecar', exeName));
  }
  if (platform === 'linux') {
    candidates.push(pathLib.join('/usr/lib/xuntu/sidecar', exeName));
    candidates.push(pathLib.join('/usr/lib/xuntu-desktop/sidecar', exeName));
  }

  for (const candidate of candidates) {
    if (isFile(candidate)) {
      return { path: candidate, candidates };
    }
  }
  return { path: null, candidates };
}

/**
 * Classify a navigation target for security enforcement.
 * Returns 'allow' | 'external' | 'deny'.
 */
function classifyNavigation(targetUrl, allowedOrigin, splashUrl) {
  if (!targetUrl || typeof targetUrl !== 'string') return 'deny';
  let parsed;
  try {
    parsed = new URL(targetUrl);
  } catch {
    return 'deny';
  }

  if (splashUrl) {
    try {
      const parsedSplash = new URL(splashUrl);
      if (parsed.protocol === 'file:' && parsed.pathname === parsedSplash.pathname) {
        return 'allow';
      }
    } catch {
      // Ignore malformed splash URL
    }
  }

  if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
    if (allowedOrigin && parsed.origin === allowedOrigin) {
      return 'allow';
    }
    return 'external';
  }

  return 'deny';
}

function shouldUseWaylandHint(platform = process.platform, env = process.env) {
  if (platform !== 'linux') return false;
  if (env.XUNTU_ELECTRON_OZONE === 'x11') return false;
  return Boolean(env.WAYLAND_DISPLAY || env.XDG_SESSION_TYPE === 'wayland');
}

module.exports = {
  DEFAULT_APP_DIR_NAME,
  LEGACY_TAURI_IDENTIFIER,
  SIDECAR_CSP,
  classifyNavigation,
  getLocalDataBase,
  resolveDataRoots,
  resolveSidecarBinary,
  shouldUseWaylandHint,
  sidecarExeName,
};
