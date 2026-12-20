import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const webRoot = path.resolve(__dirname, '..');

function readWebFile(relPath) {
  return fs.readFileSync(path.join(webRoot, relPath), 'utf8');
}

const appToolbar = readWebFile('src/app/AppToolbar.tsx');
const serverSettings = readWebFile('src/app/ServerSettings.tsx');
const dataMigration = readWebFile('src/app/DataMigrationPanel.tsx');
const runtimeCache = readWebFile('src/app/runtime-cache.ts');
const taskCenterDialog = readWebFile('src/library/TaskCenterDialog.tsx');
const piAgent = readWebFile('src/agent/PiAgentDrawer.tsx');
const mainTsx = readWebFile('src/main.tsx');
const appToolbarCss = readWebFile('src/app/app-toolbar.css');

// 1. Settings modal maintains constant size and never remounts ServerSettings on tab switch
assert.match(appToolbar, /wide=\{panel === 'settings'\}/);
assert.match(appToolbar, /settingsDialog=\{panel === 'settings'\}/);
assert.equal(
  /<ServerSettings[^>]*key=/.test(appToolbar),
  false,
  'ServerSettings must not remount across section switches',
);
assert.match(
  appToolbarCss,
  /\.app-dialog\.is-settings-dialog\s*\{[\s\S]*?width:\s*min\(760px/,
  'Settings modal must keep consistent width across tabs',
);

// 2. Shell-first hydration & lazy model fetching in ServerSettings / DataMigrationPanel
assert.equal(
  serverSettings.includes('<p role="status">正在读取服务器设置…</p>'),
  false,
  'ServerSettings must render its form shell immediately instead of blanking on initial load',
);
assert.ok(
  serverSettings.includes('SHELL_DEFAULT_SETTINGS') &&
    serverSettings.includes('fetchSettingsCached'),
);
assert.equal(
  serverSettings.includes('autoFetchedRef'),
  false,
  'ServerSettings must not eagerly fetch /settings/list-models for every profile on mount',
);
assert.ok(serverSettings.includes('triggerLazyModelsFetch'));
assert.ok(dataMigration.includes('getCachedMigrationStatus'));
// E1: a backup whose only news is custom-field rows is a change, and the counts line says so.
assert.match(dataMigration, /custom_fields_updated: number;/);
assert.match(
  dataMigration,
  /if \(result\.custom_fields_updated\)\s*parts\.push\(`合并字段数据 \$\{result\.custom_fields_updated\} 条`\);/,
);
assert.match(dataMigration, /· 字段 \{importResult\.custom_fields_updated\}/);

// 3. TaskCenterDialog lives in its own lazy module and uses EntityRowCard & ModalDialog without redundant close footer
assert.ok(taskCenterDialog.includes('<EntityRowCard'));
assert.ok(taskCenterDialog.includes('<ModalDialog'));
assert.equal(
  taskCenterDialog.includes('footer={'),
  false,
  'TaskCenterDialog must not duplicate the ModalDialog header close button with a bottom footer',
);
assert.equal(
  taskCenterDialog.includes('web-job-row'),
  false,
  'TaskCenterDialog must not rely on lazy web-article-reader.css .web-job-row styles',
);
assert.equal(
  runtimeCache.includes('DataMigrationPanel'),
  false,
  'runtime-cache.ts must remain a leaf module without circular imports back into DataMigrationPanel',
);
assert.ok(
  runtimeCache.includes('settingsEpoch') && runtimeCache.includes('resetRuntimeCache'),
  'runtime-cache.ts must guard forced refreshes with monotonic epochs and provide resetRuntimeCache',
);

// 4. PiAgentDrawer defaults to new chat, caches sessions/messages, and rAF-coalesces deltas
assert.match(
  piAgent,
  /const agentCache[\s\S]*?activeSessionId:\s*null/,
  'PiAgentDrawer cache must default activeSessionId to null (new conversation)',
);
assert.ok(piAgent.includes('export function warmAgentRuntime()'));
const bootstrapStart = piAgent.indexOf('const refreshBootstrap = useCallback');
const bootstrapEnd = piAgent.indexOf('const onSettingsChanged', bootstrapStart);
const bootstrapSource = piAgent.slice(bootstrapStart, bootstrapEnd);
assert.equal(
  bootstrapSource.includes('loadSession(list[0].id)'),
  false,
  'refreshBootstrap must not automatically load an old session over new-conversation state',
);
assert.ok(
  piAgent.includes('pendingDeltaRef') && piAgent.includes('requestAnimationFrame'),
  'PiAgentDrawer must coalesce SSE delta chunks and progress history on animation frames',
);
assert.ok(
  mainTsx.includes('warmAgentRuntime'),
  'App must warm PiAgentDrawer chunk and runtime caches when idle',
);

console.log('Window shell hydration, settings continuity, task center & agent cache tests passed.');
