# 当前架构与代码导览

xuntu 是一个 Local-First 桌面与本机 Web 应用：由一个 Python 3.12+ FastAPI 后端包（`src/xuntu/`）、一个 React + TypeScript 前端（`apps/web/`）与可选的 Electron 跨平台桌面壳（`apps/desktop/`，统一 Chromium 内核，适配 Windows / Linux / macOS）组成，全部状态收敛在一个 SQLite 数据库和一个本机数据目录中。

本文记录**代码如何组织**与**不可破坏的兼容性契约**。面向产品的三态证据与长期演进规范见 [framework-spec.md](framework-spec.md)；当前已支持功能清单见 [features.md](features.md)。

## 兼容性契约（不可破坏）

旧版本产生的数据目录、SQLite 数据库与迁移包在升级后必须继续可用，以下边界不可静默破坏：

| 边界 | 约束 |
| --- | --- |
| 数据目录布局 | `xuntu.sqlite3`（WAL）、`<paper_id>/source.pdf` 或 `web_snapshot.json` 与静态资源、`.credentials.json`（隔离密钥）、`.xuntu-server.lock` 单进程目录锁；拒绝跟随指向数据目录外的符号链接。 |
| 数据库迁移 | `core/schema_migrations.py` 以 `PRAGMA user_version` + `schema_migrations` 表按序幂等迁移；只追加新版本，不篡改旧迁移，高版本库安全拦截。 |
| 凭据与运行设置 | 优先级为环境变量 > `.credentials.json` > 默认值；API 仅返回脱敏掩码；Windows 上结合 DPAPI 加密，POSIX 为 `0o600`；凭据绝不进入 `xuntu.sqlite3` 或迁移包。 |
| 「寻之」助手兼容 | 保持 `agent_sessions`、`agent_messages`、`agent_proposals` 表名、`/api/agent/*` 路由前缀与 `PiAgentService` 契约不变；所有写库或外部抓取必须走 `propose_*` 两步预览确认流。 |
| 数据与导出协议 | `xuntu-backup@1` 迁移包、`web-snapshot@1` 网页快照、`metrail-source@1` 解析产物、`xuntu-latex-macros@1` 宏包与 `xuntu-usage-report@1` 脱敏使用报告保持向后兼容。 |
| 三态证据不变量 | 高亮（`highlights`）自由可变；草稿引用随高亮同步；经 `POST /api/papers/{ident}/anchors/pin` 锁定后的锚点（`anchors`）按 `source_sha256` + 坐标 + 引文固化，后续删改高亮不得影响已确认证据。 |
| 网络与安全边界 | 默认绑定 `127.0.0.1`，中间件校验 `Host` 白名单（防 DNS 重绑定）与写请求 `Origin`；所有外部 URL 及重定向每一跳经 `validate_public_url()` 阻断私网/回环/元数据 IP，XML 解析禁 DTD/Entity（防 XXE）。 |
| 使用统计隐私边界 | 仅存本机 SQLite，绝不静默上传；只记录固定路由模板、白名单 UI 功能键、HTTP 状态码与匿名整数规模，绝不记录文档标题、原文、路径、URL 或密钥。 |

## 代码布局与依赖方向

后端依赖严格按下列顺序**只允许上层导入下层**，现存反向债务由 [tests/test_layering.py](../tests/test_layering.py) 逐条冻结（只减不增）：

```text
src/xuntu/
  core/        底层无业务依赖：schema_migrations、settings、ai_provider（多角色模型路由）、
               credentials、license/ed25519、errors（DomainError）、data_lock、
               app_info、limits、paper_types、usage_stats（本机埋点、错误分桶与脱敏导出）
  parsing/     输入固化与解析：parse_jobs、local_vlm、vlm_bbox_loop、cloud_parse、
               arxiv_companion、web_snapshot（SSRF/XXE 防护）、web_import_worker、
               format_plugins、latex_parser、document、parse_artifacts、
               source_builder、pdf_figure_extractor、pdf_vector_crop、token_graph
  library/     文献库与聚合信箱：paper_store、paper_hierarchy、paper_batch、
               organization、zotero_library/upload/import_enricher、scholarly_sources、
               metadata_extractor、search_index（FTS5 + 中文二元）、
               rss_feeds/rss_adapters（订阅信箱与 RssScheduler）、paper_critique（判语/朱批）
  reader/      双模态阅读接口：paper_reader、reader_workspace、web_reader、
               reading_positions（PDF 阅读位置，浏览器只留即时副本，较新的为准）、
               figure_editor（图表裁剪/公式 OCR/墨迹）、latex_macros、
               annotations、pdf_annotations/positions/anchor_policy、machine_text_*
  knowledge/   精读梳理与带溯源导出：workbench_store（SQLite 规范化工作台表）、
               analytics、multi_paper（跨篇对比）、selection_assist（划选译与预填）、
               selection_lookup（划选本地查出处）、graph_synthesis、critique_review（AI 审读）、
               reading_export（Markdown/JSON 快照）、canvas_export（Obsidian ZIP/Word/HTML）、
               note_graph/knowledge_types/research
  agent/       科研助手「寻之」：pi_agent、registry、tools_library/discovery/rss/formula/pi_mentor

  main.py              FastAPI 应用装配、安全中间件、使用统计中间件与生命周期
  data_migration.py    xuntu-backup@1 跨平台分包导出/导入与断链重连编排
  desktop_sidecar.py   Electron 桌面端受控回环 Sidecar（独占端口、XUNTU_READY 握手、会话令牌）
```

