import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import Module, { createRequire } from 'node:module';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

// main.cjs runs only inside Electron. Here it runs against a stand-in that behaves the way
// Electron does when a window is closed or the app quits, and writes down what happens in order.
const require = createRequire(import.meta.url);
const MAIN = require.resolve('../electron/main.cjs');
const UPDATES = require.resolve('../electron/updates.cjs');
const ORIGIN = 'http://127.0.0.1:4321';

// macOS keeps the app when its last window closes; elsewhere that quits.
const CLOSE_QUITS = process.platform !== 'darwin';
const tick = () => new Promise((resolve) => setImmediate(resolve));
const cancellable = () => ({
  defaultPrevented: false,
  preventDefault() {
    this.defaultPrevented = true;
  },
});

async function launch({
  blocks = false,
  choice = 0,
  locale = 'zh-CN',
  updates = 'off',
  installer = 'starts',
} = {}) {
  const log = [];
  const network = {};
  const page = { blocks };
  const dialogs = [];
  const handlers = {};
  const windows = [];

  class BrowserWindow extends EventEmitter {
    static getAllWindows = () => [...windows];
    constructor() {
      super();
      this.destroyed = false;
      this.webContents = Object.assign(new EventEmitter(), {
        setWindowOpenHandler() {},
        getURL: () => ORIGIN,
        send() {},
        executeJavaScript: async () => true,
        toggleDevTools() {},
      });
      windows.push(this);
    }
    setMenuBarVisibility() {}
    loadURL() {}
    loadFile() {}
    isDestroyed = () => this.destroyed;
    isMinimized = () => false;
    show() {}
    focus() {}
    // Electron asks the page first; a page that says no shows nothing unless the app does.
    close() {
      if (page.blocks) {
        const event = cancellable();
        this.webContents.emit('will-prevent-unload', event);
        if (!event.defaultPrevented) return false;
      }
      log.push('pagehide');
      this.destroyed = true;
      windows.splice(windows.indexOf(this), 1);
      this.emit('closed');
      if (!windows.length && !quitting) app.emit('window-all-closed');
      return true;
    }
  }

  let quitting = false;
  let gone = false;
  const app = Object.assign(new EventEmitter(), {
    commandLine: { appendSwitch() {} },
    isPackaged: false,
    setAppUserModelId() {},
    setPath() {},
    getPath: () => 'appdata',
    getAppPath: () => 'app',
    getLocale: () => locale,
    requestSingleInstanceLock: () => true,
    whenReady: () => Promise.resolve(),
    relaunch: () => log.push('relaunch'),
    exit(code) {
      gone = true;
      log.push(`exit ${code}`);
    },
    // What Electron does: before-quit, then every window is closed (one that stays cancels the
    // quit), then will-quit, then the app is gone.
    quit() {
      if (gone) return;
      const before = cancellable();
      app.emit('before-quit', before);
      if (before.defaultPrevented) return;
      quitting = true;
      for (const win of [...windows]) {
        if (!win.close()) {
          quitting = false;
          return;
        }
      }
      const will = cancellable();
      app.emit('will-quit', will);
      if (will.defaultPrevented) return;
      gone = true;
      log.push('quit');
    },
  });

  const sidecar = Object.assign(new EventEmitter(), {
    exitCode: null,
    killed: false,
    pid: 1,
    stdout: new PassThrough(),
    stderr: new PassThrough(),
    stdin: {
      end() {
        log.push('stop');
        sidecar.exitCode = 0;
        setImmediate(() => sidecar.emit('exit', 0));
      },
    },
  });

  const autoUpdater = Object.assign(new EventEmitter(), {
    httpExecutor: { createRequest() {} },
    checkForUpdates: async () => ({ isUpdateAvailable: true, updateInfo: { version: '9.9.9' } }),
    downloadUpdate: async () => {},
    // What electron-updater 6.8 does: start the installer, then quit on the next turn. Or the ways
    // that can fail: an error event, a throw, returning without starting anything, or an installer
    // that could not be spawned, which electron-updater hears a moment later (after its own
    // fallbacks, such as asking for elevation, have had their turn).
    quitAndInstall: () => {
      log.push('install');
      if (installer === 'starts') setImmediate(() => app.quit());
      if (installer === 'errors') autoUpdater.emit('error', new Error('installer missing'));
      if (installer === 'throws') throw new Error('installer could not start');
      if (installer === 'fails to spawn') {
        process.nextTick(() => autoUpdater.emit('error', new Error('spawn EPERM')));
        setImmediate(() => app.quit());
      }
    },
  });

  const fakes = {
    electron: {
      app,
      BrowserWindow,
      Menu: { setApplicationMenu() {}, buildFromTemplate: (template) => template },
      dialog: {
        showMessageBoxSync: (_win, options) => {
          dialogs.push(options);
          return choice;
        },
      },
      ipcMain: { handle: (channel, handler) => (handlers[channel] = handler) },
      session: {
        defaultSession: {
          setPermissionRequestHandler() {},
          on() {},
          // Electron's network events, by name: the test plays a request through them.
          webRequest: new Proxy({}, { get: (_, name) => (listener) => (network[name] = listener) }),
        },
      },
      shell: { openExternal() {} },
    },
    'node:child_process': { spawn: () => sidecar, execFile: (_cmd, _args, _opts, done) => done() },
    'electron-updater': { autoUpdater },
  };

  const load = Module._load;
  Module._load = function (request, ...rest) {
    return Object.hasOwn(fakes, request) ? fakes[request] : load.call(this, request, ...rest);
  };
  process.env.XUNTU_SIDECAR_BIN = fileURLToPath(import.meta.url);
  process.env.XUNTU_DATA = 'data';
  delete require.cache[MAIN];
  delete require.cache[UPDATES];
  require(UPDATES).resolveUpdateMode = () => updates;
  const signals = ['SIGINT', 'SIGTERM'].map((name) => [name, process.listeners(name)]);
  try {
    require(MAIN);
    await tick(); // the app is ready, the updater is set up
  } finally {
    Module._load = load;
    // Each load adds its own; the tests do not send signals.
    for (const [name, had] of signals) {
      for (const listener of process.listeners(name)) {
        if (!had.includes(listener)) process.removeListener(name, listener);
      }
    }
  }
  sidecar.stdout.write(`XUNTU_READY ${ORIGIN}/__desktop_auth?token=x\n`);
  await tick();

  const sender = { senderFrame: { origin: ORIGIN } };
  const updater = (step) => handlers[`updates:${step}`](sender);
  // Long enough for the backend to be stopped when nothing holds it.
  const settle = () => new Promise((resolve) => setTimeout(resolve, 500));
  return { app, dialogs, log, network, page, settle, updater, windows };
}

