---
name: xuntu-ui-craft
description: Xuntu UI Craft 与现代原生 Web 交互规范（基于 GoogleChrome/modern-web-guidance 与渐进式披露原则）。设计、重构或审查 Xuntu 前端组件、菜单、弹窗与长列表时使用。
---

# Xuntu UI Craft & Modern Web Guidance

本技能将 `GoogleChrome/modern-web-guidance` 原则与 Xuntu 本地科研工作台的实际规模（600–2000+ 篇真实 Zotero 文献、单屏高信息密度）结合，作为前端改动的设计与评审基准。

## 1. 信息架构与渐进式披露（Progressive Disclosure）

1. **三域分离原则**：
   - **入库与组织**（文献库首页）：Hero 操作区只保留核心入库动作（`上传文档` + 收拢次要导入的 `导入 ▾` 菜单）。
   - **单篇精读**（阅读器）：专注于原文、高亮与阅读指南，不堆砌全局设置。
   - **跨库分析**（顶栏「分析中心」）：全局统计、健康体检、多篇对比矩阵与概念/待解问题洞察均收拢在顶栏「分析中心」。
2. **单行极简原则（Row Budget）**：
   - 文献列表单行最多直接展示 **1 个核心状态操作**（如 `补齐 PDF` 或解析进度/状态），其余低频操作（`BibTeX`、`补全题录`、`整理分类`、`合并到主体`）收拢进 `⋯` 弹出菜单；危险操作（`删除`）置于菜单底部且使用分割线 + 警示红区分。
   - **大列表共享单 Popover（O(1) DOM）**：严禁为 600+ 篇列表每行渲染一个独立 `<div popover>`。应使用全列表共享的单个 `popover="auto"` 节点，点击某行 `⋯` 时动态锚定到当前触发按钮（`anchor-name: --paper-row-active` + CSS custom property 视口钳位兜底）。
3. **上下文批量工具条（Contextual Batch Bar）**：
   - 未勾选任何条目时弱化多选框视觉存在（行悬停或键盘聚焦时显现）；一旦选中 `>= 1` 条，在视口底部浮现 `.library-batch-bar`，聚合「送入多篇对比」「批量整理分类」「批量补全题录」「批量导出 BibTeX」「批量删除」。

## 2. 现代原生 Web 平台能力优先（Zero Extra Deps）

严禁为下拉菜单、浮层定位或动画引入 Popper / Floating UI / Radix 等第三方依赖，优先使用浏览器原生基元：

1. **HTML Popover API + CSS Anchor Positioning**：
   - 对非模态浮动菜单使用原生 `popover="auto"`（或 `popoverTarget` 声明式触发），天然进入浏览器 Top Layer（免受父级 `overflow` 或 `content-visibility` 裁切），并免费获得 Esc 与点击外部自动关闭、焦点管理能力。
   - 配合 CSS Anchor Positioning：
     ```css
     @supports (anchor-name: --x) and (position-area: bottom span-left) {
       .anchored-popover {
         position-anchor: var(--target-anchor, --library-import-trigger);
         position-area: bottom span-left;
         position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
       }
     }
     @supports not ((anchor-name: --x) and (position-area: bottom span-left)) {
       .anchored-popover {
         position: fixed;
         top: var(--popover-top, 120px);
         left: var(--popover-left, 120px);
       }
     }
     ```
2. **原生 `<dialog>` + `@starting-style` + `transition-behavior: allow-discrete`**：
   - 模态弹窗一律使用 `<dialog>` + `showModal()`，在 `@media (prefers-reduced-motion: no-preference)` 下使用 `@starting-style` 与 `allow-discrete` 实现进出场过渡；在 `reduced-motion` 下退化为即时切换。
3. **排他手风琴 `<details name="...">`**：
   - 表单或长信息面板的多组折叠区优先使用原生 `<details name="group">`，无需手写展开互斥状态。
4. **长列表渲染性能 `content-visibility: auto`**：
   - 列表项（`.organized-paper-item`、`rss-entry-card`）启用：
     ```css
     content-visibility: auto;
     contain-intrinsic-size: auto 112px;
     ```
     数值取列表项的实际高度；改了字号或行内内容就重新量一次。
   - 注意：因为开启 `content-visibility: auto` 会建立布局/绘制 containment，任何弹出菜单都必须进入 Top Layer（原生 `[popover]`）或挂在列表外层，不可被卡片自身裁切。
5. **渐进增强 `document.startViewTransition`**：
   - 视图切换（如分析中心 Tab 切换）通过安全封装 `if (document.startViewTransition && !reducedMotion)` 调用；不阻塞、不报错、在不支持浏览器中直接同步更新状态。

## 3. TypeScript / React 工程约定

- 不在 `@ts-ignore` 中逃避类型检查；实验性 CSS 属性（如 React inline `style` 中的 `anchorName`）使用明确的 `CSSProperties` 断言或 DOM `style.setProperty(...)`。
- 字号只用 `tokens.css` 的三档：`--text-aux`（12px，页码、时间、计数、徽章）、`--text-ui`（13px，按钮、标签页、菜单、表单）、`--text-body`（14px，批注、笔记、摘录、译文、摘要、回答）；标题另定，界面文字不低于 12px。
- 保持原有中文字体排版对比度（统一通过 `var(--accent-solid)`、`var(--bg-app)`、`var(--surface)`、`var(--line)` 等语义变量承载主题色与纸张层次）与紧凑高可读节奏。
- 每次修改后运行 `npm run format && npm run check` 验证 ESLint、Prettier、31+ Node `.mjs` 单测、TypeScript strict 编译与 Vite 打包全绿。

## 4. 视觉注意力与层级自检规范（Perceptual Hierarchy Gate）

1. **眯眼 / 高斯模糊单主焦点检验（Squint Blur Focal Budget）**：
   - 任意单屏视图或打开的弹窗面板内，高饱和实心主按钮（`--accent-solid` / `.button.primary`）最多只允许 **≤ 1 个**。
   - 列表行操作、次级预设导入、尚未输入密钥的次要激活按钮一律降级为次级或微底色柔光按钮（`--surface-subtle` / `--accent-soft`），避免形成纵向色块墙或双主按钮抢焦点。
2. **去色灰度三层明暗海拔（Grayscale Elevation）**：
   - 严格维持三层明暗阶梯：底层画布（`--bg-app` / `--bg-canvas`）→ 常规承载面（`--surface`）→ 浮层/模态高光面（`--surface-elevated`）。
   - 严禁在组件样式中跨主题硬编码 `#fff`、`#f4f6f3` 等色值，确保纸墨浅色、暖羊皮纸与夜间精读三套主题下明暗秩序一致。
3. **留白代线（Proximity over Borders）**：
   - 严禁出现 **≥ 3 层嵌套实线/虚线框**（「卡片套虚线框再套子卡片」的线框汤）。
   - 组件内部分组、展开树与空状态引导优先通过缩进对齐、间距疏密（Proximity）与 `--surface-subtle` / `--surface-muted` 微底色建立边界；高密度行内标签与指标胶囊须限流折叠或合并为 `·` 分隔的轻量行内文本。
4. **按变动范围定向抽检（Diff-Scoped Check）**：
   - 日常功能与样式迭代仅针对本次 diff 改动直接涉及的 **1–2 个组件或弹窗**做定向核验，严禁每次小改动无差别跑全站浏览器巡检；仅在大版本封板前执行全站级截图巡检，避免无谓算力消耗。
