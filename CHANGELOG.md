# 更新日志（Changelog）

本文件记录 **xuntu（寻途）** 各重要版本的功能演进、架构重构与安全加固变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [0.2.0-beta.1] - 2026-12-15

### 变更
- **公开发布采用 MIT 开源许可**：公开仓库与内网仓库统一采用 MIT License；核心保留可选插件挂载点 `load_pro_plugin()` 与离线授权模块。
- **离线授权真正生效**：新增 `LicenseStore.has_feature()` 与 `require_feature()` 依赖（无授权返回 `402`）；内置发行公钥后不再接受环境变量公钥，防止对官方安装包自签授权码；所有付费方案统一授予 `pro` 权益，移除未实现的占位特性名。
- **拆分两个阅读器组件**：`PaperReader.tsx` 3186 → 1581 行、`WebArticleReader.tsx` 3064 → 1107 行，抽出 16 个同目录模块（标注存取与冲突合并、标注增删改命令、机器文字加载、送入梳理、原材框选、选区、工具栏、选区浮条、标注面板、块渲染等），行为与 DOM 保持不变；新增真实浏览器冒烟脚本 `tests/reader_smoke.py`（75 个检查点，重构前后 DOM 轮廓逐字节一致）。
- **个人公式宏库与「寻之」修复公式**：KaTeX 无法加载宏包或论文导言区，现在公式按「内置 → 我的全局宏 → 单篇宏」三层渲染。「寻之」新增 `propose_latex_macros`：从 arXiv 源码读取作者自定义的宏（标出文件与行号），源码覆盖不到的命令才给推测定义并标明「推测」，预览卡片对比修复前后的渲染，确认后写入。设置中的「公式宏库」可增删宏、导出 / 导入宏包（含每条宏的出处：作者源码、手动或推测，可交给公版维护者合并）；跨机迁移包会一并带上全局宏与单篇宏。推测的定义只接受本篇公式确实用到的命令，且只写入单篇、不进全局宏库。按命令名兜底显示的公式带虚线下划线，悬停可见是哪些命令未定义。内置宏补充 `\ensuremath`、`\xspace`、`\mathds`、`\mathbbm`、`\textsc`。
- **朱批与问题文献（垃圾堆）**：除了正向组织论点与证据，现在可以给文献挑错，像老师的红笔。阅读器里在高亮上右键 →「✗ 错」或「？ 疑」，朱色波浪线（错）或点线（疑）直接画在原文下，研读侧栏「所有标注」下的朱批里光标落到批语上，用楷体朱色写一句即可；类型（事实或数据错误、方法缺陷、结论夸大、逻辑漏洞、引用不实、不可复现）可选。同一条高亮再标一次只切换错 / 疑。每条朱批都回指原高亮，摘录与页码或段落由服务端从高亮记录复制，点击跳回原文。整篇可盖一枚印：「疑」存疑、「误」有硬伤、「废」垃圾堆，并写一句判语；文献库行内显示印章与朱批数，行菜单里可直接盖印，侧栏有「问题文献」入口。全程不弹窗。有判定的文献默认不出现在「寻之」的文献库概览与检索里，多篇对比的候选默认隐藏、跨文献洞察不再采用；按 id 读取这类文献时，「寻之」拿到的结果带上用户的判定与问题点，必须先说明。判定与朱批随跨机迁移包迁移，删除文献时一并删除。
- **高亮颜色建议**：设置 →「关于」给出一套可选的颜色用法：黄色·观点、红色·对我重要、绿色·证据、蓝色·方法与背景、紫色·解释；朱批另用朱色线，不占高亮颜色。只是建议，颜色本身不会被解读。
- **修复非 HTTPS 局域网与异步拉取下复制 BibTeX 为空的问题并补充即时反馈**：新增跨环境剪贴板模块（`apps/web/src/app/clipboard.ts`），安全上下文通过 `ClipboardItem(Promise<Blob>)` 跨异步请求保持点击手势，非 HTTPS 局域网自动回退 `execCommand('copy')`（兼容原生 `<dialog>` 顶层挂载）且失败时不再误报成功；文献库提示升级为视口底部浮动 Toast，并在单篇行内与批量工具条按钮增加 `✓ 已复制 BibTeX` 即时反馈。
- **内置 4 步新手引导教程**：新增轻量交互式新手引导弹窗（覆盖订阅筛源、批量入库与拖拽归类、双模态精读与「译/查/留」/朱批、一键带溯源导出与脱敏反馈，附常用快捷键速查与直达动作按钮）。仅在首次访问且文献库为空时自动展示一次，不打扰已有馆藏的老用户；随时可点击顶栏右上角 `?`、「设置 → 关于 → 查看新手教程」或空库提示重新打开。
- **桌面壳切换为 Electron 并完成三端适配（Windows / Linux / macOS）**：将 `apps/desktop` 由 Tauri v2 切换至 Electron 45 + `electron-builder`，三端统一 Chromium 渲染内核与现代 CSS/PDF.js/拖拽体验，彻底消除 Linux WebKit2GTK 差异并移除 Rust / GTK 构建链。保留全部安全边界（严格 CSP、`contextIsolation` + `sandbox`、单实例锁、外链交系统浏览器、拦截文件拖放劫持、`--watch-stdin` + `--require-session-token` 优雅退出），自动识别并沿用既有 `io.xuntu.desktop` 旧数据目录；针对三端分别适配 Windows NSIS + 便携包（隐藏控制台、进程树清理）、Linux `.deb` + 便携 `.tar.gz`（Wayland 中文输入法自动启用与便携版沙箱自适应启动脚本）以及 macOS `.dmg` / `.zip`（原生编辑/窗口菜单与 Dock 重开窗口、纯标准库生成 `.icns` 图标），并新增三端 GitHub Actions 发布流水线（`.github/workflows/desktop-release.yml`）。
- **批量导入（PDF + 链接 / DOI / arXiv）、多选上传与拖拽归类**：顶部「上传文档」支持多选批量上传本地 PDF 及已启用文档（在「我的分类」视图下自动归入当前分类；其他视图下自动选中新入库批次，便于直接拖入左侧分类或批量整理）；「导入 ▾ → 批量导入（PDF + 链接 / DOI）」支持一次拖入多个本地文件并粘贴多行链接 / DOI / arXiv 编号，自动去重、识别类型并归入已有或新建的「我的分类」。文献列表支持 `Shift + 点击` 连续框选，以及将单篇、已选多篇或底部批量工具条的 `⋮⋮ 已选 N 篇` 手柄直接拖拽到左侧「我的分类」归类。后端新增 `POST /api/web/import-batch` 与 DOI 解析链路（OpenAlex / Crossref 题录 + 优先 arXiv 或开放获取 PDF；无开放 PDF 时落盘为待补齐题录，支持后续在行内点击「补齐 PDF」绑定本地原文）。
- **本机使用统计与脱敏反馈导出**：记录各功能的使用次数、活跃时段与受统计接口的 HTTP 状态码异常分桶，全部仅存本机、绝不静默上传；新增 `GET /api/usage/export`（`xuntu-usage-report@1`），支持在「馆藏中心 → 使用习惯」导出前预览脱敏摘要，并一键导出 JSON 反馈包或 Markdown 可读摘要（可选附带匿名馆藏整数规模；时间线模式下输出按 10 分钟切分的匿名会话序列）。
- **划选「译 / 查 / 留」**：PDF 与网页阅读器划选正文可直接语境翻译并提取关键术语（译）、检索本文/全库/过往批注出处并点击跳转（查）、一键留存为带译文批注的紫色高亮（留）。
- **阅读器顶栏统一一键带溯源导出**：PDF 与网页阅读器「更多工具 ⋯」菜单直接汇总阅读记录 Markdown / JSON、Obsidian 资源包（`.zip`）、Word 图文报告（`.docx`）与离线 HTML 画布五种带页码/原文定位导出格式。
- **发版文档重构**：参照精简公开仓库结构重写 `README.md`、`docs/architecture.md` 与 `docs/README.md`，新增 `docs/features.md`（已支持与未实现功能清单）与 `docs/beta-feedback.md`（内测使用与脱敏导出指引）。
- **依赖方向整改**：`data_migration.py` 由 `core/` 上移至应用外壳层，arXiv / OpenAlex 解析函数下沉至 `library/scholarly_sources.py`，消除 `core → 上层` 与 `library → agent` 的反向依赖；新增 `tests/test_layering.py` 冻结剩余 12 处反向导入，禁止新增。

