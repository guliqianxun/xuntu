'use strict';

const { contextBridge } = require('electron');

// Minimal read-only desktop runtime marker; zero privileged IPC is exposed to the renderer.
contextBridge.exposeInMainWorld(
  '__XUNTU_DESKTOP__',
  Object.freeze({
    runtime: 'electron',
    platform: process.platform,
    arch: process.arch,
  }),
);
