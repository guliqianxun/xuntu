'use strict';

const { app, BrowserWindow, Menu, ipcMain, session, shell } = require('electron');
const { spawn, execFile } = require('node:child_process');
const path = require('node:path');
const readline = require('node:readline');
const { pathToFileURL } = require('node:url');

const {
  SIDECAR_CSP,
  classifyNavigation,
  resolveDataRoots,
  resolveSidecarBinary,
  shouldUseWaylandHint,
} = require('./paths.cjs');
const { shellText } = require('./text.cjs');
const { createUpdater, resolveUpdateMode } = require('./updates.cjs');

const t = (text, value) => shellText(app.getLocale(), text, value);

const APP_ID = 'io.xuntu.desktop';
const WINDOW_TITLE = 'xuntu · 科研论文工作台';
const SMOKE_EXIT_ON_READY = process.env.XUNTU_SMOKE_EXIT_ON_READY === '1';
const UPDATE_CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000;

// Configure Linux Wayland + Chinese IME (fcitx5/ibus) cleanly when running in a Wayland session.
if (shouldUseWaylandHint(process.platform, process.env)) {
  app.commandLine.appendSwitch('ozone-platform-hint', 'auto');
  app.commandLine.appendSwitch('enable-wayland-ime');
  app.commandLine.appendSwitch('enable-features', 'WaylandWindowDecorations');
}

if (process.platform === 'win32') {
  app.setAppUserModelId(APP_ID);
}

// Keep Electron's Chromium cache strictly separate from Xuntu's persistent data/library directories.
app.setPath('userData', path.join(app.getPath('appData'), 'xuntu-desktop-shell'));

const gotSingleInstanceLock = SMOKE_EXIT_ON_READY || app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
}

const splashFilePath = path.join(__dirname, '..', 'splash', 'index.html');
const splashUrl = pathToFileURL(splashFilePath).href;

let mainWindow = null;
let sidecarChild = null;
let sidecarReadyUrl = null;
let sidecarOrigin = null;
let splashErrorMessage = null;
let isShuttingDown = false;
let shutdownPromise = null;

function resolveWindowIcon() {
  const iconsDir = path.join(__dirname, '..', 'build', 'icons');
  if (process.platform === 'win32') {
    return path.join(iconsDir, 'icon.ico');
  }
  return path.join(iconsDir, '512x512.png');
}

function sendErrorToSplash(win, message) {
  if (!win || win.isDestroyed()) return;
  const encoded = JSON.stringify(message);
  win.webContents
    .executeJavaScript(
      `window.__pendingError = ${encoded}; if (window.__showError) window.__showError(${encoded});`,
      true,
    )
    .catch(() => {
      // Ignore if window closed mid-load.
    });
}

function reportSplashError(message) {
  splashErrorMessage = message;
  if (mainWindow && !mainWindow.isDestroyed()) {
    const currentUrl = mainWindow.webContents.getURL();
    if (!currentUrl || currentUrl.startsWith('file:')) {
      sendErrorToSplash(mainWindow, message);
    }
  }
}

