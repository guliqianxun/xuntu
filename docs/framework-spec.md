# xuntu 下一代框架与架构规范（v0.2 演进蓝图）

本文档定义 `xuntu` 从单机 PDF 论文阅读原型演进为 **Local-First 科研与技术素材研读工作台（Research Material Workbench）** 的产品边界、信息组织范式、运行时拓扑、数据与锚点协议及分阶段工程路线。当前已落地的模块结构与运行契约见 [当前架构与数据契约](architecture.md)。

> [!IMPORTANT]
> **工程收敛策略**：近期研发资源聚焦打磨 **姿态 A（Local-First 本机桌面工作台：Tauri v2 + Python Sidecar + 本地 SQLite）**，把 PDF 论文与网页技术文章的阅读、原子捕获与渐进式细节编排做到极致；云同步（B）、浏览器沙箱（C）与容器化团队扩展（D）仅保留底层接口与数据模型兼容，全部置于远期阶段实现。

---

## 1. 产品定位与核心原则

### 1.1 核心定位

`xuntu` 面向日常高频阅读**学术论文（PDF）**与**深度技术文章 / 博客（Web）**的科研与工程用户，支持从阅读时的零碎原子记录自然生长为高密度的论证结构与技术细节库，解决传统工具中**随手划词与深度思考断层**、**PDF 论文与网页博客分处两套体系**、以及**细节越积越多后淹没核心主线**三大痛点。

### 1.2 四条核心设计原则

1. **三层来源契约：底本不可变 · 高亮自由可变 · 证据确认固化**
   - **底本快照不可变（Immutable Snapshot）**：导入的 PDF 原件与抓取净化的网页快照以 `source_sha256` 锁定内容身份，系统绝不静默篡改底本；原网页改版或换用新版 PDF 时，作为新快照并存。
   - **阅读高亮自由可变（Mutable Reading Marks）**：阅读过程中的划词高亮、下划线、选区扩缩、颜色调整与随手批注属于**高频演化的草稿态**，允许随时自由增删修改，不施加不可变束缚，也不产生冗余修订垃圾。
   - **确认证据按需固化（Confirmed Anchor Pinning）**：草稿阶段的论点或笔记可直接引用可变高亮（随选区微调自动同步）；仅当用户**显式确认（Confirm）**某条论点依据、关系边或打样记录（或主动锁定证据）时，才将当时的精确引文与坐标铸造为不可变的 `Anchor` 快照。此后即便删改页面高亮，已确认证据依然完整可溯。
2. **认知分层与渐进式披露（Epistemic Separation & Progressive Disclosure）**
   - **横向认知性质分层**：显式区分 `reported`（原文明示）、`inferred`（读者或模型推断，必须附推理依据）与 `question`（待检验疑问）；自动模型抽取仅产出待审候选（`Proposal`），未经人工确认绝不混入正式研读结论。
   - **纵向由原子向庞大细节生长的渐进式披露**：顺应科研阅读“从零星直觉到严密体系”的真实认知过程——先零阻力捕获**原子信息（L0）**，再按需提炼聚合为**核心论点骨架（L1）**，并在骨架之下持续挂载**庞大细节网络（L2：实验条件、公式推导、边界反例、代码实现细节）**。阅读与回顾界面默认收敛展示高信噪比的 L1 骨架，按用户关注焦点逐层下钻披露 L2 细节与 L0 原文出处，做到“记得下海量细节，看得清主干脉络”。
3. **本机优先与离线闭环（Local-First & Zero Cloud Dependency）**
   - 核心研读全链路（导入、连续阅读、搜索、选文、框选、框架梳理、关系图编排、人工打样、备份导出）100% 在本机进程与本地 SQLite 内闭环完成，不依赖外部云服务或大模型即可独立运转。
