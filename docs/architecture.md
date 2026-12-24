# 当前架构与代码导览

xuntu 是一个 Local-First 桌面与本机 Web 应用：由一个 Python 3.12+ FastAPI 后端包（`src/xuntu/`）、一个 React + TypeScript 前端（`apps/web/`）与可选的 Electron 跨平台桌面壳（`apps/desktop/`，统一 Chromium 内核，适配 Windows / Linux / macOS）组成，全部状态收敛在一个 SQLite 数据库和一个本机数据目录中。

本文记录**代码如何组织**与**不可破坏的兼容性契约**。面向产品的三态证据与长期演进规范见 [framework-spec.md](framework-spec.md)；当前已支持功能清单见 [features.md](features.md)。

## 兼容性契约（不可破坏）

旧版本产生的数据目录、SQLite 数据库与迁移包在升级后必须继续可用，以下边界不可静默破坏：

| 边界 | 约束 |
| --- | --- |
| 数据目录布局 | `xuntu.sqlite3`（WAL）、`<paper_id>/source.pdf` 或 `web_snapshot.json` 与静态资源、`.credentials.json`（隔离密钥）、`.xuntu-server.lock` 单进程目录锁；拒绝跟随指向数据目录外的符号链接。 |
| 数据库迁移 | `core/schema_migrations.py` 以 `PRAGMA user_version` + `schema_migrations` 表按序幂等迁移；只追加新版本，不篡改旧迁移，高版本库安全拦截。升级会写库之前，`core/upgrade_backup.py` 先在 `upgrade-backups/` 留一份旧库，留不成只记日志。`MIGRATIONS` 只在文件顶层写一次，写成带类型注解、逐条写全的字面量元组（`MIGRATIONS: <类型> = (…)`），别处不再绑定、改写或删除它。 |
| 凭据与运行设置 | 模型密钥的优先级为配置自己的密钥 > 环境变量 > 几个配置共用的密钥，其余凭据为环境变量 > `.credentials.json`；API 仅返回脱敏掩码；Windows 上结合 DPAPI 加密，POSIX 上是明文、权限 `0o600`；授权码在 `.license.json`，各系统上都是明文；复制整个数据目录会带上这两个文件；凭据绝不进入 `xuntu.sqlite3` 或迁移包。每个模型密钥和它的服务地址一起存，只由 `resolve_ai_api_key()` 读出并核对地址，地址不同就不发送。 |
| 「寻之」助手兼容 | 保持 `agent_sessions`、`agent_messages`、`agent_proposals` 表名、`/api/agent/*` 路由前缀与 `PiAgentService` 契约不变；所有写库或外部抓取必须走 `propose_*` 两步预览确认流。 |
| 数据与导出协议 | `xuntu-backup@1` 迁移包、`web-snapshot@1` 网页快照、`metrail-source@1` 解析产物、`xuntu-latex-macros@1` 宏包、`xuntu-field-pack@1` 字段分享包与 `xuntu-usage-report@1` 脱敏使用报告保持向后兼容。 |
| 三态证据不变量 | 高亮（`highlights`）自由可变；草稿引用随高亮同步；经 `POST /api/papers/{ident}/anchors/pin` 锁定后的锚点（`anchors`）按 `source_sha256` + 坐标 + 引文固化，后续删改高亮不得影响已确认证据。 |
| 网络与安全边界 | 默认绑定 `127.0.0.1`，中间件校验 `Host` 白名单（防 DNS 重绑定）与写请求 `Origin`；所有外部 URL 及重定向每一跳经 `validate_public_url()` 阻断私网/回环/元数据 IP，XML 解析禁 DTD/Entity（防 XXE）。 |
| 阅读记录 | `reading_events`（第 5 版迁移建表，第 6 版加 `open`）只追加：每种动作每个对象一行，删改原内容不撤销；`open` 由打开文献的 `POST /api/papers/{id}/touch`（和「最近阅读」同一个接口）写入，对象是读者本地的日期，所以同一篇一天一行；其余只由阅读器的保存接口按“保存前没有的 id”写入。导入、恢复、同步、迁移与寻之起草的内容不写。时间列名为 `created_at`，同步比对时不计，两边各留自己的时间。随 `xuntu-backup@1` 与设备间同步按文献携带，不进入使用统计与反馈导出。 |
| 寻之的记性 | `xunzhi_memory`（第 5 版迁移）只记“提过哪些读者原话、提过几次、最近一次、是否不再提”，不存正文；“提过”的行上限 300 行，先忘最久没提的；“不再提”的行永不淘汰。“提过”和“不再提”都只留在本机，不进入 `xuntu-backup@1` 迁移包，也不参与设备间同步；「清空它的记性」只清本机。不进入使用统计与反馈导出。读接口不写库。 |
| 保存回执 | `save_receipts`（第 10 版迁移）：打开着的页面给自己的保存编号（`PATCH /api/topic-spaces/{id}` 可选的 `save`），服务端在写入的同一个事务里记下每个页面最近一次写没写、什么时候、冲突了哪些行；页面没等到回应时用 `POST …/saves/settle` 问，问到时还没到的那次就此作废，晚到也不写。不带 `save` 的请求不留回执，行为和原来一样。比最近一次更早的编号，写和问都回 409，不说「没写」。回执不在了（被清掉，或画布删掉后又导回来）和从来没存过分不开，都当作没写。两个时间不能并成一列：`written_at` 是这个页面最近一次真正写入的时间，之后同一块画布上的每次写入都要晚于它，编号作废也不抹掉；`changed_at` 是最近一次真的改动了内容的时间，列表里的「最近修改」只看它，全部冲突或内容没变的保存不动它。按写入先后（`seq`）只留最近 1 万个页面，不看时钟；画布删除时一起删。只在本机有意义，不进入 `xuntu-backup@1` 迁移包，也不参与设备间同步。 |
| 画布的关系可以悬空 | 一次保存只改它点名的行（#80）。线的两端（`topic_space_edges`，第 11 版迁移去掉指向卡片的外键）和卡片在哪个框里（`frame_id`）都可以指向已经不在的东西：删卡不删它的线，删框不改里面的卡，写线、写卡时也不检查那一头在不在。指向不在的卡片的线留在库里、不显示，卡片回来（撤销，或从迁移包导入）就又显示。凡是数线或带走线的地方，保存和导入时的上限、迁移包、自定义的连线类型，都用 `topic_spaces.SHOWN_LINES`，只算两端都在的；读画布时照样把不显示的线给页面，否则页面撤销时会当成新的线写回去。不显示的线目前不清理。页面上，看不见的线不算在屏幕上（`saving-core.ts` 的 `shows`）：它在别处变了不清空撤销，撤销和重做时照库里现在的样子留着，要是它带着别处改过的字又显示出来，更早的撤销步骤随之清空；刚在这里画或改过、却因为别处删了卡而不再显示的，要提示。画线、线的编辑和类型列表都从 `TopicCanvasPage` 的 `edges` 来，只在那里滤一次。 |
| 使用统计隐私边界 | 仅存本机 SQLite，绝不静默上传；只记录固定路由模板、白名单 UI 功能键、HTTP 状态码与匿名整数规模，绝不记录文档标题、原文、路径、URL 或密钥。 |

