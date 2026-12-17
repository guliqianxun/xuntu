'use strict';

const { contextBridge, ipcRenderer } = require('electron');

// Read-only runtime marker plus the updater. No arguments cross this bridge:
// the renderer can only ask for the next step, never say what to download or run.
contextBridge.exposeInMainWorld(
  '__XUNTU_DESKTOP__',
  Object.freeze({
    runtime: 'electron',
    platform: process.platform,
    arch: process.arch,
    updates: Object.freeze({
      getState: () => ipcRenderer.invoke('updates:state'),
      check: () => ipcRenderer.invoke('updates:check'),
      download: () => ipcRenderer.invoke('updates:download'),
      install: () => ipcRenderer.invoke('updates:install'),
      onChange: (listener) => {
        const handler = (_event, state) => listener(state);
        ipcRenderer.on('updates:changed', handler);
        return () => ipcRenderer.removeListener('updates:changed', handler);
      },
    }),
  }),
);