test('a page that asks before it is left gets a dialog in the system language (#89)', async () => {
  const expected = {
    'zh-CN': ['留下', '离开'],
    'en-US': ['Stay', 'Leave'],
    ja: ['とどまる', '離れる'],
  };
  for (const [locale, buttons] of Object.entries(expected)) {
    const { dialogs, windows } = await launch({ blocks: true, choice: 0, locale });
    windows[0].close();
    assert.equal(dialogs.length, 1, locale);
    assert.deepEqual(dialogs[0].buttons, buttons, locale);
    assert.equal(dialogs[0].defaultId, 0, 'Enter stays');
    assert.equal(dialogs[0].cancelId, 0, 'closing the dialog itself stays');
    assert.ok(dialogs[0].message && dialogs[0].detail, locale);
  }
});

test('closing a window: stay keeps it open, leave closes it, nothing to save closes it unasked (#89)', async () => {
  const stay = await launch({ blocks: true, choice: 0 });
  stay.windows[0].close();
  await stay.settle();
  assert.equal(stay.windows.length, 1);
  assert.deepEqual(stay.log, []);

  const leave = await launch({ blocks: true, choice: 1 });
  leave.windows[0].close();
  await leave.settle();
  assert.equal(leave.windows.length, 0);
  const closed = CLOSE_QUITS ? ['pagehide', 'stop', 'quit'] : ['pagehide'];
  assert.deepEqual(leave.log, closed);

  const quiet = await launch();
  quiet.windows[0].close();
  await quiet.settle();
  assert.equal(quiet.dialogs.length, 0);
  assert.deepEqual(quiet.log, closed);
});

test('quitting leaves every window before the backend stops; a window that stays cancels it (#89)', async () => {
  const quiet = await launch();
  quiet.app.quit();
  await quiet.settle();
  assert.equal(quiet.dialogs.length, 0);
  assert.deepEqual(quiet.log, ['pagehide', 'stop', 'quit']);

  const stay = await launch({ blocks: true, choice: 0 });
  stay.app.quit();
  await stay.settle();
  assert.equal(stay.dialogs.length, 1);
  assert.equal(stay.windows.length, 1);
  assert.deepEqual(stay.log, [], 'the backend keeps running');

  const leave = await launch({ blocks: true, choice: 1 });
  leave.app.quit();
  await leave.settle();
  assert.deepEqual(leave.log, ['pagehide', 'stop', 'quit'], 'the last save goes out before the stop');
});