4. **演进友好的清洁边界（Clean Adapter Boundary）**
   - 前端通过薄抽象层 `WorkspaceAdapter` 访问本机后端，数据库采用 UUID 主键、显式修订号与 `visibility_policy`（预留 `local_only` 涉密审稿标记），使当前专注单机桌面端的同时，不为远期云同步背负额外工程复杂度，也不给未来演进留重构死角。

---

## 2. 运行时拓扑与交付优先级

### 2.1 主线架构（姿态 A：本机桌面工作台）

近期唯一主线采用 **Tauri v2 原生桌面壳 + 受控 Python FastAPI Sidecar + 本地 SQLite（WAL）** 架构，直接复用并增强仓库现有的 `apps/web` 与 `src/xuntu` 代码资产：

```mermaid
flowchart LR
  subgraph DesktopApp["姿态 A · 主力桌面客户端 (Tauri v2 Shell)"]
    UI["统一研读界面 (apps/web)\n文献与博客库 · 阅读画布 · 渐进式研读侧栏"]
    Adapter["WorkspaceAdapter\n(本机 Loopback HTTP)"]
    UI --> Adapter
  end

  subgraph Sidecar["本机受控后端进程 (src/xuntu · FastAPI)"]
    API["领域模块\ncore / library / parsing / reader / knowledge / extraction"]
    SQLite[("本地 SQLite (WAL)\n可变高亮 · 原子记录 · 论点骨架 · 确认锚点")]
    Vault[("本机不可变底本仓\nsource.pdf + web-snapshot@1 + 静态资源")]
    ZoteroRO[("本机 Zotero 数据目录\n只读直连扫描")]
    API --> SQLite
    API --> Vault
    API -.->|"只读 SQLite URI + 路径边界"| ZoteroRO
  end

  Adapter --> API
```

### 2.2 交付姿态演进阶段划分

| 阶段优先级 | 交付姿态 | 定位与范围 | 当前策略 |
| --- | --- | --- | --- |
| **近期主线（P0）** | **姿态 A · Local-First 桌面端**<br>Tauri v2 + Python Sidecar | 个人日常科研与技术阅读主力（Windows / macOS / Linux），本机存储、Zotero 只读直连、单目录完整备份 | **集中全部精力优先落地（M1–M3）** |
| **保留现状（维护态）** | **姿态 D · 本机 CLI / Docker 单实例** | 兼容现有开发调试与个人内网单容器启动 | 保持现有 `Dockerfile` 与 `uvicorn` 启动兼容，不做多租户扩展 |
| **远期规划（后置）** | **姿态 B · 轻量云同步与在线阅读端** | 多设备增量同步、`source_sha256` 本机 PDF 自动配对、单篇只读分享 | **推迟至姿态 A 成熟稳定后（Post-M3）**；当前仅保持主键与修订字段兼容 |
| **远期规划（后置）** | **姿态 C · 浏览器 OPFS 零安装沙箱** | 免安装在线公开导读与试用体验 | **推迟至远期阶段**；仅保持前端 `WorkspaceAdapter` 解耦 |

---

## 3. 双模态素材接入与底本快照契约

系统将原有的 `Paper` 概念泛化为统一的 **`Material`（研读素材）**，通过 `media_kind` 区分 `pdf` 与 `web`，两者共用同一套分类树、原子捕获入口与渐进式研读侧栏。

### 3.1 PDF 学术论文（`media_kind = "pdf"`）

沿用现有严格底本校验链：
- 导入时保存不可变副本 `source.pdf`，记录全文件 `source_sha256`、字节数及每页几何基准（`width`, `height`, `rotation`, `media_box`, `crop_box`, `user_unit`）。
- 请求期内通过文件描述符与路径双指纹（设备号、inode、字节大小、纳秒级 `mtime/ctime`）检测并发替换或篡改。

### 3.2 网页技术文章与博客（`media_kind = "web"`）

