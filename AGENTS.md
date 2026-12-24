# Xuntu（寻途）开发协作规范（AGENTS.md）

本文件为在本仓库内工作的开发者与编程智能体提供项目架构、工程约束、安全边界与 UI 规范指南。

## 1. 核心定位与产品原则

- **定位**：围绕论文与网页快照原文组织**框架、论点、证据与失效边界**的本地科研精读工作台（*从框架到证据，再到细节*）。
- **事实与证据锚定（Zero Fabrication）**：
  - 凡涉及论文引用、高亮、阅读指南、多篇对比矩阵及「寻之」助手回答，结论必须回指真实的 `paper_id`、页码、`block_id`、标注或 SQLite 事实，禁止编造标题、作者、DOI、arXiv ID 或引文。
- **用户数据安全红线**：
  - 严禁在测试或开发脚本中读写仓库实际运行目录（如 `./data`、`.local-backups/`、`library/`）。所有后端测试必须通过 `tmp_path` 与 monkeypatch 进行完全隔离。
  - 严禁提交 `.env`、`compose.override.yaml`、`.credentials.json` 或任何本地 SQLite / PDF 数据文件。

## 2. 三域信息架构（Three-Domain IA）

前端工作台（`apps/web/src`）遵循清晰的职责分离，禁止将高密度全局分析或高频运维按钮混入主文献列表行内：

1. **文献入库与组织域（`PaperLibrary` + RSS 订阅动态）**：
   - Hero 区仅承担「入库」（直接上传 PDF + `导入 ▾` 原生 `popover` 菜单收拢网页抓取、Zotero 导入与 RSS 管理）。
   - 列表行遵循**渐进式披露（Progressive Disclosure）**：每行内联最多保留 1 个核心状态按钮（`补齐 PDF` 或 VLM 解析状态）+ `⋯` 原生弹出菜单，多选批处理由上下文浮动工具条（Batch Bar）承载。
2. **单篇精读域（`PaperReader` / `WebArticleReader`）**：
   - 专注原文双栏/多栏划选、本地与 AI 辅助高亮、图表/公式定位与「阅读指南」构建。
3. **跨库分析与综合域（顶栏「分析中心」`AnalyticsCenterDialog`）**：
   - 收拢馆藏与研读漏斗概览、数据健康体检（点击跳转回文献库过滤）、多篇对比矩阵与跨文献未解问题/边界洞察。

## 3. 内置科研助手「寻之」（兼容性契约）

- 品牌名称为 **「寻之」**（用户可见文案、无障碍标签、系统指令与报错提示均使用「寻之」）。
- **向后兼容约束（不可破坏）**：
  - 保持 SQLite 表名（`agent_sessions`、`agent_messages`、`agent_proposals`）、后端服务类/路由前缀（`PiAgentService`、`/api/agent/*`）与迁移包 JSON schema 不变，确保已有会话与跨机迁移包 100% 无损兼容。
  - 所有变更本地数据或外部抓取的动作必须走 `propose_*` 两步预览确认流（Preview-then-Confirm）。新加一种建议，在 `src/xuntu/agent/proposal_versions.py` 登记确认时会盖掉什么（只加不盖写 `None`），确认时统一比。

## 4. 网络与解析安全边界

- 任何用户或 RSS/Web 抓取提供的 URL 及其重定向每一跳都必须经过 `src/xuntu/parsing/web_snapshot.py` 的 `validate_public_url()`，拦截回环、私网、链路本地与云元数据 IP；XML 解析须拦截 DTD/Entity（防 XXE）。
- 所有模型调用与解析服务仅使用已配置且脱敏隔离凭据的 Role-based AI Provider（`src/xuntu/core/ai_provider.py`），不得向前端明文回显 API Key。密钥只发往填写它时的服务地址：读取密钥只走 `resolve_ai_api_key()`，由它核对，别处不直接读（`tests/invariants/test_key_readers.py`）。
- **测试离线 DNS 约束**：凡覆盖 `validate_public_url()` 或 URL 抓取链路的后端测试（如 `web_import_jobs`、`library/rss`、`web_snapshot`、`cloud_parse`），必须 monkeypatch `socket.getaddrinfo`（如 `_mock_public_dns`），禁止依赖本机代理/Fake-IP DNS 解析虚构域名（如 `*.example.org`），避免在干净的 GitHub Actions Runner 上报 NXDOMAIN 失败。

