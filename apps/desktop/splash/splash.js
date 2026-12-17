'use strict';

// The splash screen follows the system language, like the shell around it (electron/text.cjs).
var TEXT = {
  en: {
    title: 'Xuntu · Truth is found on the way',
    starting: 'Starting the local service and database…',
    failed: 'The local service could not be started',
    hint: 'The built-in service did not start. Check whether the data folder is in use.',
  },
  ja: {
    title: 'Xuntu · 真理は探す道の上にある',
    starting: 'ローカルサービスとデータベースを起動しています…',
    failed: 'ローカルサービスを起動できませんでした',
    hint: '内蔵サービスを起動できませんでした。データフォルダーが使用中でないか確認してください。',
  },
  zh: {
    failed: '本地服务启动失败',
    hint: '未能启动内置后端进程，请检查数据目录是否被占用。',
  },
};
var language = String(navigator.language || 'zh').slice(0, 2);
var text = TEXT[language] || TEXT.en;
if (language !== 'zh') {
  document.documentElement.lang = text === TEXT.ja ? 'ja' : 'en';
  document.getElementById('title').textContent = text.title;
  document.getElementById('status').textContent = text.starting;
}

window.__showError = function showSplashError(message) {
  var card = document.getElementById('card');
  var title = document.getElementById('title');
  var status = document.getElementById('status');
  if (card) card.classList.add('is-error');
  if (title) title.textContent = text.failed;
  if (status) {
    status.textContent = message || text.hint;
  }
};

if (window.__pendingError) {
  window.__showError(window.__pendingError);
}