日常研读的深度技术博客（如 Lil'Log、Distill、工程团队博客）、arXiv HTML 论文、OpenReview 审稿讨论串及 GitHub 技术报告，具有**动态脚本多、前端水合后 DOM 结构易变、外链易失效**的特点。因此，网页阅读不直接嵌入活网页或依赖脆弱的原始 XPath，而是固化为本机不可变的**规范化网页快照包（`web-snapshot@1`）**：

1. **三类本机采集入口**：
   - **URL 抓取归档**：本机后端在安全网络策略下（阻断私网 / 环回地址重定向，限制响应体积）拉取网页并提取正文。
   - **浏览器剪藏插件（Web Clipper）**：针对需登录态或前端动态渲染的页面（如 OpenReview 讨论、内部技术文档），由轻量浏览器扩展提取当前渲染后的正文子树，通过本机 Loopback 接口归档入库。
   - **本地单文件导入**：支持直接导入 `.html` / SingleFile 归档或 `.md` 技术文章。
2. **安全净化与结构化块级 AST（`WebDocumentAST`）**：
   - 剥离 `<script>`、`<iframe>`、事件处理器与无关导航噪声，解析为有序的**语义块序列（`WebBlock[]`）**，每个块分配快照内稳定单调的 `block_id`（如 `b-0001`）：
     - `heading`（`level: 1..6`, `text`，自动生成左侧章节目录树）
     - `paragraph`（纯文本 `text` + 行内富文本标记区间 `marks: bold | italic | code | link | math_inline`）
     - `code_block`（`language`, `code`，支持按行号区间选区与引用）
     - `math_block`（保留原始 LaTeX / MathML 源码 `tex`，前端使用 KaTeX 离线确定性渲染）
     - `table`（规范化二维单元格网格 `cells[row][col]`，单元格具备独立子 ID 以兼容抽取契约）
     - `figure`（将外链图片下载固化为本机内容寻址静态资源 `assets/<asset_sha256>.webp`，记录 `caption` 与尺寸）
     - `callout` / `review_comment`（适配技术提示框与 OpenReview 楼层讨论）
3. **内容寻址底本身份**：
   - 对规范化后的 `WebDocumentAST`（Canonical JSON）计算 SHA-256 作为 **`source_sha256`**；原网页更新后重新抓取会生成新快照（`supersedes_snapshot_id`），不覆盖旧快照底本。

---

## 4. 选文生命周期与多态锚点协议

### 4.1 从可变高亮到确认锚点的三态生命周期

为贴合真实阅读中“高频涂改划词”与“严肃沉淀证据”的不同节奏，选文与证据采用显式三态流转，**绝不把日常高亮僵化为不可变负担**：

```mermaid
stateDiagram-v2
  [*] --> Highlight: 划词 / 框选 / 随手批注
  Highlight --> Highlight: 自由改色 · 扩缩选区 · 修改随笔
  Highlight --> Deleted: 随手删除 (零历史包袱)
  Highlight --> DraftRef: 挂入草稿态原子卡片 / 论点草稿
  DraftRef --> DraftRef: 跟随原 Highlight 选区微调同步更新
  Highlight --> ConfirmedAnchor: 显式确认打样 / 锁定论点证据
  DraftRef --> ConfirmedAnchor: 确认定稿 (Confirm / Pin)
  ConfirmedAnchor --> ConfirmedAnchor: 永久保留精确引文与底本坐标\n(即使原 Highlight 被改色或删除)
```

- **态 1 · 可变阅读标记（`Highlight`）**：保存在 `highlights` 表，支持高频增删、修改颜色标签、扩缩边界与编辑边栏批注。
- **态 2 · 草稿态引用（`Draft Evidence Ref`）**：在用户尚未定稿时，原子笔记或论点草稿直接关联 `highlight_id`；若用户发现少划了半句话并调整了高亮范围，草稿引用自然同步最新选区，无需删掉重连。
- **态 3 · 确认态证据锚点（`Confirmed Anchor`）**：当用户将某条术语/事实标记为「已确认」、或将论点证据点击「锁定/确认定稿」时，系统提取当时的引文、坐标与 `source_sha256` 写入只追加不修改的 `anchors` 表（内容寻址 ID）。此后视觉高亮层可自由清理，确认态证据不受任何影响。