## 5. 前端 UI Craft 规范

修改任何前端组件、弹窗、菜单或样式前，必须阅读并遵守：
- **[`.agents/skills/xuntu-ui-craft/SKILL.md`](./.agents/skills/xuntu-ui-craft/SKILL.md)**

核心要点：优先使用现代原生 Web 平台能力（`popover="auto"` + CSS Anchor Positioning、原生 `<dialog>` + `@starting-style` + `transition-behavior: allow-discrete`、`<details name>`、`content-visibility: auto`、`document.startViewTransition`），严禁引入 Popper/Floating-UI 等第三方定位依赖。

## 6. 界面语言（中文 / English / 日本語）

- **源码只写中文，中文原文就是词典的键**。前端构建时由 `apps/web/i18n/transform.ts` 自动包裹中文字面量，不要手写 `t()`；新增或修改文案后，在 `apps/web/src/locales/{en,ja}.json` 补译文，`node tests/test-i18n.mjs` 会列出缺的和多余的键。
- 参与比较、匹配、作对象键的字面量视为数据，不会翻译；其他必须保持中文的数据，在上方加 `i18n-ignore` 注释。
- 后端报错与任务进度照旧以中文存储，由前端显示时翻译；导出文档用 `tr("…{0}…", 值)`，模型指令用 `answer_in_locale()`（`src/xuntu/core/locale.py`）。两者的译文都在 `src/xuntu/locales/{en,ja}.json`。
- 「寻途」「寻之」在英文与日文界面写作 Xuntu、Xunzhi。

## 7. 质量门禁（提交前必须全绿）

每行都从仓库根目录执行（带 `cd` 的行不要连着粘贴）。

```bash
uv run --frozen ruff check .
uv run --frozen mypy
uv run --frozen pytest -q
cd apps/web && npm run format && npm run check
cd apps/desktop && node --test tests/*.mjs
uv run --frozen python tests/container_smoke.py   # 在仓库根目录，需先有 npm run check 构建出的 apps/web/dist
```

- 环境准备：`uv sync --frozen --group dev`，再在 `apps/web` 执行 `npm ci`。`orca.yaml` 的 setup 做的就是这两步，但要先在 Orca 里批准本仓库的 setup 才会在新建 worktree 时自动执行；没批准时会跳过，脚本内容改了还要重新批准。没自动执行时手动跑 `orca vm env doctor --run-setup`，或新建时加 `orca worktree create … --setup run`。
- 架构红线的必红检查在 `tests/invariants/`（迁移账本的编号与写法、`setup-uv` 与 uv 镜像 tag 的写法；安装命令里的 uv 版本约束不检查）与 `tests/test_layering.py`、`apps/web/tests/test-layering.mjs`（前后端分层棘轮），随 `pytest -q` / `npm run check` 运行。
- 大小只减不增：`src/xuntu` 与 `apps/web/src` 的源文件不超过 1,500 行，函数不超过 300 行；已经超过的连同行数登记在 `tests/invariants/test_file_size.py` 与 `apps/web/tests/test-file-size.mjs`，变大就红。改小了要在同一个提交里把登记的数一起改小，不许新增或调大。
- 数据在入口认一次：文献记录只用 `src/xuntu/core/paper_records.py` 的 `load` / `load_all` / `save` / `check` 读写，新代码不直接读 `papers.payload`（`tests/invariants/test_paper_records_door.py`）；函数之间传 `PaperRecord`，不传没有名字的字典。