### 修复
- 修复授权码 CLI 在非 UTF-8 控制台（管道输出）打印中文时崩溃的问题。
- 修复 Windows 非 UTF-8 区域设置下 8 个后端测试失败；CI 启用 `PYTHONWARNDEFAULTENCODING=1` 并新增 Windows 测试任务，本项目代码中依赖区域编码的文本读写会直接判失败。
- 修复 PDF 阅读器「批注」后批注框未获得焦点的问题：新建高亮触发的保存会短暂禁用编辑器，聚焦请求现在保留到保存完成；高亮未能创建时（选区已变化）不再留下聚焦请求。
- 修复从一篇网页文献直接切到另一篇时，上一篇迟到的加载结果覆盖当前文献（快照、高亮，以及下一次保存写错文献）的问题：网页阅读器现在按文献重新挂载。
- 修复切换文献时短暂沿用上一篇单篇公式宏的问题；「寻之」写入多组公式宏不再中途分批提交。
- 修复 arXiv 网页论文公式显示为红色源码的问题：KaTeX 不能加载 LaTeX 宏包，现补上 `upgreek` 直立希腊字母（`\upphi`、`\uptheta` 等），论文自定义而未展开的命令（如 `\TV`、`\sg`）按命令名显示，不再让整条公式失败。
- 修复 arXiv 算法框（`ltx_float_algorithm`）解析：每行正文不再丢失，行内公式不再被拆成独立公式块，并保留算法标题。已入库的快照不可变，需重新抓取该网页才生效。
- 14 处静默吞掉异常的位置（RSS 定时调度、旧数据同步、题录联网查询、VLM 框选校正等）改为记录带堆栈的警告日志。