## 代码布局与依赖方向

后端依赖严格按下列顺序**只允许上层导入下层**，现存反向债务由 [tests/test_layering.py](../tests/test_layering.py) 逐条冻结（只减不增）：

```text
src/xuntu/
  core/        底层无业务依赖：schema_migrations、settings、ai_provider（多角色模型路由）、
               credentials、license/ed25519、errors（DomainError）、data_lock、
               app_info、limits、paper_types、paper_records（文献记录唯一的读写口，见「数据在入口认一次」）、
               materials（工作台的建表，和存文献时在 materials 表里登记的那一行；哪层存文献都用它）、
               usage_stats（本机埋点、错误分桶与脱敏导出）、
               reading_events（读者打开文献和在阅读器里亲手做的动作，当时记一笔，只追加；「足迹」只读它）、
               xunzhi_memory（寻之提过哪些读者原话、哪些不再提；种类 + 键 + JSON，“提过”上限 300 行；只在本机）、
               save_receipts（打开着的页面编了号的保存写没写：每个页面一行，留最近 1 万个；只在本机）、
               appearance_backgrounds（有界壁纸表：12 张 / 单张 5 MB / 合计 40 MB，文件在 appearance/backgrounds/；只在本机，不进迁移包）、
               source_pdf（每篇原文 PDF 的位置与校验后打开；parsing 经它读原文，不再上引 library）
  parsing/     输入固化与解析：parse_jobs（解析队列和它的路由）、parse_result（解析完的文献怎么给人看：
               按页、Markdown、图表公式）、local_vlm、vlm_bbox_loop、cloud_parse、
               arxiv_companion、web_snapshot（SSRF/XXE 防护）、web_import_worker、
               doi_lookup（粘贴的一行是 DOI、arXiv、PDF 还是网页；到 OpenAlex / Crossref 查 DOI 题录）、
               format_plugins、latex_parser、document、parse_artifacts、
               source_builder、pdf_figure_extractor、pdf_vector_crop、token_graph
  library/     文献库与聚合信箱：paper_store、paper_hierarchy、paper_batch、
               organization、zotero_library/upload/import_enricher、scholarly_sources、
               metadata_extractor、search_index（FTS5 + 中文二元）、
               web_import_jobs（网页导入队列）、web_papers（导入结果落库：网页快照、伴随 HTML、
               下载来的 PDF、DOI 题录，和按网址查重）、
               rss/（订阅信箱：parse 读订阅源内容、fetch 抓取、store 表和行、save 取正文与存入文献库、
               schedule 订阅与 RssScheduler、discover 从网页找订阅源、routes）、rss_adapters（热榜等来源）、
               paper_critique（判语/朱批）、
               custom_fields（自定义字段的表、校验、期刊映射规则与读时投影；值表只存用户显式填写/清空）、
               custom_fields_routes（字段接口、请求体与字段分享包的导入预演）、
               answers（文献列表、单篇、首页三个接口回答的类型）
  reader/      双模态阅读接口：paper_reader、reader_workspace、web_reader（网页导入与阅读的路由）、
               web_highlights（网页高亮的读和整份写）、
               reading_positions（阅读位置：PDF 记页，网页 / 电子书等流式文档记段落，浏览器只留即时副本，较新的为准）、
               figure_editor（图表裁剪/公式 OCR/墨迹）、latex_macros、
               annotations、pdf_annotations/positions/anchor_policy、machine_text_*
  knowledge/   精读梳理与带溯源导出：workbench_store（SQLite 规范化工作台表）、
               analytics、footprints（「足迹」：从 reading_events 算车上的书、按分类的书架和最近 12 周的路）、
               recall（「寻之记得你写过」：只引读者原话，不调用模型）、multi_paper（跨篇对比）、selection_assist（划选译与预填）、excerpt_match（模型抄的原话在原文里找回原样那一段，#57）、
               topic_spaces（跨文献专题画布：画布、框、卡、线各一行，按行写，一行不带动另一行；卡片只存指向哪篇文献，或文献里的哪一处：论点、高亮、锁定出处、图表条目、朱批、笔记；内容读的时候由 knowledge/topic_objects.py 从各自的表取，读不写库；透镜框的轴在框的 binding_json，卡自己在轴上记的值在卡片的 attrs_json.slices，文献的年份和字段值读的时候一并给出；同时算出原处现在的几段摘要（判语、朱批、原处自己的字，`ref.now`），卡在 `attrs.seen` 里记下看过的，页面比两者，服务端写卡时只补没有的段）、
               selection_lookup（划选本地查出处）、graph_synthesis、critique_review（AI 审读）、
               reading_export（Markdown/JSON 快照）、canvas_export（Obsidian ZIP/Word/HTML）、
               note_graph/knowledge_types/research
  agent/       科研助手「寻之」：pi_agent、registry、proposal_versions（确认建议前比它会盖掉的内容变没变）、tools_library/discovery/rss/formula/pi_mentor、
               tools_topic_canvas（寻之填框 #57：从框发起的一轮只挂文献库和这个包；摘录在服务端对着原文核验，
               knowledge/excerpt_match.py 比对；确认后 PDF 高亮走 pdf_annotations.save_workspace，网页高亮走
               web_highlights.write_web_highlights，同步高亮表、写网页高亮和 topic_spaces.send_items 在一个事务里）

  main.py              FastAPI 应用装配、安全中间件、使用统计中间件与生命周期
  data_migration.py    /api/migration/* 路由，并保留拆分前调用方用过的全部名字
  migration/           xuntu-backup@1 迁移包：common（格式常量、条目校验、公共工具）、
                       paper_files（每篇旁的批注 / 笔记图 / 解析文件）、bundle（写包与读包合并）、
                       registry（域的有序清单）、domains/（papers、organization、knowledge、
                       topic_spaces、reading、agent、rss、custom_fields：各自的表、建表、导出与合并）、
                       tables（全库每张表的归属、建表处、是否进迁移包与对等同步）、inventory（盘点与断链重连）
  peer_sync.py         设备间按分类同步（清单比对 + 记录包 + 断点续传 PDF），复用 migration 的导出与合并
  desktop_sidecar.py   Electron 桌面端受控回环 Sidecar（独占端口、XUNTU_READY 握手、会话令牌）
```