### 4.2 多态原文定位结构（`Locator`）

无论是可变 `Highlight` 还是固化后的 `Anchor`，其底层定位载荷（`locator`）统一采用按 `anchor_kind` 判别的联合结构，使右侧研读侧栏无需感知左侧是 PDF 还是网页：

```json
{
  "anchor_kind": "web_block",
  "source_sha256": "bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697",
  "quote": "FlashAttention uses tiling to prevent materializing the N×N attention matrix in HBM.",
  "locator": {
    "block_id": "b-0042",
    "start": 12,
    "end": 96,
    "selector": {
      "prefix": "To overcome memory bandwidth bottlenecks, ",
      "exact": "FlashAttention uses tiling to prevent materializing the N×N attention matrix in HBM.",
      "suffix": " This reduces HBM accesses from O(N^2) to..."
    }
  }
}
```

| `anchor_kind` | 适用媒介 | 核心定位字段（`locator`） | 完整性与降级策略 |
| --- | --- | --- | --- |
| `pdf_native` | PDF 原生文字层 | `pageIndex`, `rects`, `additionalPages?` | 校验页码范围与正面积归一化矩形；确认锚点对应的原高亮被删改后，支持按固化坐标临时回显或页级跳转 |
| `pdf_machine` | PDF 机器识别层 | 上述坐标 + `xuntu_text_source`（`mineru_layout` 片段链与码点偏移） | 服务端签发核验凭据，拒绝跳段、乱序或跨层混选 |
| `pdf_region` | PDF 图表/公式框选 | `pageIndex`, `rects`（单框裁剪区）, `region_role: figure \| table \| equation` | 由当前已验证 PDF.js 实例实时裁剪渲染预览，不持久化位图缓存 |
| `web_block` | 网页文章语义块 | `block_id`, Unicode 码点 `[start, end)`, `line_range?`（代码块）, `selector`（前后缀引文） | 同快照校验 `block.text[start:end] === quote`；跨新版网页快照迁移时用 `selector` 匹配重锚，歧义时标记 `historical` |
| `web_figure` | 网页归档图表/公式 | `block_id`, `asset_sha256?`, `crop_rect?` | 直接从本地归档静态资源包或离线 KaTeX 渲染预览 |

---

## 5. 渐进式披露信息架构与统一本地存储

### 5.1 从原子信息到庞大细节的三层生长模型（L0 → L1 → L2）

针对科研阅读中“初读只抓零散要点，深读与复现时细节急剧膨胀”的特征，领域模型与 UI 交互统一按三层渐进式披露组织：

```mermaid
flowchart TB
  subgraph L0["L0 · 原子捕获层 (零阻力随手收集 · 允许未归类游离)"]
    A1["可变高亮与页边随笔 (Highlight)"]
    A2["原子术语 / 概念卡 (Atomic Term)"]
    A3["单条观察 / 原始数值 / 疑问卡 (Atomic Note & Question)"]
    A4["图表 / 公式 / 代码片段裁剪框"]
  end

  subgraph L1["L1 · 论点主干层 (默认收拢视图 · 一眼把握全文骨架)"]
    C1["核心主张卡片 (Claim Summary)"]
    C2["关键支撑与成立边界摘要 (Key Grounds & Scope)"]
    C3["方法主维度对比表 (Headline Comparisons)"]
  end

  subgraph L2["L2 · 深度细节与关系展开层 (按需下钻展开 · 承载庞大细节)"]
    D1["局部论证关系子图 (支持 / 限定 / 质疑 / 隐含前提)"]
    D2["完整公式符号释义 · 超参实验条件矩阵 · 代码实现细节"]
    D3["认知状态审计链 (明示 reported / 推断 inferred / 待核实 question) & 确认锚点原文预览"]
  end

  L0 -->|"拖拽归拢 / 提炼升格"| L1
  L1 <-->|"点击卡片或节点按需下钻披露"| L2
  L0 -.->|"直接挂载为底层细节支撑"| L2
```