function buildApplicationMenu() {
  if (process.platform !== 'darwin') {
    Menu.setApplicationMenu(null);
    return;
  }

  const template = [
    {
      label: app.name,
      submenu: [
        { role: 'about', label: t('关于 xuntu') },
        { type: 'separator' },
        { role: 'services', label: t('服务') },
        { type: 'separator' },
        { role: 'hide', label: t('隐藏 xuntu') },
        { role: 'hideOthers', label: t('隐藏其他') },
        { role: 'unhide', label: t('全部显示') },
        { type: 'separator' },
        { role: 'quit', label: t('退出 xuntu') },
      ],
    },
    {
      label: t('编辑'),
      submenu: [
        { role: 'undo', label: t('撤销') },
        { role: 'redo', label: t('重做') },
        { type: 'separator' },
        { role: 'cut', label: t('剪切') },
        { role: 'copy', label: t('拷贝') },
        { role: 'paste', label: t('粘贴') },
        { role: 'pasteAndMatchStyle', label: t('粘贴并匹配样式') },
        { role: 'delete', label: t('删除') },
        { role: 'selectAll', label: t('全选') },
      ],
    },
    {
      label: t('视图'),
      submenu: [
        { role: 'reload', label: t('重新加载') },
        { role: 'forceReload', label: t('强制重新加载') },
        { role: 'toggleDevTools', label: t('开发者工具') },
        { type: 'separator' },
        { role: 'resetZoom', label: t('实际大小') },
        { role: 'zoomIn', label: t('放大') },
        { role: 'zoomOut', label: t('缩小') },
        { type: 'separator' },
        { role: 'togglefullscreen', label: t('切换全屏') },
      ],
    },
    {
      label: t('窗口'),
      submenu: [
        { role: 'minimize', label: t('最小化') },
        { role: 'zoom', label: t('缩放') },
        { type: 'separator' },
        { role: 'front', label: t('前置全部窗口') },
        { role: 'close', label: t('关闭窗口') },
      ],
    },
  ];

  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function installSecurityHeaders() {
  session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    let origin = '';
    if (details.requestingUrl) {
      try {
        origin = new URL(details.requestingUrl).origin;
      } catch {
        origin = '';
      }
    }
    const allowed =
      Boolean(sidecarOrigin) &&
      origin === sidecarOrigin &&
      (permission === 'clipboard-sanitized-write' ||
        permission === 'clipboard-read' ||
        permission === 'fullscreen');
    callback(allowed);
  });

  // Without a title the save dialog shows the page's blob: address.
  session.defaultSession.on('will-download', (_event, item) => {
    item.setSaveDialogOptions({ title: t('保存到…') });
  });

  session.defaultSession.webRequest.onHeadersReceived((details, callback) => {
    if (!sidecarOrigin || !details.url.startsWith(sidecarOrigin)) {
      callback({ responseHeaders: details.responseHeaders });
      return;
    }
    const headers = { ...details.responseHeaders };
    // Preserve response headers and enforce strict desktop CSP matching our security baseline.
    delete headers['content-security-policy'];
    delete headers['Content-Security-Policy'];
    headers['Content-Security-Policy'] = [SIDECAR_CSP];
    callback({ responseHeaders: headers });
  });
}

function createMainWindow() {
  const win = new BrowserWindow({
    title: t(WINDOW_TITLE),
    width: 1380,
    height: 880,
    minWidth: 960,
    minHeight: 640,
    show: !SMOKE_EXIT_ON_READY,
    autoHideMenuBar: process.platform !== 'darwin',
    backgroundColor: '#f4f6f3',
    icon: process.platform === 'darwin' ? undefined : resolveWindowIcon(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
      spellcheck: false,
    },
  });

  if (process.platform !== 'darwin') {
    win.setMenuBarVisibility(false);
  }

  win.webContents.setWindowOpenHandler(({ url }) => {
    const decision = classifyNavigation(url, sidecarOrigin, splashUrl);
    if (decision === 'external') {
      void shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  win.webContents.on('will-navigate', (event, url) => {
    const decision = classifyNavigation(url, sidecarOrigin, splashUrl);
    if (decision === 'allow') return;
    event.preventDefault();
    if (decision === 'external') {
      void shell.openExternal(url);
    }
  });

  // Allow DevTools toggle via F12 / Ctrl+Shift+I even without a visible Windows/Linux menu bar.
  win.webContents.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown') return;
    const isF12 = input.key === 'F12';
    const isCtrlShiftI =
      (input.control || input.meta) && input.shift && input.key.toLowerCase() === 'i';
    if (isF12 || isCtrlShiftI) {
      event.preventDefault();
      win.webContents.toggleDevTools();
    }
  });

  win.webContents.on('did-finish-load', () => {
    const loadedUrl = win.webContents.getURL();
    if (loadedUrl.startsWith('file:') && splashErrorMessage) {
      sendErrorToSplash(win, splashErrorMessage);
    }
    if (SMOKE_EXIT_ON_READY && sidecarOrigin && loadedUrl.startsWith(sidecarOrigin)) {
      win.webContents
        .executeJavaScript(
          "Boolean(document.getElementById('root')) && window.__XUNTU_DESKTOP__?.runtime === 'electron'",
          true,
        )
        .then((ok) => {
          console.log(`XUNTU_ELECTRON_SMOKE_OK=${ok}`);
          shutdownSidecar().finally(() => app.exit(ok ? 0 : 1));
        })
        .catch((err) => {
          console.error('XUNTU_ELECTRON_SMOKE_ERR', err);
          shutdownSidecar().finally(() => app.exit(1));
        });
    }
  });

  win.on('closed', () => {
    if (mainWindow === win) {
      mainWindow = null;
    }
  });

  mainWindow = win;

  if (sidecarOrigin) {
    // Re-opening after macOS Dock click: session cookie is already set on defaultSession.
    void win.loadURL(`${sidecarOrigin}/`);
  } else {
    void win.loadFile(splashFilePath);
  }

  return win;
}

function forceTerminateChild(child) {
  if (!child || child.exitCode !== null || child.killed) return Promise.resolve();
  if (process.platform === 'win32' && child.pid) {
    return new Promise((resolve) => {
      execFile(
        'taskkill',
        ['/pid', String(child.pid), '/T', '/F'],
        { windowsHide: true },
        () => resolve(),
      );
    });
  }
  try {
    child.kill('SIGTERM');
  } catch {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const killTimer = setTimeout(() => {
      try {
        if (child.exitCode === null) child.kill('SIGKILL');
      } catch {
        // Already exited.
      }
      resolve();
    }, 600);
    child.once('exit', () => {
      clearTimeout(killTimer);
      resolve();
    });
  });
}

