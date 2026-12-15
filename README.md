# xuntu（寻途） — 本地科研精读工作台

> 从聚合筛选到原文精读，再到带溯源带走。

[![Version](https://img.shields.io/badge/version-0.2.0--beta.1-orange)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python: >=3.12](https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?logo=python&logoColor=white)](#快速开始)
[![Node.js: 22.18+ or 24+](https://img.shields.io/badge/Node.js-22.18%2B%20%7C%2024%2B-339933?logo=nodedotjs&logoColor=white)](#快速开始)

<!-- 版本和环境徽章随 pyproject.toml、apps/web/package.json 同步更新。 -->

xuntu 是一个本地优先的科研与技术精读工作台。日常先在订阅信箱刷 RSS、Hugging Face 与 GitHub 热榜，挑中后一键入库；再把 PDF 论文和网页技术文章放进同一个阅读器里，边读边划选「译 / 查 / 留」、修订公式与图表、写审读批注或梳理框架，所有结论都锁回真实页码与原文位置；读完后一键带出处导出为 Markdown、Obsidian 资源包、Word 图文报告或离线 HTML。一个本地应用（Electron 桌面端或本机 Python 服务）、一个 SQLite 数据库和一个本地数据目录，离线可用，AI 按需配置，数据完全留在本机。

## 工作流一览

<!-- 发版前将真实运行截图放入 docs/images/ 后，按每节下方替换即可：
     01-inbox.webp / 02-reader-gloss.webp / 03-guide-canvas.webp / 04-export.webp -->

**1. 聚合信息阅读（先筛再存）**：独立的订阅信箱汇总 RSS / Atom / OPML 与 Hugging Face / GitHub 日周热榜，支持未读、收藏、到期跟进提醒与定时拉取；只把确认值得读的条目一键转存进精读库，避免海量资讯把文献库塞满。

**2. 本地 PDF / 网页双模态精读**：支持直接上传 PDF、只读导入 Zotero 目录、抓取不可变网页快照，以及 arXiv 论文 PDF 与同目录伴随 HTML 双视图。阅读时划选即可「译（语境翻译与关键术语）/ 查（本文、全库与过往批注出处）/ 留（一键留成带译文批注的高亮）」，也支持 VLM 版面解析、图表重框选、公式宏库与手写墨迹。

**3. 渐进式梳理与审读**：日常高亮自由增删改，确认的关键依据再按内容哈希固化为不可变锚点；按需展开对象流、阅读指南、无限白板、审读朱批/判语、多篇对比矩阵与内置助手「寻之」（所有写库动作必须经两步预览确认）。

**4. 一键带溯源导出与本机使用反馈**：在 PDF 与网页阅读器顶栏即可一键导出带页码、原话引文与裁图的阅读记录 Markdown / JSON、Obsidian 资源包（`.zip`）、Word 图文报告（`.docx`）或离线 HTML；整库支持 `xuntu-backup@1` 迁移包。使用统计仅保存在本机，可在「馆藏中心 → 使用习惯」预览并主动导出脱敏反馈报告。

## 快速开始

### 本机源码运行

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/getting-started/installation/)，以及 Node.js 22.18+（22.x）或 24+。在仓库根目录执行：

```bash
uv sync --frozen --group dev
npm --prefix apps/web ci && npm --prefix apps/web run build
uv run --frozen uvicorn xuntu.main:app --host 127.0.0.1 --port 8010
```

浏览器打开 <http://127.0.0.1:8010>。数据默认存放在 `./data`（可用 `XUNTU_DATA` 指定独立目录）；Zotero 路径与 AI 模型服务均可在右上角「设置」中随时配置，不配置 AI 也可完整使用本地阅读、标注、搜索、订阅与导出。

### 桌面客户端与 Docker

- **桌面端（Electron 三端 + 本机 Sidecar）**：在 `apps/desktop` 执行 `npm ci`，再按平台执行 `npm run build:win`（Windows 安装包 + 便携包）、`npm run build:linux`（Ubuntu 22.04+ `.deb` + 便携 `.tar.gz`）或 `npm run build:macos`（macOS `.dmg` + `.zip`）。
- **Docker Compose**：`cp .env.example .env && docker compose up --build -d`，详见 [Docker 部署与构建](docs/deployment.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [功能与状态](docs/features.md) | 当前已支持与尚未实现的功能清单 |
| [内测使用与反馈导出](docs/beta-feedback.md) | 上手路径，以及如何导出脱敏使用记录报告 |
| [阅读器与研读侧栏](docs/pdf-reader.md) | PDF / 网页阅读、选区标注、框选与快捷键 |
| [当前架构与代码导览](docs/architecture.md) | 兼容性契约、包分层、依赖规则与质量门禁 |
| [备份与恢复](docs/backup-and-restore.md) | `xuntu-backup@1` 迁移包导出、导入与断链 PDF 重连 |
| [Docker 部署与构建](docs/deployment.md) | 容器部署、数据卷升级与环境说明 |
| [安全边界](SECURITY.md) | 本机绑定、Host/Origin 校验、SSRF/XXE 与凭据隔离 |

完整文档索引（含框架规范、性能基线与范围约定）见 [docs/README.md](docs/README.md)。

## 许可

本项目基于 [MIT License](LICENSE) 开源。第三方依赖与论文原件各自保留原有许可；本项目不授予论文原文的再分发权。
