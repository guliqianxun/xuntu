export const ONBOARDING_SEEN_KEY = 'xuntu:onboarding-seen@1';
export const OPEN_ONBOARDING_EVENT = 'xuntu:open-onboarding';
export const OPEN_LIBRARY_ACTION_EVENT = 'xuntu:library-action';

export type OnboardingAction =
  'open_rss' | 'open_batch_import' | 'open_zotero' | 'open_models' | 'open_usage';

export type OnboardingQuickAction = {
  id: OnboardingAction;
  label: string;
};

export type OnboardingStep = {
  id: string;
  shortLabel: string;
  eyebrow: string;
  title: string;
  summary: string;
  points: { lead: string; detail: string }[];
  note?: string;
  actions: OnboardingQuickAction[];
};

export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
  {
    id: 'inbox',
    shortLabel: '订阅筛源',
    eyebrow: '第 1 步 · 先筛再存',
    title: '在订阅信箱刷资讯，只把值得读的送进精读库',
    summary: '订阅信箱与文献库相互独立，避免每天涌入的新论文和动态把精读列表塞满。',
    points: [
      {
        lead: '内置热榜与订阅源',
        detail: '支持 RSS / Atom / OPML 导入，以及 Hugging Face 与 GitHub 日周热榜定时拉取。',
      },
      {
        lead: '轻量筛选流',
        detail: '按未读、收藏、待跟进与到期提醒快速扫一遍，支持查看详情预览后再做决定。',
      },
      {
        lead: '一键入库精读',
        detail: '看到值得细读的条目点击「入库精读」，自动下载 PDF 或生成不可变网页快照。',
      },
    ],
    actions: [{ id: 'open_rss', label: '前往订阅信箱' }],
  },
  {
    id: 'ingest',
    shortLabel: '入库归类',
    eyebrow: '第 2 步 · 批量导入与整理',
    title: '开题资料一次导齐，选中即可拖拽归入分类',
    summary: '本地 PDF、网页链接、DOI / arXiv 编号与 Zotero 文献库都能放进同一个本地目录管理。',
    points: [
      {
        lead: '多选上传与混合批量导入',
        detail:
          '顶部「上传文档」支持多选本地 PDF；「导入 ▾ → 批量导入」支持同时拖入 PDF 并粘贴多行链接 / DOI / arXiv，自动归入指定或新建分类。',
      },
      {
        lead: 'Shift 连选 + 拖拽归类',
        detail:
          '在文献列表按住 Shift 点击勾选框连续框选，拖动任意选中行或底部「⋮⋮ 已选 N 篇」手柄丢进左侧「我的分类」即可归类。',
      },
      {
        lead: '只读兼容 Zotero',
        detail:
          '支持读取本地 Zotero 目录导入题录、分类树与已有批注，且绝不改动你原来的 Zotero 数据库。',
      },
    ],
    actions: [
      { id: 'open_batch_import', label: '打开批量导入' },
      { id: 'open_zotero', label: '导入 Zotero' },
    ],
  },
  {
    id: 'read',
    shortLabel: '双模态精读',
    eyebrow: '第 3 步 · 读原文，边读边记',
    title: 'PDF 与网页统一精读，每条结论都锁回原话与页码',
    summary: '打开文档先只见原文；需要时再打开侧栏，看章节、图表公式、标注和笔记。',
    points: [
      {
        lead: '选中就能「译 / 查」',
        detail:
          '在 PDF 或网页正文里选中一段，就能结合上下文翻译（译），或查它在本文、全库和以往批注里的出处（查）。译文出来后，点结果卡片里的「留」，就存成一条带译文批注的高亮。',
      },
      {
        lead: '高亮、朱批与锁定出处',
        detail:
          '高亮可以随时增删改；右键高亮可标「✗ 错 / ？ 疑」写朱批；关键证据可以锁定出处，之后再改高亮也不受影响。',
      },
      {
        lead: '笔记与科研助手「寻之」',
        detail:
          '想法记在侧栏的「笔记」里，需要时再换成白板或论点框架来整理。按 Ctrl/⌘ + J 可唤出「寻之」，它要写入的内容都会先给你看，你确认后才执行。',
      },
    ],
    note: '全程本地优先：不配置 AI 也能完整使用阅读、标注、本地查出处、分类与导出；需要翻译、VLM 解析或「寻之」时再到设置里填入 API Key。',
    actions: [{ id: 'open_models', label: '配置 AI 模型（可选）' }],
  },
  {
    id: 'export',
    shortLabel: '溯源导出',
    eyebrow: '第 4 步 · 一键带走与本机反馈',
    title: '读完一键带出处带走，整库数据始终属于你自己',
    summary: '笔记、高亮、裁图与 BibTeX 随时可导出到外部写作工具，绝不把知识锁死在软件里。',
    points: [
      {
        lead: '阅读器顶栏一键带溯源导出',
        detail:
          '在 PDF 或网页阅读器右上角「更多工具 ⋯」中，可直接导出带页码与原话的 Markdown / JSON、Obsidian 资源包（.zip）、Word 图文报告（.docx）与离线 HTML。',
      },
      {
        lead: 'BibTeX 与多篇对比矩阵',
        detail:
          '文献行菜单「⋯」或底部批量工具条支持一键复制 / 下载 .bib；勾选 2 篇以上文献可送入「馆藏中心 → 多篇对比」生成横向对比表。',
      },
      {
        lead: '跨机备份与脱敏使用反馈',
        detail:
          '整库支持跨机迁移包导出；「馆藏中心 → 使用习惯」仅存本机，内测期间欢迎预览并导出不含任何论文内容的脱敏反馈包。',
      },
    ],
    actions: [{ id: 'open_usage', label: '查看使用习惯与反馈导出' }],
  },
];

export const ONBOARDING_SHORTCUTS: readonly { keys: string; desc: string }[] = [
  { keys: '/ 或 Ctrl/⌘ + K', desc: '快速聚焦文献库搜索框' },
  { keys: 'Shift + 点击勾选框', desc: '连续框选文献并整批拖入左侧分类' },
  { keys: 'Ctrl/⌘ + J', desc: '打开或收起科研助手「寻之」' },
  { keys: '选中正文', desc: '弹出高亮颜色与「译 / 查」；译文出来后点「留」，存成高亮' },
  { keys: '右键高亮', desc: '改颜色、写朱批（✗ 错 / ？ 疑）或关联到框架' },
  { keys: 'Esc', desc: '取消当前多选或关闭浮层' },
];

type MinimalStorage = Pick<Storage, 'getItem' | 'setItem'>;

export function hasSeenOnboarding(storage?: MinimalStorage | null): boolean {
  try {
    return storage?.getItem(ONBOARDING_SEEN_KEY) === '1';
  } catch {
    return false;
  }
}

export function markOnboardingSeen(storage?: MinimalStorage | null): void {
  try {
    storage?.setItem(ONBOARDING_SEEN_KEY, '1');
  } catch {
    // Ignore storage quota or privacy-mode access errors.
  }
}

export function shouldAutoOpenOnboarding({
  papersLoaded,
  paperCount,
  seen,
}: {
  papersLoaded: boolean;
  paperCount: number;
  seen: boolean;
}): boolean {
  return papersLoaded && paperCount === 0 && !seen;
}