1. **L0 原子层（先记下来，不强求立刻归类）**：阅读时一键划词、框选图表公式、记一个陌生术语或抛出一句疑问，默认落入该素材的「原子收件箱（Inbox）」或页边流，无需打断阅读心流去填结构化大表。
2. **L1 骨架层（默认呈现的高信噪比主视图）**：二遍阅读整理时，将相关的 L0 原子卡片拖入或提炼为 2–5 条核心论点（`Claim`）。侧栏默认折叠深层分支，只呈现每条论点的主张概括、核心认知状态徽章与关键证据计数。
3. **L2 细节层（按需无限下钻，不污染全局视野）**：点击任一论点、比较项或关系图节点时，才渐进展开其挂载的全部实验设置、公式推导步骤、子级反例讨论、跨段推理链与原文裁剪切片。关系图同样支持**按论点局部聚焦子图**与**节点折叠（Collapse Subtree）**，避免上百个原子细节同时铺满画布。

### 5.2 统一本地 SQLite 规范化表结构

将当前分散在浏览器 `localStorage`（`ReadingGuide`）、单行 JSON Blob（`knowledge.sqlite3`）和独立 JSON 文件（`pdf_annotations.json`）中的数据，**统一收敛至本机主数据库 `xuntu.sqlite3` 的关系表**，大体积底本文件保留在数据目录中：

```mermaid
erDiagram
  MATERIALS ||--o{ MATERIAL_SNAPSHOTS : "snapshots"
  MATERIAL_SNAPSHOTS ||--o{ HIGHLIGHTS : "mutable_marks"
  MATERIAL_SNAPSHOTS ||--o{ ANCHORS : "confirmed_pins"
  MATERIALS ||--o{ ATOMIC_UNITS : "L0_inbox_and_samples"
  MATERIALS ||--o{ CLAIMS : "L1_core_backbone"
  CLAIMS ||--o{ ARGUMENT_ITEMS : "L1_L2_progressive_details"
  CLAIMS ||--o{ COMPARISONS : "structured_contrasts"
  EVIDENCE_LINKS }o--|| HIGHLIGHTS : "draft_follows_mark"
  EVIDENCE_LINKS }o--|| ANCHORS : "confirmed_freezes_pin"

  MATERIALS {
    text id PK "UUID"
    text media_kind "pdf | web"
    text active_snapshot_id FK
    text title
    text origin_url "nullable"
    text visibility_policy "default | local_only"
    int created_at
    int updated_at
  }

  MATERIAL_SNAPSHOTS {
    text id PK
    text material_id FK
    text source_sha256
    int byte_size
    text metadata_json "pdf_info or web_meta"
    text supersedes_id "nullable"
    int captured_at
  }

  HIGHLIGHTS {
    text id PK "高频可变阅读标记"
    text snapshot_id FK
    text mark_type "highlight | underline | region | note"
    text color
    text quote
    text comment
    text locator_json
    text sort_index
    int updated_at
  }

  ANCHORS {
    text id PK "确认后固化的内容寻址锚点"
    text snapshot_id FK
    text source_sha256
    text anchor_kind
    text quote
    text locator_json
    int pinned_at
  }

  EVIDENCE_LINKS {
    text id PK "统一管理草稿引用与确认固化"
    text owner_type "atomic_unit | claim | argument_item | comparison | relation"
    text owner_id
    text state "draft | confirmed"
    text highlight_id FK "nullable (draft 态跟随高亮变化)"
    text anchor_id FK "nullable (confirmed 态永久绑定不可变锚点)"
  }

  ATOMIC_UNITS {
    text id PK "L0 原子术语 / 观察 / 疑问 / 公式摘记"
    text material_id FK
    text unit_kind "term | observation | question | snippet"
    text epistemic_status "reported | inferred | question"
    text review_state "draft | confirmed | archived"
    text title
    text body_json "渐进式扩展字段 (分类/条件/公式)"
    text revision_id
  }

  CLAIMS {
    text id PK "L1 论点主干"
    text material_id FK
    int sort_order
    text title
    text summary
    text detail_markdown "L2 下钻深度笔记与公式推导"
    text revision_id
  }

  ARGUMENT_ITEMS {
    text id PK "L1/L2 分级支撑与细节节点"
    text material_id FK
    text claim_id FK "nullable"
    text parent_item_id FK "nullable (支持多级渐进折叠)"
    text role "evidence | premise | boundary | alternative | test | detail"
    text epistemic_status "reported | inferred | question"
    text review_state "draft | confirmed"
    text summary "L1 折叠态一行摘要"
    text detail_body "L2 展开态详尽说明"
    text revision_id
  }

  RELATIONS {
    text id PK
    text scope_kind "claim | material | topic"
    text scope_id
    text source_ref_json
    text target_ref_json
    text relation_type "supports | qualifies | challenges | warrants | contrasts_with | refines"
    text review_state "draft | confirmed"
    text explanation
    text revision_id
  }

  CANVAS_LAYOUTS {
    text scope_key PK
    int version
    text viewport_json
    text collapsed_ids_json "记录关系图中折叠收拢的节点子树"
    text node_positions_json "纯视觉坐标，拖动不产生语义修订"
  }
```