配套前端与桌面壳：

```text
apps/web/src/
  app/         全局工具栏、主题与偏好、设置、数据迁移、API 封装、本机埋点队列（usage.ts）
               保存层（saving-core.ts 是规则：库里确认过的、已发出还没回应的、屏幕上的三层，没等到回应先问再决定；
               saving.ts 是定时器和页面事件：断网重试、切到后台、关页时发什么、什么时候问）；目前只有画布用它
  library/     文献库首页（PaperLibrary）、订阅信箱（RssFeedView）、Zotero 导入、
               馆藏中心（AnalyticsCenterDialog、PaperComparisonDialog、UsageHabitsPane）
  reader/      统一阅读壳层（ReaderShell、ReaderToolbar）、连续 PDF 阅读器（PaperReader）、
               流式网页/电子书阅读器（WebArticleReader、useFlowPlace、flow-typography）、
               划选「译/查/留」（SelectionGloss、useSelectionGloss）、图表面板、显式 surface 隔离墨迹与统一带溯源导出菜单
  guide/       阅读侧栏（ReadingGuide）：笔记列表（ObjectStreamPanel）、论点框架、关系图与白板（InfiniteObjectCanvas）
  canvas/      跨文献专题画布：页面（TopicCanvasPage）和它的页头（TopicCanvasHead）、卡（TopicCard）、
               框（TopicFrameBox）、连线标签（TopicEdgeLabel）、「原处有变」（ChangePopover）、放文献（AddPapersDialog），
               几处共用的在 TopicParts；内容怎么改（topic-canvas）、怎么分区保存（topic-saving）、
               撤销与提示（useTopicSpace）、读者看到哪里（useCanvasPlace、canvas-place）、
               透镜框的落位与拖动（lens：纯函数，只在画的时候算）、它在页面上的状态（useLens）
               和它的轴、托盘、底面菜单（LensParts）
  critique/    判语印章、朱批标记与 AI 审读候选采纳流
  agent/       「寻之」SSE 流式抽屉与两步确认提案卡片
  ui/          通用原子组件、零信任 Markdown + KaTeX 渲染，以及画布底座（不认识卡片上放的是什么）：
               镜头与坐标（canvas-geometry、useCanvasCamera，白板与推荐脉络共用）；
               卡片交互（canvas-board、useCanvasBoard、CanvasEdgeLayer：拖卡、改大小、拉线、
               连线与线中点标签位、选中与键盘删除、适应全部，白板在用）；样式在 canvas.css

apps/desktop/
  electron/    Electron 主进程、preload（只有运行标记和无参数的更新操作）、软件更新（updates.cjs）
               与跨平台路径/导航安全策略（Win / Linux / macOS）
  splash/      严格 CSP 启动页（等待 Sidecar 握手或展示启动异常）
  scripts/     PyInstaller Sidecar 打包脚本、三端图标生成（.ico / .icns / PNG）与 Linux 构建镜像

apps/site/     官网 moxunzhi.com（静态页）与桌面端更新源 /updates/，发布步骤见 apps/site/README.md
```

