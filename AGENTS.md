# Xuntu（寻途）开发协作规范（AGENTS.md）

本文件为在 `E:\codes\xuntu` 仓库内工作的开发者与编程智能体提供项目架构、工程约束、安全边界与 UI 规范指南。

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
  - 所有变更本地数据或外部抓取的动作必须走 `propose_*` 两步预览确认流（Preview-then-Confirm）。

## 4. 网络与解析安全边界

- 任何用户或 RSS/Web 抓取提供的 URL 及其重定向每一跳都必须经过 `src/xuntu/parsing/web_snapshot.py` 的 `validate_public_url()`，拦截回环、私网、链路本地与云元数据 IP；XML 解析须拦截 DTD/Entity（防 XXE）。
- 所有模型调用与解析服务仅使用已配置且脱敏隔离凭据的 Role-based AI Provider（`src/xuntu/core/ai_provider.py`），不得向前端明文回显 API Key。

## 5. 前端 UI Craft 规范

修改任何前端组件、弹窗、菜单或样式前，必须阅读并遵守：
- **[`.agents/skills/xuntu-ui-craft/SKILL.md`](./.agents/skills/xuntu-ui-craft/SKILL.md)**

核心要点：优先使用现代原生 Web 平台能力（`popover="auto"` + CSS Anchor Positioning、原生 `<dialog>` + `@starting-style` + `transition-behavior: allow-discrete`、`<details name>`、`content-visibility: auto`、`document.startViewTransition`），严禁引入 Popper/Floating-UI 等第三方定位依赖。

## 6. 质量门禁（提交前必须全绿）

```bash
uv run --frozen ruff check .
uv run --frozen mypy
uv run --frozen pytest -q
cd apps/web && npm run format && npm run check
```
