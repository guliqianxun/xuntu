'use strict';

// Shell text before and around the web app. It follows the system language: the choice made in
// the app's settings lives in the page, which is not there yet when the splash screen is.
const ENGLISH = {
  'xuntu · 科研论文工作台': 'xuntu · Research reading workspace',
  '关于 xuntu': 'About xuntu',
  服务: 'Services',
  '隐藏 xuntu': 'Hide xuntu',
  隐藏其他: 'Hide Others',
  全部显示: 'Show All',
  '退出 xuntu': 'Quit xuntu',
  编辑: 'Edit',
  撤销: 'Undo',
  重做: 'Redo',
  剪切: 'Cut',
  拷贝: 'Copy',
  粘贴: 'Paste',
  粘贴并匹配样式: 'Paste and Match Style',
  删除: 'Delete',
  全选: 'Select All',
  视图: 'View',
  重新加载: 'Reload',
  强制重新加载: 'Force Reload',
  开发者工具: 'Developer Tools',
  实际大小: 'Actual Size',
  放大: 'Zoom In',
  缩小: 'Zoom Out',
  切换全屏: 'Toggle Full Screen',
  窗口: 'Window',
  最小化: 'Minimize',
  缩放: 'Zoom',
  前置全部窗口: 'Bring All to Front',
  关闭窗口: 'Close Window',
  '保存到…': 'Save to…',
  '未找到内置后端程序 ({0})': 'The built-in service was not found ({0})',
  '启动后端进程失败：{0}': 'The service could not be started: {0}',
  '后端服务意外退出（{0}），请检查数据目录锁或日志文件 desktop-sidecar.log。':
    'The service exited unexpectedly ({0}). Check the data folder lock or the log file desktop-sidecar.log.',
  '后端服务意外退出，请检查数据目录锁或日志文件 desktop-sidecar.log。':
    'The service exited unexpectedly. Check the data folder lock or the log file desktop-sidecar.log.',
  留下: 'Stay',
  离开: 'Leave',
  还有改动没存下: 'Some changes are not saved yet',
  '离开的话，这些改动可能会丢。': 'If you leave, these changes may be lost.',
};

const JAPANESE = {
  'xuntu · 科研论文工作台': 'xuntu · 論文精読ワークスペース',
  '关于 xuntu': 'xuntu について',
  服务: 'サービス',
  '隐藏 xuntu': 'xuntu を隠す',
  隐藏其他: 'ほかを隠す',
  全部显示: 'すべてを表示',
  '退出 xuntu': 'xuntu を終了',
  编辑: '編集',
  撤销: '取り消す',
  重做: 'やり直す',
  剪切: 'カット',
  拷贝: 'コピー',
  粘贴: 'ペースト',
  粘贴并匹配样式: 'ペーストしてスタイルを合わせる',
  删除: '削除',
  全选: 'すべてを選択',
  视图: '表示',
  重新加载: '再読み込み',
  强制重新加载: '強制的に再読み込み',
  开发者工具: 'デベロッパーツール',
  实际大小: '実際のサイズ',
  放大: '拡大',
  缩小: '縮小',
  切换全屏: 'フルスクリーンの切り替え',
  窗口: 'ウィンドウ',
  最小化: 'しまう',
  缩放: '拡大/縮小',
  前置全部窗口: 'すべてを手前に移動',
  关闭窗口: 'ウィンドウを閉じる',
  '保存到…': '保存先…',
  '未找到内置后端程序 ({0})': '内蔵サービスが見つかりません ({0})',
  '启动后端进程失败：{0}': 'サービスを起動できませんでした：{0}',
  '后端服务意外退出（{0}），请检查数据目录锁或日志文件 desktop-sidecar.log。':
    'サービスが予期せず終了しました（{0}）。データフォルダーのロックかログ desktop-sidecar.log を確認してください。',
  '后端服务意外退出，请检查数据目录锁或日志文件 desktop-sidecar.log。':
    'サービスが予期せず終了しました。データフォルダーのロックかログ desktop-sidecar.log を確認してください。',
  留下: 'とどまる',
  离开: '離れる',
  还有改动没存下: 'まだ保存されていない変更があります',
  '离开的话，这些改动可能会丢。': '離れると、これらの変更は失われる可能性があります。',
};

/** `text` in the language `locale` names (Chinese as written, otherwise Japanese or English). */
function shellText(locale, text, value = '') {
  const language = String(locale || 'zh').slice(0, 2).toLowerCase();
  const catalog = language === 'zh' ? {} : language === 'ja' ? JAPANESE : ENGLISH;
  return (catalog[text] ?? text).replace('{0}', () => value);
}

module.exports = { ENGLISH, JAPANESE, shellText };
