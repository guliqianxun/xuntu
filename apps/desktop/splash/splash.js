'use strict';

window.__showError = function showSplashError(message) {
  var card = document.getElementById('card');
  var title = document.getElementById('title');
  var status = document.getElementById('status');
  if (card) card.classList.add('is-error');
  if (title) title.textContent = '本地服务启动失败';
  if (status) {
    status.textContent = message || '未能启动内置后端进程，请检查数据目录是否被占用。';
  }
};

if (window.__pendingError) {
  window.__showError(window.__pendingError);
}