## [0.2.0-alpha.4] - 2026-12-05

### 新增与增强
- **单篇线性对象流与真无限对象白板（`ObjectStreamPanel` + `InfiniteObjectCanvas`）**：
  - 阅读器侧栏默认提供低摩擦线性对象流（支持随手记笔记、裁剪图表/公式素材与带评注高亮统一编排），并可一键切换或弹出 GPU 加速真无限白板（`[-50000, 50000]` 自由坐标、四向端口贝塞尔连线、拖线至空白建卡、`@` 引用素材卡片、分组框与自动排布）。
  - 后端 `workbench_store.py` 增加严格的 `objectCanvas` Schema、几何范围与 SSRF 安全 `imageSrc` 校验，完整兼容 JSON Canvas 1.0 色盘与自定义色值。
  - 新增多格式白板与笔记导出引擎（`src/xuntu/knowledge/canvas_export.py` + `GET /api/papers/{ident}/canvas-export`）：支持导出含高清裁剪图 `assets/` 的 Obsidian `.canvas` ZIP 包、纯标准库 OOXML `.docx` 图文报告与独立单文件 HTML 报告。
- **内置科研助手「寻之」PI 导师技能包与富格式流式排版**：
  - 新增 `PI_MENTOR_PACK`（`src/xuntu/agent/tools_pi_mentor.py`）：提供单篇方法论严密性审稿（`audit_paper_rigor`）、多篇研究范式对比（`compare_papers_methodology`）及遵循两步预览确认流的白板草稿构建（`propose_build_object_canvas`），并补充按章节精读工具 `read_paper_sections`。
  - 为 `PiAgentService` 引入严格单轮工具预算上限（`UsageLimits`）、日配额 `429` 快速失败、半途限流防重放保护与中断轮次轨迹持久化。
  - 新增零信任流式 Markdown + KaTeX 渲染组件 `RichMarkdownView`（`apps/web/src/ui/RichMarkdownView.tsx`），支持代码块一键复制、表格、可点击回跳原文的 `[paper:... p.N]` 引用胶囊与流式公式平滑闭合。