### 5.3 平滑兼容与单目录备份

- **浏览器旧指南一键入库**：提供迁移接口将现有浏览器 `localStorage` 中的 `ReadingGuide` 记录导入上述本地 SQLite 表，彻底消除“换端口或清浏览器缓存丢框架笔记”的隐患。
- **历史数据无损升级**：已有的 `pdf_annotations.json` 迁入 `highlights` 表，已固定的 `knowledge.sqlite3` 证据迁入 `anchors` 与 `atomic_units` 表，原文件保留只读备份。
- **完整单目录可移植**：所有底本快照、可变高亮、L0–L2 研读结构与分类均收敛于单一数据目录，桌面端直接支持目录级备份与单篇便携包导出/导入。

---

## 6. 统一解析与候选抽取契约

自动候选抽取定位为 **辅助补充 L0 原子术语与 L2 实验细节的外部候选源**（默认不干扰纯人工阅读流），解析层向抽取层输出统一的 `SourceUnit` 序列契约：

| 来源媒介 | 上游输入 | 标准化产物 | 引用粒度与几何回显 |
| --- | --- | --- | --- |
| PDF + Metrail | `metrail-*.jsonl` + `structure-*.json` | `source_text`, `source_table`, `table_cell` | Unicode 码点偏移 + 归一化词框 `spans` |
| PDF + MinerU | 保留的 `mineru-*.zip` 内容列表与布局 | `mineru-source@1` + `mineru-layout@1` | 页级来源校验 + 行级跨度框 |
| 网页技术文章 | 净化后的 `web-snapshot@1` AST | 直接映射 `heading / paragraph / code_block / math_block / table / table_cell` | 零 OCR 损耗；精确到字符偏移或代码行号 |

所有模型抽取产物始终保持候选态（`Proposal`）；只有当用户在侧栏中显式采纳某条候选进入自己的研读库并点击确认时，才转化为正式 `atomic_units` / `argument_items` 并铸造 `anchors`。

---

## 7. 安全模型与信任边界