## 数据在入口认一次

从 SQLite、HTTP、迁移包和订阅源进来的东西，在入口变成一个有名字、检查过的数据类；里面的代码只收、只传这个类，不再各自去认没有名字的字典；出去时再变回 JSON。认不出来的在入口说清楚是哪一条、哪一项，不往里传。这样一条规矩只写一遍，不会在几十处里漏掉一处。

| 数据类 | 装什么 | 入口 |
| --- | --- | --- |
| `ModelConnection`（`core/ai_provider.py`） | 调哪个模型、发往哪里、用谁的密钥（只记归哪个配置，不含密钥本身）、超时、代理、输出上限 | `resolve_role_model_config` 按用途从设置里造。调模型的地方原样传下去，要另设超时用 `dataclasses.replace`，不拆成零散参数（`tests/invariants/test_model_connection.py`） |
| `PaperRecord`（`core/paper_types.py`） | 一篇文献存下的样子；程序不认识的字段原样留着 | `core/paper_records.py`。除了它和 `core/schema_migrations.py`，别处不直接读写 `papers.payload`（`tests/invariants/test_paper_records_door.py`） |
| `ActionProposal`（`agent/registry.py`） | 寻之提的一条建议；`base_version` 是提出时它会盖掉的那部分内容的指纹 | `AgentTurnDeps.create_proposal` 造，`PiAgentRegistry.execute_proposal` 确认时统一比，对不上就 409 |
| `PlacedCard`（前端 `canvas/lens.ts`） | 画布上的一张卡：内容、库里的位置（`stored`）、画出来的位置（`drawn`）。在透镜框里，两个位置常常不一样 | `layoutLens` 给每张卡造一个。点到哪张、连线、拖动、放进视野都只看 `drawn`。`drawn` 不写回库里：拖动后该存什么，由 `dropCard` 按放手的地方和库里原来的位置算（`apps/web/tests/test-topic-lens.mjs`） |