- **离线 Ed25519 授权体系与启动水合优化**：
  - 新增纯标准库 RFC 8032 Ed25519 验签（`src/xuntu/core/ed25519.py`）与离线 `XUNTU1.` 授权凭证管理（`src/xuntu/core/license.py`、`scripts/xuntu_license_cli.py`），在无网络环境下完成本地等级与席位校验。
  - 新增前端运行时缓存协调层（`apps/web/src/app/runtime-cache.ts`），消除设置与迁移面板重复水合请求，按需懒加载弹窗分包。
- **「星途」品牌升级、顶栏「馆藏中心」整合与全站感知层级治理**：
  - 启用全新「星途」印章徽标（蜿蜒求索小径与暖金北极星）及品牌标语 **「真理在寻找的路上」**，同步更新 Web Favicon、Tauri 启动页与全尺寸桌面端图标生成器。
  - 顶栏「分析中心」与「任务中心」合并升级为 **「馆藏中心」**（含「馆藏与研读概览 / 多篇对比矩阵 / 概念与待解问题洞察 / 后台任务」四视图与运行中任务直达徽标）；「关于」页签并入「设置」，顶栏右侧收束为清晰的两段式分组。
  - 默认隐藏文献库侧栏 Zotero 来源树（收敛至「设置 → 文献导入」按需开启），固化单屏单主焦点预算、三层灰度明暗海拔与「留白代线」规范（`.agents/skills/xuntu-ui-craft/SKILL.md`），修复分析中心宽年份网格溢出与无限白板深色/羊皮纸主题语义变量。

## [0.2.0-alpha.3] - 2026-12-04

### 新增与增强
- **形式化 SQLite Schema 版本台账（`src/xuntu/core/schema_migrations.py`）**：引入 `PRAGMA user_version` 与 `schema_migrations` 迁移历史表，支持空白库初始化与无版本历史库的幂等升级至 `v2`，并在检测到数据库版本高于当前应用版本时显式报错拦截降级打开。
- **内置科研助手「寻之」流式输出（SSE）**：
  - 后端新增 `POST /api/agent/chat/stream`（`text/event-stream`），支持实时推送 `trace` 工具调用轨迹、`delta` 增量文本块、`done` 完整落库载荷与 `error` 异常事件；对不支持流式的模型自动回退至 `agent.run`。
  - 提取 `_prepare_turn_session` 与 `_persist_turn` 共享事务逻辑，并为 `PiAgentService` 增加实例级 DDL 初始化单次去重（`_ensure_initialized`）。
  - 前端 `PiAgentDrawer` 优先消费 `/api/agent/chat/stream` 并实时展示工具轨迹与流式回复，遇到 `404`/非流式响应时自动降级到 `POST /api/agent/chat`。
- **混合解析策略与商业化接入对齐**：支持 `local_vlm`、`cloud_hybrid`（基于原文 SHA-256 哈希判重优先复用或回退）与 `cloud_only` 解析策略，以及 `xuntu_cloud` 模型分包代理网关；arXiv 文献默认优先入库 PDF 并同目录同步伴随 HTML，共享图表与公式素材。
- **工程化与质量门禁扩展**：扩展 `pyproject.toml` 中 `mypy` 类型检查范围至 `app_info.py`、`data_lock.py`、`schema_migrations.py`、`multi_paper.py`、`selection_assist.py` 与 `search_index.py`；新增 `.gitlab-ci.yml` 与 `CHANGELOG.md`，并同步更新 `README.md`、`docs/architecture.md` 与 `docs/roadmap.md`。
- **桌面端与运行安全加固**：覆盖 Windows DPAPI 本地凭据加密存储、Tauri CSP 收敛、Sidecar 会话引导令牌，以及面向 Windows / Linux / macOS 的桌面交付目标。
- **原生零依赖 UI 原语组件层（`apps/web/src/ui/`）与全站视觉对齐**：抽象 `ModalDialog`、`SegmentedTabs`、`ChoiceCardGroup`、`SurfaceCard`、`EntityRowCard`、`Badge`/`FormatBadge` 与 `NoticeBanner`，统一弹窗、分段选项卡与选择卡片交互，消除文献库行首展开控件引起的纵向错位，并全面清理各弹窗与表单中的冗余解释性文案。
- **订阅信箱按源分组与快速清扫**：订阅信箱默认按订阅源聚合展示未读动态（支持 `按源分组 | 时间流` 视图切换），新增整源一键已读（`本源已读`）与单条动态一键已读/略过快捷按钮。