1. **本机进程与局域网防护（已落地加固）**：
   - **防 DNS 重绑定（Host Allowlist）**：HTTP 入口强制校验 `Host` 请求头（默认仅允许 `127.0.0.1`、`localhost`、`[::1]` 及显式配置的 `XUNTU_BIND_HOST` / `XUNTU_ALLOWED_HOSTS`），阻断恶意网页通过 DNS 重绑定读取本机文献库。
   - **跨站写入防护**：写方法强制校验 `Origin` 与受信任请求基址一致；桌面端 Sidecar 模式下可进一步绑定每次启动随机生成的本机会话令牌。
   - **密钥源绑定（Origin-Bound Credentials）**：每个模型密钥只发往填写它时的服务地址。设置里保存的密钥连同地址存在 `.credentials.json`，改地址或导入迁移包后要重新填写；环境变量里的密钥由 `_BASE_URL` 或 `_ALLOWED_ORIGINS` 指定地址，没指定就不发送。
2. **网页抓取与零信任渲染边界**：
   - **SSRF 防护**：本机 URL 抓取器在解析后校验目标 IP，拒绝环回地址、私网段、链路本地与云元数据地址，仅允许 `http/https`。
   - **XSS 零信任渲染**：前端 `WebArticleReader` 绝不使用 `dangerouslySetInnerHTML` 渲染原始 HTML，仅通过 React 组件树渲染受检的 `WebBlock` AST；公式经 KaTeX 安全模式离线渲染。
3. **桌面系统凭据保管**：
   - 姿态 A 桌面端接入操作系统原生凭据库（Windows Credential Manager / macOS Keychain / Secret Service）保存可选的解析或模型 API Key，不以明文落盘至 `xuntu.sqlite3` 或备份包。（尚未实现。现在保存在数据目录的 `.credentials.json`：Windows 上加密，其他系统上是明文，复制整个数据目录会带上，见[数据备份与恢复](backup-and-restore.md)。）

---

## 8. 代码仓库模块化边界（当前已对齐结构）

- **后端 `src/xuntu/`**：
  - `core/`：运行时版本化配置（`settings.py`）、单写者目录锁（`data_lock.py`）、部署自省信息（`app_info.py`）。
  - `library/`：不可变底本存储（`paper_store.py`）、本地与多来源分类树（`organization.py`）、只读 Zotero 库扫描与流式上传（`zotero_library.py`, `zotero_upload.py`）。
  - `parsing/`：PDF 与结构规范化（`document.py`）、已核验解析快照（`parse_artifacts.py`）、Metrail 队列（`parse_jobs.py`, `metrail.py`）、MinerU 归档与布局解码（`mineru_*.py`）、词元原文接口（`token_graph.py`）；M2 网页净化快照模块 `web_snapshot.py` 将并入此包。
  - `reader/`：阅读工作区适配（`reader_workspace.py`, `paper_reader.py`）、坐标与锚点策略（`pdf_positions.py`, `pdf_anchor_policy.py`）、原生标记与机器文字核验凭据（`pdf_annotations.py`, `machine_text_*.py`, `reader_machine_text.py`）。
  - `knowledge/`：知识与样例类型契约（`knowledge_types.py`, `research.py`）、原子修订图（`note_graph.py`）、便携快照与导出（`reading_export.py`）。
  - `extraction/`：两阶段候选抽取、错误诊断、受限定向修复、任务持久化与源绑定模型调用（`extraction*.py`）。
- **前端 `apps/web/`**：
  - `src/app/`：全局工具栏、服务器设置、API 客户端（后续演进为 `WorkspaceAdapter`）、偏好与加密兼容层。
  - `src/library/`：素材库列表、多级分类导航、导入弹窗与解析状态面板。
  - `src/reader/`：连续虚拟化 PDF 页面、选区、框选、搜索、重叠批注选择、分栏布局与进度；M2 新增 `WebArticleReader.tsx` 并入此域。
  - `src/guide/`：L1 论点主干与 L2 渐进式展开视图、可折叠关系图画布、原文裁剪预览与拖拽关联。
  - `src/knowledge/`：L0 原子术语/事实打样、并发去重知识请求客户端与历史修订组件。
  - `src/extraction/`：候选抽取面板、证据溯源、术语词云/出现图谱与阅读器临时高亮层。
  - `tests/`：全部前端模块与组件状态确定性测试套件。