`PaperRecord` 的读和写：

- **读（`load` / `load_all`）不会因为一篇失败**：类型不对的字段（含 `NaN`、无穷大）不交出去，记一条日志写明是哪一篇、哪个字段；库里的原值留着，直到有人重新写这个字段（可能是更新的版本写的）。整条不是 JSON 对象的，那一篇不列出，重新导入就能恢复。
- **写（`save`）遇到不对的值就拒绝**：报错写明是哪一篇、哪个字段。迁移包和同步收进来之前先过 `check`，不合格的那一篇不收，其余照常。

出去的样子也有名字：`library/answers.py` 是 `/api/papers`、`/api/papers/{ident}`、`/api/bootstrap` 回答的类型，写在各自的路由上。这三个路由自己拼好 `JSONResponse` 直接返回，类型只写进接口说明，运行时不按它过滤或核对：新版本写下的字段照样带得出去，1,500 篇的列表也不变慢；改成返回普通字典就两样都没了。`tests/test_answers.py` 拿真实的回答按它读一遍，多一个、少一个、类型不对都红；前端 `LibraryPaper` 读的每个字段也都要在里面。

`ActionProposal` 确认时比什么，写在 `agent/proposal_versions.py` 的 `WRITES_OVER`：每种建议对应一个函数，返回确认会盖掉的内容（重置分类是那几篇现在的分类，白板重建是整块白板，合并进白板是同号的卡，转存一条动态是它的跟进提醒……）；只加不盖的写 `None`，永远不拦。读者在提出之后改过的正是这部分，就拒绝，改动留着；改的是别处，照常执行，所以同一轮里提的几条互不影响。新加一种建议要先登记到这里（`tests/test_proposal_versions.py`）。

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