配套前端与桌面壳：

```text
apps/web/src/
  app/         全局工具栏、主题与偏好、设置、数据迁移、API 封装、本机埋点队列（usage.ts）
  library/     文献库首页（PaperLibrary）、订阅信箱（RssFeedView）、Zotero 导入、
               馆藏中心（AnalyticsCenterDialog、PaperComparisonDialog、UsageHabitsPane）
  reader/      连续 PDF 阅读器（PaperReader）、网页快照阅读器（WebArticleReader）、
               划选「译/查/留」（SelectionGloss）、图表面板、墨迹与统一带溯源导出菜单
  guide/       阅读侧栏（ReadingGuide）：笔记列表（ObjectStreamPanel）、论点框架、关系图与白板（InfiniteObjectCanvas）
  critique/    判语印章、朱批标记与 AI 审读候选采纳流
  agent/       「寻之」SSE 流式抽屉与两步确认提案卡片
  ui/          通用原子组件、零信任 Markdown + KaTeX 渲染，以及白板与推荐脉络共用的画布底座
               （canvas-geometry、useCanvasCamera、canvas.css：不认识上面放的是什么）

apps/desktop/
  electron/    Electron 主进程、preload（只有运行标记和无参数的更新操作）、软件更新（updates.cjs）
               与跨平台路径/导航安全策略（Win / Linux / macOS）
  splash/      严格 CSP 启动页（等待 Sidecar 握手或展示启动异常）
  scripts/     PyInstaller Sidecar 打包脚本、三端图标生成（.ico / .icns / PNG）与 Linux 构建镜像

apps/site/     官网 moxunzhi.com（静态页）与桌面端更新源 /updates/，发布步骤见 apps/site/README.md
```

## 核心数据流

```mermaid
flowchart LR
  Inbox["聚合信箱 (RSS / HF / GitHub) · 上传 PDF · Zotero"] --> Store["不可变原件仓 (SHA-256) + SQLite"]
  Store --> Parse["VLM / 云端混合解析 · 网页快照 · arXiv 伴随 HTML"]
  Store --> Reader["PDF / 网页双模态精读器 (译 / 查 · 高亮 · 公式图表)"]
  Parse --> Reader
  Reader --> Anchor["可变高亮 -> 草稿跟随 -> 锁定出处"]
  Anchor --> Synth["笔记与论点框架 · 白板 · 审读朱批 · 多篇对比 · 寻之"]
  Anchor --> Export["一键带溯源导出 (Markdown / Obsidian ZIP / Word / HTML / JSON)"]
  Synth --> Export
  Store --> Usage["本机使用统计与异常分桶 -> 主动导出脱敏报告"]
```

## 工程约定与测试说明

- **前端平台优先**：弹窗、浮层菜单与长列表优先使用原生 Web API（`popover="auto"` + CSS Anchor Positioning、`<dialog>` + `@starting-style`、`<details>`、`content-visibility: auto`、`document.startViewTransition`），不引入 Popper / Floating-UI 等重定位依赖；组件与样式改动须遵循 [`.agents/skills/xuntu-ui-craft/SKILL.md`](../.agents/skills/xuntu-ui-craft/SKILL.md)。
- **阅读器模块登记与冒烟**：PDF 阅读器已拆分为 `useAnnotationWorkspace`、`pdf-annotation-commands`、`useMachineTextLayout`、`usePdfGuideBridge`、`usePdfMaterialCapture` 及工具栏/选区/标注子组件；按源码读取执行的前端单测统一经 `apps/web/tests/pdf-reader-source.mjs` 登记，新增模块须同步登记。大改阅读器后用 `python tests/reader_smoke.py <临时目录> --label <名称>` 做真浏览器对比核验。
- **领域错误**：新代码抛出 `core/errors.py` 中的 `DomainError` 子类（`NotFound` / `Invalid` / `Conflict` / `TooLarge` / `Unavailable`），由 `main.py` 统一映射为 HTTP 状态码。
- **测试隔离红线**：所有后端测试必须通过 `tmp_path` 与 `monkeypatch` 隔离，严禁读写仓库运行目录 `./data`、`./library` 或 `.local-backups/`。

### 提交前质量门禁

```bash
uv run --frozen ruff check .
uv run --frozen mypy
uv run --frozen pytest -q
cd apps/web && npm run format && npm run check
```