---

## 9. 分阶段落地路线图与实测验收约定

> [!TIP]
> **阶段交付与本机实测验收约定**：每个里程碑及子切片完成时，均同步完成前端生产构建与本机受控服务启动，提供**可直接浏览器访问的本地测试地址（如 `http://127.0.0.1:<port>`）**及对应的交互验收清单，经人工实测通过后再推进下一阶段。

### 9.1 近期主线（聚焦姿态 A：M1 – M3）

```mermaid
flowchart LR
  M1["M1 · 本地统一底座与渐进式模型\n可变高亮/确认锚点分离 + L0/L1/L2 入库"] --> M2["M2 · 网页文章/Blog 本地阅读\nweb-snapshot@1 + WebArticleReader"]
  M2 --> M3["M3 · 姿态 A 桌面客户端发布\nTauri v2 + Python Sidecar + Zotero 直连"]
```

1. **M1 · 统一本地 SQLite 底座与渐进式披露模型**
   - 在 `xuntu.sqlite3` 落地 `materials / material_snapshots / highlights / anchors / evidence_links / atomic_units / claims / argument_items / comparisons / relations / canvas_layouts` 表。
   - 打通**可变高亮（`Highlight`）→ 草稿跟随引用（`Draft Ref`）→ 确认固化锚点（`Confirmed Anchor`）**完整生命周期。
   - 将前端 `src/guide/` 从 `localStorage` 迁移至本地后端存储（提供旧浏览器指南一键导入），并在侧栏与关系图中完善 L0 原子收件箱、L1 骨架折叠与 L2 细节下钻交互。
2. **M2 · 网页技术文章 / Blog 本地快照阅读**
   - 实现本机 URL 净化抓取器与 Web Clipper 本地接收接口，生成 `web-snapshot@1` 块级 AST 与本地静态图片资源包。
   - 在 `apps/web/src/reader/` 实现 `WebArticleReader`（支持章节目录、代码块行选区、离线 KaTeX 公式与图片预览），产出的 `web_block` 标记与 PDF 无缝共用同一套 L0–L2 研读侧栏与跨素材专题对比图。
3. **M3 · 姿态 A（Local-First 桌面端）正式封装**
   - 引入 Tauri v2 桌面壳托管前端与 Python Sidecar 进程生命周期（自动端口分配、本机会话令牌、退出优雅回收、单实例锁）。
   - 完善本机 `~/Zotero` 数据目录无感只读直连与增量刷新、系统凭据库集成及一键数据目录备份/恢复向导，形成独立可分发的跨平台安装包。

### 9.2 远期预留扩展（Post-M3 Backlog，暂不排期）

待姿态 A 桌面端的核心阅读与渐进式研读体验完全打磨成熟后，再按实际跨端与协作需求评估启动：
- **姿态 B（轻量云同步与在线阅读端）**：基于本地事务 `sync_outbox` 与云端单调游标实现增量同步；`local_only` 素材硬性物理隔离；可变高亮与画布坐标采用轻量同步，确认态语义记录冲突保留双分支供用户比对；同 `source_sha256` 的本地 Zotero PDF 跨设备自动免上传挂接。
- **姿态 C（浏览器 OPFS 零安装沙箱）**：通过 `WorkspaceAdapter` 的纯前端 WASM SQLite + OPFS 实现官网免安装导读体验。
- **姿态 D（团队/内网容器化协作扩展）**：在现有单实例 Docker 部署基础上评估可选的认证网关与只读导读分享页。