## 桌面版：窗口能不能关

窗口能不能关，是页面里 Chromium 的「离开前询问」（`beforeunload`）说了算：它自己决定这一次问不问（页面活着、监听把这次离开取消了（`preventDefault`）、被点过，而且当时没有另一次确认正在进行，才经 `will-prevent-unload` 交给桌面壳），桌面壳（`apps/desktop/electron/main.cjs`）只回答它交过来的那一次：弹「留下 / 离开」，选留下时调 `updater.stayed()` 把正在装的更新退回 `ready`。壳自己不记“正在问”，也不知道页面里有什么没存。页面里装了监听的有三处，都是有条件地取消：阅读器（`PaperReader`）、阅读侧栏（`ReadingGuide`）和保存层（`saving.ts`，目前只有画布用）。装更新是先记下 `installing` 再 `app.quit()`，和退出一样要先关掉窗口，所以关窗口、退出、装更新都经过这一个弹框。

所以这个安排保证不了三件事：

1. 每一次离开都问到读者（下表 3、4、5、6）。
2. 「留下」对同时到来的另一次离开也算数（1、2）。
3. 页面不能运行时（卡住、崩溃、被结束），没存下的东西还在（3、4、7）。

| # | 走法 | 怎么走到 | 会丢什么 | 量到的 |
| --- | --- | --- | --- | --- |
| 1 | 弹框开着时来了一个直接投递的 `WM_CLOSE`，再选留下，窗口照样关 | 量到的：弹框开着时，用 `PostMessage` 发的 `SC_CLOSE` 被挡住，直接投递的 `WM_CLOSE` 进得来。推断、没有验证：标题栏 ×、Alt+F4、系统菜单发的是 `SC_CLOSE`；会发 `WM_CLOSE` 的有 `taskkill`（不带 `/F`）、重启管理器（别的安装程序关闭正在运行的程序）、脚本工具 | 页面里没存下的（阅读器的标注草稿在 sessionStorage，随窗口没了）；这次离开是装更新的话，留下以后照样退出（不装） | `WM_CLOSE`：裸 Electron 3/3 不问就关；真窗口 3/3（#90 的分支 2/2、当时的 main 1/1）。`SC_CLOSE`：裸 Electron 3/3 被忽略，选留下后窗口在 |
| 2 | 弹框开着时排进来的另一次离开（`win.close()`、`app.quit()`、装更新），在选留下的同一刻执行 | 量到的：弹框开着时定时器不跑（700 ms 的定时器在弹框关掉那一刻才触发，3/3），留下以后立刻跑。推断、没有验证：IPC 也一样。产品自己不会排进来：再点「重启并安装」被 `phase` 挡住，页面在弹框下点不到。进程收到 SIGINT / SIGTERM 时 `main.cjs` 会调 `app.quit()`，弹框开着时收到算不算这一种，没有量 | 同 1；装更新的话直接装 | 裸 Electron：`win.close()` 3/3、`app.quit()` 3/3 不问就关；选留下后 0 ms 再关 2/3 不问，50、300、1000 ms 各 3/3 再问一次。真窗口 2/2（#90 的分支 1/1、当时的 main 1/1） |
| 3 | 页面卡住时关窗口、退出 | 大画布、长任务正忙的那一刻去关。阅读器有没存的标注时，一直等页面回来再问，这期间窗口关不掉 | 画布刚改的最后一笔 | 画布页拖一张卡后卡 8 s，30 次：5 次约 0.5 s 就关、这一笔丢；24 次等页面回来、存下；1 次页面还没卡住就关了（13 ms）、存下。阅读器：8 s 后弹框，真窗口 3/3 |
| 4 | 渲染进程崩了 | 崩了以后不问。量到的只有先崩再装更新；关窗口、退出走的是同一条路，推断也不问，没有量 | 页面内存里没存下的全部 | 先崩再装更新：真窗口 3/3 直接关（#90 的分支 2/2、当时的 main 1/1） |
| 5 | 重新载入、应用里跳转，而页面一下都没被点过 | 没点过的页面重新载入时不问；关窗口时不点也会问。产品里的重新载入只有设置里换语言，那时一定点过；那时选留下，语言存下了，界面没换。主进程的 `webContents.reload()` 遇到没点过的页面，既不问，也没有重新载入：以后在托盘或菜单里加“重新载入”会撞上它 | 一般不丢：阅读器草稿在 sessionStorage，重新载入还读得回来 | 裸 Electron：页面里 `location.reload()` 没点过 3/3 不问、点过 3/3 问；关窗口没点过 3/3 问；`webContents.reload()` 没点过 3/3 既不问也没重新载入 |
| 6 | 页面没装监听 | 阅读进度和阅读时间（`useReadingProgress`、`useReadingTime`）只在 `pagehide` 里发最后一笔 | 发不出去的那一笔 | 读代码，没有单独量 |
| 7 | 强行结束进程（任务管理器、`taskkill /F`） | 读者自己做 | 页面里没存下的 | 不经过任何询问，不用量 |