test('installing an update leaves the windows first; a page that stays keeps it ready to install (#89)', async () => {
  const ready = async (options) => {
    const run = await launch({ ...options, updates: 'auto' });
    await run.updater('check');
    await run.updater('download');
    assert.equal((await run.updater('state')).phase, 'ready');
    return run;
  };

  const quiet = await ready();
  quiet.app.once('before-quit', () => quiet.log.push('before-quit'));
  await quiet.updater('install');
  await quiet.settle();
  assert.equal(quiet.dialogs.length, 0);
  assert.deepEqual(
    quiet.log,
    ['before-quit', 'pagehide', 'stop', 'install', 'quit'],
    'installing is a quit that starts the installer once the backend has stopped',
  );

  const stay = await ready({ blocks: true, choice: 0 });
  await stay.updater('install');
  await stay.settle();
  assert.equal(stay.dialogs.length, 1);
  assert.equal(stay.windows.length, 1);
  assert.deepEqual(stay.log, [], 'the backend keeps running, nothing is installed');
  assert.equal((await stay.updater('state')).phase, 'ready');
  stay.page.blocks = false; // saved since: the window closes as usual
  stay.windows[0].close();
  await stay.settle();
  assert.deepEqual(stay.log, CLOSE_QUITS ? ['pagehide', 'stop', 'quit'] : ['pagehide']);

  const leave = await ready({ blocks: true, choice: 1 });
  await leave.updater('install');
  await leave.settle();
  assert.deepEqual(leave.log, ['pagehide', 'stop', 'install', 'quit']);
});

test('after staying for an install, a plain quit installs nothing (#90)', async () => {
  const run = await launch({ blocks: true, choice: 0, updates: 'auto' });
  await run.updater('check');
  await run.updater('download');
  await run.updater('install');
  await run.settle();
  assert.equal((await run.updater('state')).phase, 'ready');
  run.page.blocks = false;
  run.app.quit();
  await run.settle();
  assert.deepEqual(run.log, ['pagehide', 'stop', 'quit'], 'no installer');
});

test('an installer that does not start never leaves an app without windows behind (#90)', async () => {
  const ended = {
    errors: ['relaunch', 'exit 0'],
    throws: ['relaunch', 'exit 0'],
    'does nothing': ['quit'],
    // relaunch has to come before the app quits
    'fails to spawn': ['relaunch', 'exit 0'],
  };
  for (const [installer, end] of Object.entries(ended)) {
    const run = await launch({ updates: 'auto', installer });
    await run.updater('check');
    await run.updater('download');
    await Promise.resolve(run.updater('install')).catch(() => {});
    await run.settle();
    assert.deepEqual(run.log, ['pagehide', 'stop', 'install', ...end], installer);
  }
});

test('the backend stops only once the save a closing page sent has landed (#89)', async () => {
  // Seen in a real window on a busy machine: the save reached the network up to 85 ms after the
  // windows were gone, and a connection made after the backend stopped listening was refused.
  const run = await launch();
  const save = { id: 7, method: 'PATCH', url: `${ORIGIN}/api/topic-spaces/s` };
  run.app.quit();
  await new Promise((resolve) => setTimeout(resolve, 80));
  run.network.onSendHeaders?.(save);
  await run.settle();
  assert.deepEqual(run.log, ['pagehide'], 'held while the save is on its way');
  run.network.onCompleted?.(save);
  await run.settle();
  assert.deepEqual(run.log, ['pagehide', 'stop', 'quit']);

  const failed = await launch();
  failed.app.quit();
  failed.network.onSendHeaders?.(save);
  failed.network.onErrorOccurred?.(save);
  failed.network.onSendHeaders?.({ ...save, id: 8, method: 'GET' }); // a read is not waited for
  await failed.settle();
  assert.deepEqual(failed.log, ['pagehide', 'stop', 'quit']);
});

test('quitting again while the backend stops waits for it too, and opens no window (#89)', async () => {
  const twice = await launch();
  twice.app.quit();
  twice.app.quit();
  await twice.settle();
  assert.deepEqual(twice.log, ['pagehide', 'stop', 'quit']);

  const reopened = await launch();
  reopened.app.quit();
  reopened.app.emit('activate'); // the Dock icon
  reopened.app.emit('second-instance'); // started again
  await reopened.settle();
  assert.equal(reopened.windows.length, 0, 'no window on a backend that is stopping');
  assert.deepEqual(reopened.log, ['pagehide', 'stop', 'quit']);

  const installing = await launch({ updates: 'auto' });
  await installing.updater('check');
  await installing.updater('download');
  const install = installing.updater('install');
  await tick();
  installing.app.quit(); // the backend is stopping for the installer
  await install;
  await installing.settle();
  assert.deepEqual(installing.log, ['pagehide', 'stop', 'install', 'quit']);
});