function shutdownSidecar() {
  if (shutdownPromise) return shutdownPromise;
  isShuttingDown = true;
  const child = sidecarChild;
  sidecarChild = null;
  if (!child || child.exitCode !== null) {
    shutdownPromise = Promise.resolve();
    return shutdownPromise;
  }

  shutdownPromise = new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };

    const deadline = setTimeout(() => {
      void forceTerminateChild(child).finally(finish);
    }, 2000);

    child.once('exit', () => {
      clearTimeout(deadline);
      finish();
    });

    // Closing stdin notifies xuntu-sidecar's --watch-stdin watchdog to run FastAPI lifespan teardown.
    try {
      child.stdin?.end();
    } catch {
      void forceTerminateChild(child).finally(() => {
        clearTimeout(deadline);
        finish();
      });
    }
  });
  return shutdownPromise;
}

function installUpdater() {
  const mode = SMOKE_EXIT_ON_READY ? 'off' : resolveUpdateMode({ isPackaged: app.isPackaged });
  const updater = createUpdater({
    autoUpdater: mode === 'off' ? null : require('electron-updater').autoUpdater,
    mode,
    stopBackend: shutdownSidecar,
    relaunch: () => {
      app.relaunch();
      app.exit(0);
    },
    notify: (state) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('updates:changed', state);
      }
    },
  });

  const handle = (channel, action) => {
    ipcMain.handle(channel, (event) => {
      // Only the workbench page itself may drive the updater.
      if (!sidecarOrigin || event.senderFrame?.origin !== sidecarOrigin) {
        throw new Error('untrusted sender');
      }
      return action();
    });
  };
  handle('updates:state', () => updater.getState());
  handle('updates:check', () => updater.check());
  handle('updates:download', () => updater.download());
  handle('updates:install', () => updater.install());

  void updater.check({ silent: true });
  setInterval(() => void updater.check({ silent: true }), UPDATE_CHECK_INTERVAL_MS).unref();
}

