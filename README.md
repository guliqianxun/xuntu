# xuntu（寻途） — 本地科研精读工作台

> 从聚合筛选到原文精读，再到带溯源带走。

[![Version](https://img.shields.io/badge/version-0.2.0--beta.6-orange)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python: >=3.12](https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?logo=python&logoColor=white)](#快速开始)
[![Node.js: 22.18+ or 24+](https://img.shields.io/badge/Node.js-22.18%2B%20%7C%2024%2B-339933?logo=nodedotjs&logoColor=white)](#快速开始)

<!-- 版本和环境徽章随 pyproject.toml、apps/web/package.json 同步更新。 -->

xuntu 是一个本地优先的科研与技术精读工作台。日常先在订阅信箱刷 RSS、Hugging Face 与 GitHub 热榜，挑中后一键入库；再把 PDF 论文和网页技术文章放进同一个阅读器里，边读边选中翻译、查出处、留成高亮，框选截取图表与公式，写批注、笔记或整理论点，所有结论都锁回真实页码与原文位置；读完后一键带出处导出为 Markdown、Obsidian 资源包、Word 图文报告或离线 HTML。一个本地应用（Electron 桌面端或本机 Python 服务）、一个 SQLite 数据库和一个本地数据目录，离线可用，AI 按需配置，数据完全留在本机。

## 看一看

以下截图均来自本地运行界面（演示数据）：

**1. 聚合信息阅读（先筛再存）**：独立的订阅信箱汇总 RSS / Atom / OPML 与 Hugging Face / GitHub 日周热榜，支持未读、收藏、到期跟进提醒与定时拉取；只把确认值得读的条目点击「入库精读」送进文献库，避免海量资讯把精读列表塞满。

![订阅信箱：按源分组筛选、跟进提醒与一键入库精读](docs/images/01-inbox.webp)

**2. 批量入库与拖拽归类**：支持多选上传 PDF、「导入 ▾ → 批量导入」（一次混合导入本地 PDF 与多行链接 / DOI / arXiv 清单）、只读导入 Zotero 目录以及网页快照。列表支持 `Shift` 连续框选，拖动选中行或底部 `⋮⋮ 已选 N 篇` 手柄丢进左侧「我的分类」即可归类，并可一键批量复制 / 导出 BibTeX 或送入多篇对比矩阵。

![文献库与批量整理：分类树、多选拖拽归类与批量 BibTeX 工具条](docs/images/02-library-batch.webp)

**3. 本地 PDF / 网页双模态精读**：打开文档先只见原文，选中任意片段就能「译」（结合上下文翻译，并列出关键术语）或「查」（本文、全库与以往批注里的出处）；译文出来后点「留」，存成带译文批注的高亮。右键高亮可标「✗ 错 / ？ 疑」写朱批，关键证据可锁定出处，也支持手写墨迹。

![PDF 精读：选中原文后的操作条，以及侧栏里的翻译、关键术语与跨库出处](docs/images/03-reader-gloss.webp)

**4. 图表公式框选截录与精修**：在右侧「图表公式」面板可随时框选 PDF 中的图、表或公式，进入 PDF 八向手柄微调与 `✨ AI 校准`；支持非破坏性子图裁剪与矢量标注，公式支持「API 截图重识别」转 KaTeX / LaTeX 或手打修订，并配合个人/单篇宏库渲染。

![图表与公式框选截录：PDF 八向手柄微调框选、高分辨率裁图与 KaTeX 公式渲染](docs/images/04-materials-crop.webp)

**5. 笔记与一键带溯源导出**：想法随手记在侧栏的「笔记」里，需要时换成白板或论点框架来整理，也可以叫出内置助手「寻之」（它要写入的内容都先预览、经你确认）；读完在阅读器右上角「更多工具 ⋯ → 一键带溯源导出」即可直接带走带页码、原话引文与裁图的 Markdown / JSON、Obsidian 资源包（`.zip`）、Word 图文报告（`.docx`）或离线 HTML。

![笔记侧栏与一键带溯源导出：笔记回跳页码与 5 种溯源导出格式](docs/images/05-guide-export.webp)

更详细的分步操作、框选截图技巧与快捷键速查见 [图文使用指南](docs/user-guide.md)。

## 快速开始

### 桌面客户端（推荐）

到[官网](https://moxunzhi.com/#download)或 [GitHub Releases](https://github.com/guliqianxun/xuntu/releases) 下载对应平台的预构建客户端（内置本机 Python Sidecar，开箱即用）：

- **Windows**：`xuntu_*_win_x64-setup.exe`（安装包）或 `xuntu_*_win_x64_portable.zip`（免安装便携包）
- **macOS**：Apple Silicon 选 `arm64.dmg`，Intel 选 `x64.dmg`
- **Linux**：Debian/Ubuntu 选 `amd64.deb`，其他发行版选 `linux_x86_64.tar.gz`（解压后运行 `./run-xuntu.sh`）

Windows 安装版与 Linux 的 deb / AppImage 可在「设置 → 关于 → 软件更新」里直接更新；便携版与 macOS 版会提示有新版本，需到官网下载后替换。

如需从源码打包桌面端，在 `apps/desktop` 执行 `npm ci`，再按平台执行 `npm run build:win` / `npm run build:linux` / `npm run build:macos`。

### 本机源码运行

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/getting-started/installation/)，以及 Node.js 22.18+（22.x）或 24+。在仓库根目录执行：

```bash
uv sync --frozen --group dev
npm --prefix apps/web ci && npm --prefix apps/web run build
uv run --frozen uvicorn xuntu.main:app --host 127.0.0.1 --port 8010
```

浏览器打开 <http://127.0.0.1:8010>。数据默认存放在 `./data`（可用 `XUNTU_DATA` 指定独立目录）；Zotero 路径与 AI 模型服务均可在右上角「设置」中随时配置，不配置 AI 也可完整使用本地阅读、标注、框选截录、搜索、订阅与导出。

### Docker Compose

`cp .env.example .env && docker compose up --build -d`，详见 [Docker 部署与构建](docs/deployment.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [图文使用指南](docs/user-guide.md) | 带真实界面截图的端到端上手教程、框选截录说明与快捷键速查 |
| [功能与状态](docs/features.md) | 当前已支持与尚未实现的功能清单 |
| [内测使用与反馈导出](docs/beta-feedback.md) | 内测体验重点，以及如何预览并导出脱敏使用记录报告 |
| [阅读器与研读侧栏](docs/pdf-reader.md) | PDF / 网页阅读、选区标注、框选与快捷键细节 |
| [当前架构与代码导览](docs/architecture.md) | 兼容性契约、包分层、依赖规则与质量门禁 |
| [备份与恢复](docs/backup-and-restore.md) | `xuntu-backup@1` 迁移包导出、导入与断链 PDF 重连 |
| [Docker 部署与构建](docs/deployment.md) | 容器部署、数据卷升级与环境说明 |
| [安全边界](SECURITY.md) | 本机绑定、Host/Origin 校验、SSRF/XXE 与凭据隔离 |

完整文档索引（含框架规范、性能基线与范围约定）见 [docs/README.md](docs/README.md)。

## 许可

本项目基于 [MIT License](LICENSE) 开源。第三方依赖与论文原件各自保留原有许可；本项目不授予论文原文的再分发权。