“裸 Electron”是 Electron 45.7.0 加一个只装 `beforeunload` 的页面；“真窗口”是寻途本身。3 里画布的 30 次量在保存层合并以后；阅读器那半句和 1、2、4、5 量在那之前，它们走的是桌面壳和浏览器内核，不经过保存层。这几种在现在的 main 上都有，#90（退出和装更新并成一段）没有新增。

**加新的离开入口之前先读这一节**（托盘、快捷键、定时退出、信号处理）：弹框开着时再来一次离开，会不问就走（走法 2）；它排进来的退出、装更新会在读者选了留下的那一刻执行。现有的 SIGINT / SIGTERM 处理也属于这类入口，弹框开着时收到会怎样没有量。下面三句是读代码得出的，没有量：

- 退出要走 `app.quit()` 或 `win.close()`。`app.exit()`，以及 `app.relaunch()` 加 `app.exit()`，完全不经过 `beforeunload`，不问（`main.cjs` 的 `relaunch` 用的就是 `app.exit(0)`）。
- 装更新要走 `updater.install()`：它有 `phase` 门，会记下 `installing`，读者选留下时 `stayed()` 会退回。不要直接调 `quitAndInstall`，它要等后端停了才安全（`updates.cjs` 的 `installIfAsked()`）。
- 托盘菜单不在页面里，窗口上的模态弹框挡不住它，所以上面“页面在弹框下点不到”的理由到了托盘就不成立，托盘正是会让走法 2 真的发生的来源。托盘的点击是在弹框的消息循环里当场执行，还是排到选完以后，不能套用“定时器不跑”的结论。

考虑过、没有选的两种做法（维护者 2026-12-22 定，#92）：

- **桌面壳记住“正在问”**，弹框开着时拦下 `close`、丢掉排进来的退出和装更新。只堵 1、2，而这两种读者自己几乎走不到；多一个每条路都要记得清掉的状态，和装更新的 `installing` 记号是同一类风险；“选完以后的同一刻”的界线要靠实测定，换 Electron 版本可能变。
- **改成桌面壳说了算**：页面把“有没有没存的”报给壳，由壳在关窗口、退出、装更新时来问，卡住或崩了时按最后一次报告问。能多问到 3、4、6，但崩溃已经丢的问不回来；要动五六个文件、测试大半重写，而且“有没有没存的”以谁为准，和保存层管的是同一件事。等阅读器的草稿也接上保存层，壳只要问保存层一处，那时再看。

读者真会碰到、又会丢的几种（3、4、7，以及关机），要靠“没存下的东西尽量少、尽量不只在页面里”来减少，这是保存层的事，不是桌面壳的事。