function startSidecar() {
  const resolved = resolveSidecarBinary({
    platform: process.platform,
    env: process.env,
    resourcesPath: process.resourcesPath,
    appPath: app.getAppPath(),
    execPath: process.execPath,
  });

  if (!resolved.path) {
    const first = resolved.candidates[0] || 'xuntu-sidecar';
    reportSplashError(t('未找到内置后端程序 ({0})', first));
    if (SMOKE_EXIT_ON_READY) {
      console.error(`XUNTU_ELECTRON_SMOKE_ERR missing sidecar (${first})`);
      app.exit(1);
    }
    return;
  }

  const { dataDir, libraryDir } = resolveDataRoots({
    platform: process.platform,
    env: process.env,
  });

  const args = [
    '--watch-stdin',
    '--require-session-token',
    '--data-dir',
    dataDir,
    '--library-dir',
    libraryDir,
  ];

  let child;
  try {
    child = spawn(resolved.path, args, {
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    });
  } catch (err) {
    reportSplashError(t('启动后端进程失败：{0}', err.message));
    return;
  }

  sidecarChild = child;
  let ready = false;
  let reportedError = false;
  const stderrTail = [];

  if (child.stderr) {
    const errReader = readline.createInterface({ input: child.stderr });
    errReader.on('line', (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      if (stderrTail.length >= 8) stderrTail.shift();
      stderrTail.push(trimmed);
    });
  }

  if (child.stdout) {
    const outReader = readline.createInterface({ input: child.stdout });
    outReader.on('line', (line) => {
      if (ready) {
        // Keep draining stdout so the sidecar pipe never blocks.
        return;
      }
      const trimmed = line.trim();
      if (trimmed.startsWith('XUNTU_READY ')) {
        const rawUrl = trimmed.slice('XUNTU_READY '.length).trim();
        try {
          const parsed = new URL(rawUrl);
          if (parsed.protocol === 'http:' && parsed.hostname === '127.0.0.1') {
            ready = true;
            sidecarReadyUrl = parsed.href;
            sidecarOrigin = parsed.origin;
            splashErrorMessage = null;
            if (mainWindow && !mainWindow.isDestroyed()) {
              void mainWindow.loadURL(sidecarReadyUrl);
            }
          }
        } catch {
          // Ignore malformed ready URL.
        }
        return;
      }
      if (trimmed.startsWith('XUNTU_ERROR ')) {
        reportedError = true;
        reportSplashError(trimmed.slice('XUNTU_ERROR '.length).trim());
      }
    });
  }

  child.on('error', (err) => {
    if (isShuttingDown) return;
    reportedError = true;
    reportSplashError(t('启动后端进程失败：{0}', err.message));
    if (SMOKE_EXIT_ON_READY) {
      console.error('XUNTU_ELECTRON_SMOKE_ERR', err.message);
      app.exit(1);
    }
  });

  child.on('exit', () => {
    if (sidecarChild === child) {
      sidecarChild = null;
    }
    if (isShuttingDown || ready || reportedError) return;
    const detail = stderrTail[stderrTail.length - 1];
    const message = detail
      ? t('后端服务意外退出（{0}），请检查数据目录锁或日志文件 desktop-sidecar.log。', detail)
      : t('后端服务意外退出，请检查数据目录锁或日志文件 desktop-sidecar.log。');
    reportSplashError(message);
    if (SMOKE_EXIT_ON_READY) {
      console.error('XUNTU_ELECTRON_SMOKE_ERR', message);
      app.exit(1);
    }
  });
}

if (gotSingleInstanceLock) {
  app.on('second-instance', () => {
    if (!mainWindow || mainWindow.isDestroyed()) {
      createMainWindow();
      return;
    }
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  });

  app.whenReady().then(() => {
    buildApplicationMenu();
    installSecurityHeaders();
    createMainWindow();
    startSidecar();
    installUpdater();

    if (SMOKE_EXIT_ON_READY) {
      setTimeout(() => {
        console.error('XUNTU_ELECTRON_SMOKE_ERR timed out waiting for app ready');
        shutdownSidecar().finally(() => app.exit(1));
      }, 30_000).unref();
    }

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        createMainWindow();
      } else if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.show();
        mainWindow.focus();
      }
    });
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') {
      app.quit();
    }
  });

  app.on('before-quit', (event) => {
    if (isShuttingDown) return;
    event.preventDefault();
    void shutdownSidecar().finally(() => {
      app.quit();
    });
  });

  for (const sig of ['SIGINT', 'SIGTERM']) {
    process.on(sig, () => {
      void shutdownSidecar().finally(() => app.quit());
    });
  }
}
