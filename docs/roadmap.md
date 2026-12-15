# 项目计划与范围

项目的里程碑、任务、依赖、验收条件和进度统一维护在 GitLab；仓库文档随实现同步维护使用说明、架构契约与版本日志。

新增工作先建立或关联 issue，在实现提交或 merge request 中引用它，并确保全部质量门禁（`ruff`、`mypy`、`pytest`、`apps/web` `npm run check`、`container_smoke.py`）通过后再合入主线。

## 当前交付范围与已落地能力

xuntu 围绕姿态 A（**Local-First 本地科研精读工作台**）持续演进，已完成以下主线交付：

1. **多模态本地入库与阅读**：支持 PDF 连续精读、网页/Markdown 零信任本地快照（`WebArticleReader`）、arXiv PDF 优先入库及伴随 LaTeXML HTML 图表/公式对齐、Zotero 只读目录与客户端目录校验导入，以及多格式文档插件解析。
2. **三态证据流、渐进式「阅读指南」与无限对象白板**：建立「可变视觉高亮 → 草稿自动跟随 → 锁定固化内容寻址锚点」三态生命周期，覆盖线性对象流（`ObjectStreamPanel`）、L0 原子收件箱、L1 框架与主张整理、L2 关系图、真无限对象白板（`InfiniteObjectCanvas`）及 Obsidian `.canvas` ZIP / `.docx` / HTML 多格式导出。
3. **多源解析与商业化云端对齐**：统一收敛至基于 Role-based AI Provider 的本地/API VLM 分块解析（含坐标校验循环、8 手柄交互重框选与局部公式 OCR/修订），支持 `local_vlm` / `cloud_hybrid`（SHA-256 哈希判重与回退） / `cloud_only` 解析策略与 `xuntu_cloud` 代理网关。
4. **内置科研助手「寻之」与「馆藏中心」**：内置支持 SSE 流式输出、富格式 Markdown/KaTeX 渲染、PI 学术导师审稿技能包与 `propose_*` 两步预览确认流的科研助手「寻之」；提供独立双层 RSS/Atom/OPML 与 HF/GitHub 热榜订阅信箱及定时调度器；顶栏「馆藏中心」汇聚馆藏漏斗、数据健康体检、跨文献对比矩阵、概念洞察与后台任务管理。
5. **数据可靠性、离线授权与桌面安全加固**：提供形式化 SQLite Schema 版本迁移台账（`schema_migrations.py`）、`xuntu-backup@1` 跨平台分包备份迁移与 SHA-256 断链重连、RFC 8032 Ed25519 离线授权校验（`XUNTU1.`），以及 Windows DPAPI 凭据加密、Tauri v2 CSP 收敛与 Sidecar 会话引导令牌。

## 长期边界与约束

- **零编造与严格溯源**：凡涉及论文引用、高亮摘录、多篇对比与「寻之」回答，结论必须回指真实的 `paper_id`、页码、`block_id`、锚点或 SQLite 事实；原文明示、读者推断与待检验问题保持明确区分。
- **离线可读优先**：PDF/网页精读、高亮批注、分类整理、检索与导出必须始终可独立于任何外部解析或模型服务运行。
- **多端同步与远期预留**：完整的跨设备实时云端同步、多租户协同与在线账号权限体系后置为远期独立议题；当前保持 Local-First 单机/可信局域网架构边界，具体演进规范见 [下一代框架与架构规范](framework-spec.md)。