**没有验证的**：

- 真的任务栏缩略图关闭按钮、标题栏 ×、Alt+F4、重启管理器、`taskkill`（不带 `/F`）发的是 `WM_CLOSE` 还是 `SC_CLOSE`：只用 `PostMessage` 模拟过两种。
- Windows 注销和关机：系统直接结束程序、不发 `before-quit`，是读 Electron 的文档和源码得出的，没有实测；代码里也没接 `query-session-end`。
- 页面卡住时走哪条路（等，还是半秒就关）由什么决定；画布有会拦的改动（连不上、被拒）时卡住会怎样，没有量。
- 弹框开着时收到 SIGINT / SIGTERM，或者点了托盘菜单，会怎样。
- 走法 5 的机理：Chromium 只给有过用户手势的页面问；Electron 关窗口时会替页面补一次手势，所以关窗口总会问。这是按记得的 Electron 源码写的，没有逐行核对；`app.quit()`、装更新遇到没点过的页面问不问，也没有量。
- macOS、Linux 和打包出来的程序。

## 工程约定与测试说明

- **前端平台优先**：弹窗、浮层菜单与长列表优先使用原生 Web API（`popover="auto"` + CSS Anchor Positioning、`<dialog>` + `@starting-style`、`<details>`、`content-visibility: auto`、`document.startViewTransition`），不引入 Popper / Floating-UI 等重定位依赖；组件与样式改动须遵循 [`.agents/skills/xuntu-ui-craft/SKILL.md`](../.agents/skills/xuntu-ui-craft/SKILL.md)。
- **阅读器模块登记与冒烟**：PDF 阅读器已拆分为 `useAnnotationWorkspace`、`pdf-annotation-commands`、`useMachineTextLayout`、`usePdfGuideBridge`、`usePdfMaterialCapture` 及工具栏/选区/标注子组件；按源码读取执行的前端单测统一经 `apps/web/tests/pdf-reader-source.mjs` 登记，新增模块须同步登记。大改阅读器后用 `python tests/reader_smoke.py <临时目录> --label <名称>` 做真浏览器对比核验。
- **读到之前不许写**：读取失败或还没回来时，内容是“不知道”，不是“没有”。这时关掉写的入口，写明原因并给“重新读取”，不能当成空白让读者接着写、接着保存（#85）；读到了、确实没有内容时照常能写。
- **领域错误**：新代码抛出 `core/errors.py` 中的 `DomainError` 子类（`NotFound` / `Invalid` / `Conflict` / `TooLarge` / `Unavailable`），由 `main.py` 统一映射为 HTTP 状态码。
- **新表先登记**：新建 SQLite 表须在 `src/xuntu/migration/tables.py` 写明归属、建表处，以及是否进迁移包与对等同步（不进的写明原因）；`tests/test_schema_registry.py` 扫描源码里的建表语句，并核对新建一个库后实际建出的表，未登记即失败。要进迁移包的表放进 `migration/domains/` 下对应的域（或新加一个域并登记到 `registry.DOMAINS`），不用改别的域。
- **子进程随测试结束**：测试与冒烟脚本启动 `uvicorn` 等子进程一律用 `tests/process_tree.py` 的 `running()`：无论正常结束还是中途失败，都连同它启动的整棵进程树一起结束（`uv run` 被结束时不会带走它的子进程）。够不着的三种：Windows 上启动器已经先退出时它留下的子进程；POSIX 上自己另起会话的后代；测试在块里已经亲自等过（回收）的进程留下的后代，因为它的进程号这时可能已归别的进程。
- **测试隔离红线**：所有后端测试必须通过 `tmp_path` 与 `monkeypatch` 隔离，严禁读写仓库运行目录 `./data`、`./library` 或 `.local-backups/`。

### 提交前质量门禁

```bash
uv run --frozen ruff check .
uv run --frozen mypy
uv run --frozen pytest -q
cd apps/web && npm run format && npm run check
```