### 变更与移除
- 移除过时的隐藏 `extraction/` 后台队列与前端 `ManualSamples` 遗留模块，收紧默认受信任 Host 白名单，并为前端构建引入 `pdf-vendor` / `katex-vendor` 分包与弹窗/阅读器按需懒加载。

## [0.2.0-alpha.2] - 2026-12-02

### 新增与增强
- **三域信息架构与渐进式披露**：工作台收敛为「文献入库与组织 → 单篇精读 → 跨库分析」三域；助手定名「寻之」，推出全新品牌徽标与三套语义化主题系统，优化桌面与移动端安全区响应式体验。
- **跨库分析中心与对比综合**：顶栏「分析中心」聚合馆藏概览、研读漏斗、可跳转修复的数据健康体检、跨文献待解问题与边界洞察；新增按年份排序的多篇对比矩阵、有据 AI 综合评述及 Markdown + BibTeX 一键导出。
- **双层 RSS / 热榜订阅信箱与定时调度**：支持 RSS/Atom/JSON Feed/OPML 订阅与 Hugging Face、GitHub 日/周热榜内置适配器，提供独立订阅信箱、三时间戳（源发布/收录/跟进提醒）管理与可配置 `RssScheduler` 后台定时拉取。
- **全文检索与 Zotero 富元数据增强**：引入 SQLite FTS5 + 中文二元混合检索（`search_index.py`），支持 Zotero 完整题录与原有 PDF 批注导入、裸 PDF 三级标识符/DOI/arXiv 提取与批注整理。
- **单篇精读与 AI 辅助梳理升级**：新增选区 AI 智能预填角色/关系（`selection_assist.py`）、基于高亮一键整理「阅读指南」图谱（`graph_synthesis.py`）、8 手柄交互式图文框选重调、VLM 局部裁剪二次校验循环（`vlm_bbox_loop.py`）与局部公式 OCR/手工编辑。
- **跨机迁移与多模型角色池**：新增 `xuntu-backup@1` 分包导出/导入（元数据、原文文件与全量备份）及 SHA-256 PDF 断链重连；统一 Role-based AI Provider（`vlm`、`agent`、`synthesis`），支持多模型配置池与本地只写密钥管理。

### 变更与移除
- 移除过时的远程 `metrail` 服务客户端与冗余配置，全量收敛至基于角色配置的多模态 VLM 解析与 `metrail-source@1` 标准来源结构。

## [0.2.0-alpha.1] - 2026-11-30

### 初始功能基线
- **Local-First 工作台与统一 SQLite 存储**：建立 `materials`、`material_snapshots`、`highlights`、`anchors`、`evidence_links`、`claims`、`material_overviews` 等规范化表结构，实现「可变高亮 → 草稿跟随 → 锁定固化锚点」三态证据生命周期与 L0→L1→L2 渐进式「阅读指南」。
- **双模态本地阅读器**：提供基于 PDF.js 的连续虚拟化 PDF 阅读器与零信任网页/Markdown 本地快照阅读器（`WebArticleReader`），支持右键高亮菜单、区域框选、PDF 墨迹批注与原件 SHA-256 校验缓存。
- **Tauri v2 桌面壳与多格式插件**：推出 Tauri v2 原生桌面壳与受控 Python Sidecar（支持 Windows 安装包与 Ubuntu x86_64 `.deb`），支持 Markdown、LaTeX、HTML、EPUB、DOCX 可插拔解析以及初版内置科研助手 `PiAgentService`。
