---
title: SIE Implementation Plan - Plan
type: feat
date: 2026-12-17
artifact_contract: ce-unified-plan/v1
product_contract_source: legacy-requirements
origin: docs/SIE-方案设计.md
execution: code
---

# SIE Implementation Plan - Plan

## Goal Capsule

- **Objective:** 让单人使用者每周得到 3–8 条可逐条回到原文、带买家线索与证据的机会候选，并在无人值守的单台 Linux 主机上以可接受的模型成本持续运行。
- **Means:** Python 3.12 模块化单体 + SQLite WAL + 常驻 worker；采集、标准化、规则处理、去重、聚合、评分全部由程序完成，模型只经 AI Gateway 做语义判断（KTD1、KTD10）。
- **Authority:** `docs/SIE-方案设计.md` 是产品范围与数据契约的来源；本计划中 R-ID 约束产品行为，KTD-ID 约束实现机制；单元不得改写二者。
- **Execution profile:** 单个仓库、单次交付；按 U1–U15 依赖顺序实现，不拆多个 PR。
- **Who finishes:** 由实现者（用户或 `ce-work`）按本计划完成实现、离线测试与交付；本计划只负责规格，不写生产代码。
- **Stop conditions:** 预算闸门触线停止新增模型调用并保留 pending；缺少 DeepSeek Key 或 Telegram 配置时只影响对应功能并明确告警，不静默失败；破坏 `docs/SIE-方案设计.md` DDL 或不可变约束的变更必须停止并回到计划修订。

---

## Product Contract

### Summary

交付一个可安装、可迁移、可离线测试的 `sie` 系统：输入公开来源与 CSV，输出按周沉淀的证据化机会档案和 Markdown 周报。全部业务表、规则版本、任务队列、租约、预算账本与人工验证事件都落在 SQLite，运行只依赖一个常驻 worker。

### Problem Frame

目前寻找商业机会依赖人工翻网页、摘抄和整理，耗时且无法稳定回溯原文。系统要把「翻网页找线索」的时间压到每周只读周报、处理少量待确认项，同时保证每条结论都能落到具体原文片段，并且程序与模型的责任边界清晰：程序决定留存、等级、分流、队列和预算，模型只做语义理解与假设生成。模型输出被限制在可校验的结构里，任何编造引用、跨包引用或越权评分都不能进入机会档案。

### Key Decisions

- KD1. **程序在前**：标准化、过滤、标签、E 等级、去重、聚合、评分全部由程序完成，模型不参与。理由：结果可重放、历史可比。Governs R14, R15, R16, R17, R18, R20, R21.
- KD2. **单一模型入口**：只有 AI Gateway 持有模型 Key 并对外发起模型调用。理由：预算、缓存、审计与重试只有一个控制点。Governs R23, R24, R25, R29.
- KD3. **证据先于结论**：结论必须落到原文连续片段，回验不过整条不进机会档案。理由：低成本挡住编造预算与翻译冒充原文。Governs R27, R28, R30.
- KD4. **原始不可覆盖**：原始内容只增不改；标准化、过滤、分析结果带版本，新版本不覆盖旧版本。理由：追溯与重跑依赖完整历史。Governs R6, R7, R8, R14, R15, R29.
- KD5. **两套等级分开**：E0–E3 由程序按标签推导；V0–V4 只由人工验证事件推进。理由：两者语义不同且模型无权写入。Governs R16, R31, R32.
- KD6. **分流由规则定**：快速通道与聚合的判定条件是程序规则。理由：避免模型决定队列与成本。Governs R19, R20.
- KD7. **不凑数**：证据不足就输出空周报，不为报告数量降低标准。理由：报告候选的价值密度比数量重要。Governs R33.
- KD8. **人工裁决**：系统只提出候选与假设，不自动联系任何人、不自动认定机会成立。理由：外部沟通和商业承诺必须由人确认。Governs R30, R32, R33.

### Requirements

**运行时与运维**

- R1. 系统以 Python 3.12 模块化单体 + SQLite WAL + 单常驻 worker 运行在单台 Linux 主机上，不引入容器、消息队列、向量库和 crontab。
- R2. 安装路径为创建 `.venv`、以 editable 方式安装 `sie` 并执行 `sie db migrate`；部署提供 `systemd` unit，以 `sie worker --poll 30` 常驻，`Restart=always`、`MemoryMax=1G`。
- R3. 所有写操作通过 CLI 完成，每个写命令支持 `--dry-run`；退出码 0 表示成功，1 表示业务失败，2 表示参数或配置错误。
- R4. 日志输出到 stderr/journald，带 `run_id`（任务类运行带 `job_id`/`source_key`），不得记录消息正文、token、API Key 或其他密钥。
- R5. 不开放公网端口；Telegram 只做出站告警；如需只读浏览界面使用独立本地工具并只绑定 `127.0.0.1`，不进入本仓库默认运行依赖。

**数据层与迁移**

- R6. `migrations/001_schema_core.sql` 与 `migrations/002_schema_opportunity.sql` 按文件名顺序执行附录 C 的 DDL；`sie db migrate` 可重复运行且单次迁移失败回滚到迁移前。
- R7. 原始与审计不可变约束由数据库兜底：`raw_signals` 拒绝 UPDATE/DELETE，`analyses.output_json` 拒绝 UPDATE，`bundle_members` 拒绝 UPDATE；`signal_relations` 以 `from_signal_id < to_signal_id` 消除方向。
- R8. 所有时间存 UTC ISO8601 文本，展示时转 `Asia/Shanghai`；布尔值用 0/1 并带 CHECK；标准化、处理、分析、关系、聚合、评分分别写入各自的版本字段。

**来源与采集**

- R9. 来源配置与调度存 `sources.schedule_json`，只允许 interval 与 daily 两种形态，下次执行时间物化到 `next_run_at`；提供 `sie source add/list/enable/test` 管理来源并在自检失败时只告警。
- R10. 每个采集 Adapter 负责分页、限流/配额、增量游标、单次 HTTP 20 秒超时、单轮采集 15 分钟超时与异常记录；每次运行无论成功失败都写一行 `source_runs`。
- R11. 实现 Hacker News（Algolia/官方 API）、Stack Exchange API 2.3、iTunes App Store 评论 feed、GitHub REST Search（无只读 PAT 不启用）与 CSV 导入；不实现中国政府采购网自动采集、Reddit、知乎、微博、豆瓣。
- R12. 断网或单来源失败不写半条原始记录；重复 `(source_id, external_id)` 跳过并计入 `duplicate`；单个来源失败不影响其他来源。
- R13. 来源启用前必须记录官方入口、条款链接、是否允许自动化、是否允许提交第三方模型、配额、核实日期；`source test` 失败只告警，不禁用已启用来源。

**标准化、规则与聚合**

- R14. 每条原始记录按当前 `normalization_version` 映射到 `normalized_signals` 的 13 个公共字段，按 `(raw_id, normalization_version)` 唯一；正文不摘要、不翻译、不改写，`content_hash` 为归一化正文的 sha256。
- R15. 规则过滤器给出 `accepted`/`rejected`/`needs_review` 及原因与版本；被过滤信号保留原始和标准化记录；同输入同规则版本输出完全一致。
- R16. 10 个标签分别记录 `true`/`false`/`unknown`，命中项记录 `rule_id`、原文偏移与片段；E0–E3 由标签确定性推导，决定等级的标签为 unknown 时落 `needs_review` 且不自动升级。
- R17. 多标签分类由版本化规则完成，不预设行业；分类结果用于相似度分桶、周报候选统计和来源质量报告。
- R18. 精确去重按 `content_hash` 写 `duplicate_of` 关系且不删除记录；近似去重先做文本归一化，再按语言取英文词三元组或中文字符二元组计算 Jaccard，按「分类 + 14 天窗口」倒排取候选，桶内超过 500 条只取前 20 命中；阈值初始 0.55，跨语言不比较，只写 `similar_to`/`same_topic_candidate` 关系。
- R19. 快速通道命中五类规则之一时单条成包：货币金额且同句有采购语义、征集供应商或招标措辞、「谁能承接」类求助、明确「愿意付费」且描述具体问题、有可识别主体且有明确交付物。
- R20. 其余信号进入聚合：同分类、时间差 ≤14 天、归一化文本相似度 ≥0.55，簇内 ≥3 条或 ≥2 个独立作者才出包；同作者多条计 1，同源转载不计独立来源。
- R21. 出包记录唯一 `bundle_key`、稳定 `cluster_key`、`priority_key`、成员与作者/来源计数；同一簇后续新增成员时新建包并把旧包置 `superseded`；`bundle_members` 只插不改。
- R22. `priority_key = E等级 × 1000000 + 单条包 × 100000 + min(独立作者数,99) × 1000 + (999 − 距今天数)` 入库即固定；`display_score` 单独计算并带 `score_version`，只用于周报展示；人工 `merge/split/feedback` 只写 `user_feedback`，不覆盖算法结果。

**模型调用、校验与队列**

- R23. AI Gateway 是唯一持有模型 Key 并调用 DeepSeek 的模块；Gateway 统一管理 Prompt 与 Schema 版本、缓存、重试、记账、预算闸门，不负责过滤、E 等级、机会分或 V 等级。
- R24. 调用前按「输入 Hash + prompt_version + model_name + task_type + schema_version」查本地缓存；缓存命中记一条 `cache_hit=1`、费用 0 的 `ai_usage`。
- R25. 预算闸门为硬停：日调用 ≤200 次、单次输入 ≤30k token、月费用 ≤$8；触线后暂停新任务、保留 pending 并发一条告警，不换便宜模型；HTTP 429/5xx 以 2/4/8 秒退避最多重试 3 次，其余 4xx 直接 failed 并记错误码。
- R26. `analysis_jobs` 用单条带 `RETURNING` 的 UPDATE 查锁合一领任务，`attempts < 3`，心跳每 60 秒更新，10 分钟无心跳的租约可被重领；部分唯一索引保证同组合只有一个 processing。
- R27. 模型输出必须符合 §6.3 的结构化契约；出现 `evidence_grade`、`opportunity_score`、`validation_grade` 整条作废；`inferences` 中出现金额或预算数字判违规；包内独立作者少于 2 时 `analysis_confidence` 不得为 high；校验失败整条重试最多 3 次，不做局部修补。
- R28. 每条证据必须通过六项回验——signal_id 存在、属于本分析包、quote 为原文连续子串（比较前仅归一化空白）、长度 15–200 字符（原文更短按原文长度）、type 与字段匹配、quote 保留原语言；任一失败整条落 `needs_review` 且不写 `evidence_items`。
- R29. `analyses.output_json` 只追加不覆盖；`sie analyze` 消费队列，记录每次请求的 token、费用、缓存命中、HTTP 状态、耗时和错误码，失败请求也记 `ai_usage`。

**机会、报告与运维**

- R30. 通过回验的分析生成或匹配机会档案，一个机会可挂多条信号与分析；新证据更新 `last_evidence_at`；`opp_key` 为归一化问题陈述的 sha256；机会不自动合并，不自动认定成立。
- R31. 机会分由程序按买家可识别度、支出/预算证据、可触达性、交付可行性四个维度各 0–5 计算；无依据维度记 unknown 按 0 计；总分 = 四项之和 ÷ 20 × 100 四舍五入，展示「4 项中 n 项有依据」，并写 `score_version`。
- R32. V0–V4 只由人工 `sie opportunity event add` 推进并记录 `opportunity_events`；事件只追加，记录前后状态、前后 V 等级、金额币种、操作者与实际发生时间；CLI 拒绝批量导入 V 等级，报价、试点、付款事件缺少金额时拒绝写入。
- R33. 周报输出 Markdown，最多 8 条候选（目标 3–8 条），按展示分排序，每条 10 秒内可点回原文并可看到连续引用；候选不足或为空时正常输出空周报、不补数、不报错；同时包含来源质量与成本摘要。
- R34. `sie backup` 生成 `backup/sie-YYYY-MM-DD.db` 快照并默认保留 14 天；恢复检查可验证行数一致；健康判据为 24 小时内有新增原始行、无超过 6 小时的 pending、无超过 10 分钟的租约，异常经 Telegram 单条告警，告警失败不阻塞主流程。

**质量与边界**

- R35. 单元测试覆盖归一化、n-gram 相似度、E 等级、priority_key、quote 回验等纯函数，并带正例、反例、边界夹具；集成测试用一份 300 条静态夹具跑完整流水线并比对基线行数与关系数；验收测试直接查数据库验证可观察事实；常规测试不依赖网络、真实 Key 或真实模型。
- R36. 任何规则、公式或 Schema 变更必须提升对应版本号；规则升版本时对 300 条基线输出差异报告；代码、日志、仓库与测试夹具中不得出现真实密钥或用户凭据。

### Success Criteria

- 连续 4 周，每周候选里人工判定「值得花一天研究」的比例不低于 30%，且每条候选能在 10 秒内点回原文。
- 原始记录 100% 可追溯到原文；引用回验程序通过率 100%；引用解释人工抽查正确率 ≥95%。
- 精确重复识别率 ≥99%（构造 100 条样本）；近似聚合误聚率 ≤10%（人工抽 30 簇）；模型调用经 Gateway 比例 100%。
- 24 个检索式每小时各 1 次、每次 50 条上限时，去重与时间窗过滤后实际 300–800 条/天；单库 <1GB；月现金支出 ≤¥200，其中模型 ≤¥60，预算闸门月 ≤$8。
- 新机器按 README 安装后能跑通 `sie db migrate` 与离线测试；migration 连跑两次结果一致；断网不留半条；租约过期可重领；备份恢复后行数一致。

### Scope Boundaries

**In scope:** M0–M6 全链路——仓库骨架与配置、migration、CLI 与 worker、来源管理与采集、CSV 导入、标准化、过滤/标签/分类/E 等级、精确与近似去重、跨源关联、分流与聚合、AI Gateway、Prompt/Schema/回验、机会档案与人工事件、周报/日报/来源质量、告警、备份与健康检查、离线测试基线。

**Deferred for later:** 12 个月以前原始数据迁移到 archive 库、Datasette 只读界面、机会数达到 20 后回看机会分权重、向量或 embedding 相似度、人工标注 Web 界面、GitHub 之外的更多来源、真实生产数据校准 0.55 阈值。

**Outside this product's identity:** 多租户与订阅付费、每条数据都调模型、抓取需登录或绕过验证的站点、自动发邮件/私信/报价、自动认定机会成立或自动推进 V 等级、自建公网 Web 后台与 Web 向量库。

### Actors

- A1. **单人使用者/操作者**：配置来源、运行或查看 worker、处理待确认项、填写机会验证事件、阅读周报。
- A2. **常驻 worker**：按调度表采集、处理、出包、消费分析队列、告警、备份与健康检查。
- A3. **AI Gateway**：代表系统与 DeepSeek 交互的唯一边界，不拥有业务裁决权。
- A4. **人工验证者**（与 A1 同一人）：唯一有权通过 `opportunity event add` 推进 V 等级的主体。

### Key Flows

- F1. **采集到原始入库**：worker 扫描到期来源 → 领取/运行 Adapter → 写 `source_runs`（running）→ 分页请求、超时与配额控制 → 原始响应写入 `raw_signals`（重复跳过）→ 更新 `source_runs` 与游标 → 下次 `next_run_at`。Covers R9–R13.
- F2. **标准化到出包**：`sie process` 归一化原始记录并写 `normalized_signals` → 过滤/标签/分类/E 等级写 `processing_results` 与 `signal_tags` → 精确去重写 `duplicate_of` → `sie build` 计算相似关系 → 快速通道单条包或聚类聚合包 → 计算 `priority_key`、`display_score`、`bundle_key`、`cluster_key` → 旧包 `superseded` → 新建 `analysis_jobs`。Covers R14–R22.
- F3. **队列到回验**：worker/`sie analyze` 领取 lease → Gateway 查缓存/查预算 → DeepSeek JSON 调用（含重试与记账）→ Schema 与硬规则校验 → 六项引用回验 → 写 `analyses`/`evidence_items` 与 job 终态；失败按重试规则回队列或落 `needs_review`。Covers R23–R29.
- F4. **回验到机会与周报**：回验通过的分析匹配或新建机会 → 挂接信号、计算四维机会分 → 人工事件推进 V 等级 → 周报按时间窗取候选、渲染 Markdown 与证据链接 → 空周报也正常输出。Covers R30–R33.
- F5. **运维闭环**：worker 每日维护任务执行 process/build 与备份；健康检查发现异常发 Telegram 单条告警；预算触线暂停新调用并保留 pending。Covers R2, R4, R25, R34.

### Dependencies

- Python 3.12 与可写 SQLite 文件系统；本机已验证 Python 3.12.3 可用。
- DeepSeek API Key（仅 AI Gateway 使用）与可访问的 DeepSeek 端点；离线测试以 fake gateway 替代。
- Telegram Bot Token/Chat ID 可选，仅用于告警；未配置时告警降级为日志。
- 各公开来源的网络可达性与条款允许自动化采集；来源条款核验日期写入 `sources.verified_at`。

### Outstanding Questions

无阻塞问题；实现层未在方案中固定的选择已记录在 Planning Contract 的 Assumptions 与 Key Technical Decisions 中。

### Sources

- 产品与数据契约来源：`docs/SIE-方案设计.md`（版本 1.0，2026-12-17，开发基线）。
- 外部接口事实与核验日期：`docs/SIE-方案设计.md` 附录 B（HN Algolia、Stack Exchange API 2.3、iTunes 评论 feed、GitHub 限流、DeepSeek 定价与 JSON Output、Datasette/NocoDB 许可）。
- 仓库当前状态：仅 `LICENSE` 与 `docs/SIE-方案设计.md`，无既有代码或 `CONCEPTS.md`；本计划为 greenfield 实现计划。

---

## Planning Contract

### Key Technical Decisions

- KTD1. **包结构与依赖最小化**：采用 `src/sie/` 布局与 `argparse` 子命令；运行时依赖只保留 `httpx`（HTTP）、`PyYAML`（规则/来源配置）、`pydantic`（结构化输出校验）与 Python 3.12 标准库 `sqlite3`/`zoneinfo`；开发依赖 `pytest`。不使用 ORM，SQL 集中在 `repositories`/各模块仓储函数中，业务模块只通过函数与事务协作，不把 SQL 散落到 CLI 或渲染层。
- KTD2. **迁移与数据库约定**：`001`/`002` 的 SQL 与附录 C 一致；迁移器维护内部表 `schema_migrations`（filename、checksum、applied_at），按文件名顺序执行并记录校验和；每个文件在事务内执行，失败回滚。内部调度表 `worker_tasks` 由 `003_internal_scheduler.sql` 创建（见 Assumptions），不计入业务 17 表。每个连接启用 WAL、`foreign_keys=ON`、`busy_timeout=5000`、`synchronous=NORMAL`。
- KTD3. **时间、ID 与日志**：统一通过可注入 `Clock` 获取 UTC 时间并序列化为带 `Z` 或偏移的 ISO8601；`run_id` 为 UUID，`source_runs.run_id` 与日志共享；日志为单行 JSON，字段白名单化，禁止把正文、请求体、Key、Token 写入日志或错误摘要。
- KTD4. **来源 Adapter 协议**：每个 Adapter 接受来源配置、游标、限额与注入的 HTTP 客户端，产出候选原始记录流并发送请求计数；网络请求在数据库事务外执行。`collect_source` 负责 `source_runs` 生命周期、配额滑动窗口、15 分钟截止、超时、重复计数与游标保存。CSV 导入走同一原始入库与后续标准化流水线，行级错误汇总不回滚整批。GitHub Adapter 在缺少只读 PAT 时直接拒绝启用/测试并保持停用。
- KTD5. **标准化与精确哈希**：`normalization_version = "norm-v1"`；正文统一做 Unicode NFC、CRLF→LF、首尾裁剪，保留原始语言与内容；仅对 HTML 来源做一次「标签剥离 + 实体解码」映射为纯文本，保留原始 `payload_json`；`content_hash = sha256(body)`；语言检测 `zh`/`en`/`und` 基于 CJK 与拉丁字符比例；标准化映射只写新版本行，不覆盖旧版本。
- KTD6. **规则引擎与版本**：规则放在 `rules/` 下的 YAML，包含 `version` 与规则列表；每个信号按 `lang` 选择规则，正则命中记录首/最佳命中的 `rule_id`、偏移与原文片段。`filter_rule_version = "filters-v1"`、`tag_rule_version = "tags-v1"`、`classification_version = "cls-v1"`；tags 为 `unknown` 的规则仅当该语言/标签没有适用的判定规则时产生，已有规则但未命中记 `false`。E 等级只使用 `true` 标签推导，若更高等级的决定标签为 `unknown` 则保持当前已确认等级并将 `filter_status` 置为 `needs_review`，`filter_reason` 写明 unknown 标签。
- KTD7. **相似度与稳定簇键**：`similarity_version = "sim-v1"`；相似度归一化去除 URL、邮箱、引用块行、转小写、压缩空白；英文按词三元组、中文按字符二元组计算 Jaccard。候选生成按同分类与 14 天滑动窗口分桶，倒排索引取交集；桶内 >500 时只保留倒排命中前 20 的候选。跨源且相似度 ≥0.55 写 `same_topic_candidate`，同源写 `similar_to`；同簇簇键由「分类 + 簇内最小 signal_id 代表文本的归一化关键词哈希」构成，保证扩容时旧包可被同一 `cluster_key` 新包 supersede。
- KTD8. **分流、聚合与分数**：快速通道规则放在 `rules/routing.yaml`，五类规则各有中英文正则与规则 id；单条包 `cluster_key` 为空、`bundle_key = sha256("single" + algo_version + signal_id)`。聚合包用相似关系连通分量、同分类与 14 天窗口；`bundle_key = sha256("cluster" + algo_version + 排序成员 id)`；`input_hash` 由成员 `content_hash` 与类型/版本组成。`algo_version = "bundle-v1"`；`priority_key` 采用 R22 公式；`display_score` 使用 `base(E0)=20, base(E1)=40, base(E2)=60, base(E3)=80`，`display_score = clamp(base(E) + min(20, 2×独立作者数) + 5×跨来源 − 10×缺时间或缺链接, 0, 100)`，`score_version = "display-v1"`。分数只在程序内计算，模型不可写入。
- KTD9. **调度、租约与维护任务**：每个来源的下次运行时间按 `schedule_json` 用 `ZoneInfo` 计算并写入 UTC `next_run_at`；worker 单进程串行，每 30 秒扫描到期来源、维护任务与待分析队列。分析任务领取严格使用方案 §5.1 的 `UPDATE ... RETURNING` SQL，独立心跳线程每 60 秒续租；失败重试按 `attempts`、`next_attempt_at` 与 `lease_expires_at` 控制。维护任务（每日 02:20 process+build、每日 03:10 backup）持久化在内部 `worker_tasks` 表，重启后按 `next_run_at` 补跑。
- KTD10. **Gateway、Prompt 与预算**：Gateway 使用 `httpx` 直连 DeepSeek OpenAI 兼容 `/chat/completions`，请求 `response_format={"type":"json_object"}`；`prompt_version="v1"`、`schema_version="v1"`、默认模型 `deepseek-chat` 均可配置。调用前查 `analyses` 中同输入同版本同模型的已校验结果作为本地缓存；预算统计以 `Asia/Shanghai` 的日/月边界为准：日实际请求数（`cache_hit=0`）≤200、输入 token 估算 ≤30000（按 ASCII 字符/4 + 非 ASCII 字符保守估算）、月累计 `cost_usd` ≤$8。费用按 env 配置的输入/输出百万 token 单价计算，每次 HTTP 请求（含失败）都写 `ai_usage`；429/5xx 退避 2/4/8 秒最多 3 次，其他 4xx 不重试。
- KTD11. **输出校验与机会评分**：Pydantic 严格校验 §6.3 结构；禁止字段在全树扫描；推理字段金额扫描使用货币/预算正则；证据类型按 `field_path` 前缀映射（`buyer_segments`→`buyer`、`facts`→`fact`、`commercial_evidence.<key>`→`<key>`）。回验失败整条重试最多 3 次，最终写 `needs_review` 且不落 `evidence_items`；`quote_offset` 通过空白归一化映射回原文偏移。机会匹配先按 `opp_key` 精确匹配，再与现有机会的 `problem_statement` 做同算法归一化 Jaccard ≥0.55 取最高分匹配；机会分按 KTD 内固定 rubric 计算并带 `score_version="opp-v1"`，rubric 只依赖已验证证据、标签与结构化字段，不依赖模型数值。V 等级映射为 `interview→V1`、`quote→V2`、`pilot→V3`、`payment→V4`，`status_change`/`note` 不变更 V。
- KTD12. **报告、告警与备份**：周报时间窗按 `Asia/Shanghai` 的 ISO 周（周一到周日）计算，取窗口内有已验证分析的机会按最新分析所属包的 `display_score` 降序、`opportunity_score` 次之、id 升序，最多 8 条；每条包含标题、摘要、买家、事实引用与原文链接、未知项与建议验证动作；无候选时输出空周报并退出 0。备份使用标准库 `sqlite3.Connection.backup` 而非外部 `sqlite3` 命令，生成后做 `PRAGMA integrity_check` 与关键表行数校验；Telegram 告警使用 Bot API 发单条纯文本，token 只从 env 读取且不写日志。
- KTD13. **测试隔离与基线**：所有 HTTP 测试使用 `httpx.MockTransport` 或本地假服务器；AI Gateway 在集成测试中使用确定性 fake，不联网、不需要真实 Key；时间通过 Clock 注入固定值。300 条静态夹具覆盖多来源、多语言、重复、快速通道、聚合簇与证据引用，输出基线快照包含各表行数、关系数、包数与回验结果；规则/版本变化必须显式更新基线并输出差异。

### High-Level Technical Design

```mermaid
flowchart TB
  CLI["sie CLI"] --> SRC["Source Service / Adapters"]
  CLI --> PROC["Process / Rules / Dedup / Bundle"]
  CLI --> GW["AI Gateway"]
  CLI --> OPP["Opportunity Service"]
  CLI --> RPT["Reporting / Backup / Health"]
  WORKER["sie worker"] --> SCHED["Scheduler"]
  SCHED --> SRC
  SCHED --> MAINT["Maintenance Tasks"]
  MAINT --> PROC
  SCHED --> QUEUE["Analysis Queue Runner"]
  QUEUE --> GW
  QUEUE --> VER["Schema + Evidence Verifier"]
  VER --> OPP
  SRC --> DB[("SQLite WAL")]
  PROC --> DB
  GW --> DB
  VER --> DB
  OPP --> DB
  RPT --> DB
  GW -->|"唯一模型出口"| DS["DeepSeek JSON API"]
  WORKER --> ALERT["Telegram Alert (outbound)"]
```

```mermaid
stateDiagram-v2
  [*] --> pending: build 出包/入队
  pending --> processing: lease UPDATE RETURNING
  processing --> succeeded: 校验与回验通过
  processing --> failed: 永久 4xx / attempts 用尽
  processing --> needs_review: 校验重试耗尽
  processing --> pending: 429/5xx/校验失败且 attempts<3
  processing --> pending: 租约过期被重领
  processing --> cancelled: 人工取消
  succeeded --> [*]
  failed --> [*]
  needs_review --> [*]
  cancelled --> [*]
```

```mermaid
stateDiagram-v2
  state "机会生命周期" as O {
    [*] --> candidate
    candidate --> researching: status_change
    researching --> validation: status_change
    validation --> pilot: status_change / pilot 事件
    pilot --> active: status_change / payment 事件
    candidate --> rejected: status_change
    researching --> paused: status_change
    validation --> paused: status_change
    pilot --> paused: status_change
    paused --> researching: status_change
  }
```

### Assumptions

- 设计文档 §5.1/§7 要求「备份等维护任务也是调度表里的一行」，但附录 C 的 17 张业务表没有维护任务表。本计划用内部迁移 `003_internal_scheduler.sql` 新增 `worker_tasks`（仅保存 `task_key`、`schedule_json`、`next_run_at`、`last_run_at`、`last_status`、`last_error`），不改动附录 C 的业务表 DDL；若后续要求严格零额外表，可把维护任务改为 `sources` 保留行或外部配置，但不影响业务功能。
- 设计文档给出 `display_score` 公式但未给 `base(E)` 数值；本计划取 `E0=20, E1=40, E2=60, E3=80` 并写入 `display-v1`，属于可调常数，不改变要求结构。
- 设计文档未给过滤、分类与全部标签的完整规则文本；本计划在 `rules/tags.yaml`、`rules/filters.yaml`、`rules/classification.yaml`、`rules/routing.yaml` 中提供基线规则（英文/中文各覆盖 10 个标签与 5 个快速通道条件），规则版本固定为 `v1`，后续按 §9.2 用真实样本校准并升版本。
- 设计文档未给机会四维评分的细分 rubric；本计划在 KTD11 固定程序 rubric 并版本化，保证同一证据可重放；模型只提供结构与证据，不提供分值。
- 设计文档未给 `source add`、`bundle merge/split/feedback`、`opportunity event add` 的完整参数表；本计划约定最小参数集：`source add [--key ...] [--file config/sources.yaml]`、`bundle feedback --bundle-id --label [--note]`、`bundle merge --into --from ...`、`bundle split --bundle-id --signal-id ...`、`opportunity event add --opportunity-id --type interview|quote|pilot|payment|note|status_change [--to-status] [--amount] [--currency] [--occurred-at] [--note]`；全部支持 `--dry-run`。
- App Store feed 与 GitHub Search 的外部接口可能变动；适配器失败只记 `source_runs` 与告警，不阻塞其他来源；App Store 默认配置提供测试过的 `app_ids`，GitHub 无只读 PAT 时不启用。
- 维护任务 `pipeline` 在每日 02:20 执行 `process` 与 `build`，`backup` 在每日 03:10 执行；worker 重启后若已过点且当天未运行，按 `worker_tasks.next_run_at` 立即补跑一次，任务幂等。
- 边界情况：`normalization_version` 升级时不覆盖旧行，`process` 可对同一 raw 生成新版本；`analyses` 的 `output_json` 对 `needs_review` 也保留原样以便审计，但只有 `verified` 行进入 `evidence_items` 与机会匹配。

### System-Wide Impact

- **数据生命周期**：原始表只增不改由触发器兜底；分析与证据按版本追加；机会是人工可修改状态的少数表，修改必须经事件表留痕；备份与恢复需要覆盖 001+002+003 迁移后的全部表。
- **外部边界**：五个采集来源与 DeepSeek、Telegram 均为出站调用；任何密钥只在配置层与 Gateway/告警模块出现，日志、错误摘要、测试夹具不得含密钥。
- **成本与并发**：单进程串行与 DeepSeek 5–20 秒/次决定日 200 次约需 20 分钟；日均超过 500 条时需要后续并发改造，本计划不提前引入队列并发，只保留 Gateway 单调用点便于替换。
- **运维与可观测性**：worker 单点故障由 systemd 拉起；数据库租约保证重启后不重复处理；所有任务结果可从 `source_runs`、`analysis_jobs`、`ai_usage` 与日志 `run_id` 追踪。

### Risks & Dependencies

| 风险 / 依赖 | 影响 | 缓解 / 验证 |
|---|---|---|
| 外部来源接口或条款变化（iTunes feed 未官方文档化、GitHub 限流、SE 配额） | 采集失败或配额耗尽 | 适配器隔离、`source_runs` 记录、失败降级告警、CSV 兜底；`source test` 与 HTTP fixture 测试 |
| DeepSeek 429/5xx 或价格/模型变化 | 分析延迟或超预算 | Gateway 退避重试、预算硬闸门、价格 env 配置、离线 fake；错误码入 `ai_usage` |
| 字符 n-gram 漏掉同义改写 | 聚合误聚/漏聚 | 0.55 阈值版本化、人工反馈 `user_feedback`、周报抽检与后续校准 |
| SQLite 单写者与长模型调用 | 写锁等待或 worker 阻塞 | 网络调用在事务外、30 秒轮询、单进程串行、busy_timeout；后续超 500/日再并发 |
| 规则与公式无历史基准 | 版本变化不可比 | 所有规则/评分写版本号；300 条夹具基线 + 差异报告；变更升版本 |
| 维护调度表结构与 DDL 不完全一致 | 违反「17 表」约束或重启丢调度 | 明确采用内部 `worker_tasks` 迁移；若需零额外表再单点替换，不影响业务表 |
| 单人维护能力有限 | 任务堆积与故障响应慢 | M6 运维告警、健康判据、备份恢复检查；异常单条 Telegram 通知 |

---

## Output Structure

```text
signal-intelligence/
├── pyproject.toml
├── README.md
├── .env.example
├── .gitignore
├── deploy/
│   └── sie-worker.service
├── migrations/
│   ├── 001_schema_core.sql
│   ├── 002_schema_opportunity.sql
│   └── 003_internal_scheduler.sql
├── config/
│   └── sources.yaml
├── rules/
│   ├── tags.yaml
│   ├── filters.yaml
│   ├── classification.yaml
│   └── routing.yaml
├── prompts/
│   └── analysis_v1.txt
├── src/sie/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   ├── config.py
│   ├── logging.py
│   ├── clock.py
│   ├── db.py
│   ├── migrations.py
│   ├── sources/
│   │   ├── base.py
│   │   ├── http.py
│   │   ├── ingest.py
│   │   ├── hn.py
│   │   ├── stackexchange.py
│   │   ├── appstore.py
│   │   ├── github.py
│   │   ├── csv_import.py
│   │   └── service.py
│   ├── normalize.py
│   ├── rules/
│   │   ├── engine.py
│   │   ├── filter.py
│   │   ├── tags.py
│   │   ├── classify.py
│   │   └── egrade.py
│   ├── similarity.py
│   ├── relations.py
│   ├── routing.py
│   ├── bundling.py
│   ├── scoring.py
│   ├── scheduler.py
│   ├── worker.py
│   ├── gateway/
│   │   ├── client.py
│   │   ├── budget.py
│   │   ├── cache.py
│   │   └── usage.py
│   ├── analysis/
│   │   ├── runner.py
│   │   ├── prompt.py
│   │   ├── schema.py
│   │   ├── hard_rules.py
│   │   └── verify.py
│   ├── opportunities/
│   │   ├── service.py
│   │   └── scoring.py
│   ├── reporting/
│   │   ├── weekly.py
│   │   ├── daily.py
│   │   ├── source_quality.py
│   │   ├── alerts.py
│   │   ├── backup.py
│   │   └── health.py
│   └── repositories/
│       └── ...（按领域限制 SQL）
└── tests/
    ├── conftest.py
    ├── unit/
    ├── integration/
    ├── acceptance/
    └── fixtures/pipeline_300/
```

---

## Implementation Units

| U-ID | Title | Primary files | Depends on |
|---|---|---|---|
| U1 | 骨架、配置、日志与 CLI 壳 | `pyproject.toml`, `src/sie/cli.py`, `src/sie/config.py`, `src/sie/logging.py`, `src/sie/clock.py` | none |
| U2 | 数据库连接、迁移器与不可变约束 | `src/sie/db.py`, `src/sie/migrations.py`, `migrations/001_schema_core.sql`, `migrations/002_schema_opportunity.sql` | U1 |
| U3 | 来源登记、调度时间与服务 CLI | `src/sie/sources/service.py`, `src/sie/scheduler.py`, `config/sources.yaml` | U2 |
| U4 | 采集核心、HN Adapter 与原始入库 | `src/sie/sources/base.py`, `src/sie/sources/ingest.py`, `src/sie/sources/hn.py` | U3 |
| U5 | 其余来源 Adapter 与 CSV 导入 | `src/sie/sources/stackexchange.py`, `appstore.py`, `github.py`, `csv_import.py` | U4 |
| U6 | 标准化与精确去重 | `src/sie/normalize.py`, `src/sie/relations.py`（精确部分）, `src/sie/cli.py`（process 入口） | U2, U5 |
| U7 | 过滤、标签、分类、E 等级与 `process` | `src/sie/rules/*`, `rules/*.yaml` | U6 |
| U8 | 近似相似度与跨源关系 | `src/sie/similarity.py`, `src/sie/relations.py` | U7 |
| U9 | 快速通道、聚合出包、分数与 bundle CLI | `src/sie/routing.py`, `src/sie/bundling.py`, `src/sie/scoring.py` | U8 |
| U10 | Worker 调度、租约、维护任务与健康检查 | `src/sie/worker.py`, `src/sie/scheduler.py`, `migrations/003_internal_scheduler.sql` | U5, U9 |
| U11 | AI Gateway 核心 | `src/sie/gateway/*`, `prompts/analysis_v1.txt` | U2 |
| U12 | 分析队列执行、Schema 与引用回验 | `src/sie/analysis/*` | U9, U10, U11 |
| U13 | 机会管理、评分与人工验证事件 | `src/sie/opportunities/*` | U12 |
| U14 | 周报/日报、来源质量、告警与备份 | `src/sie/reporting/*` | U13 |
| U15 | 300 条夹具、集成基线与验收测试 | `tests/integration/*`, `tests/acceptance/*`, `tests/fixtures/pipeline_300/*` | U1–U14 |

### U1. 骨架、配置、日志与 CLI 壳

- **Goal:** 建立可安装的 Python 项目、统一配置与日志入口、可注入时钟和 CLI 子命令框架，让后续单元只挂接命令实现而不重复样板。
- **Requirements:** R1, R2, R3, R4.
- **Dependencies:** none.
- **Files:** `pyproject.toml`, `README.md`, `.env.example`, `.gitignore`, `deploy/sie-worker.service`, `src/sie/__init__.py`, `src/sie/__main__.py`, `src/sie/cli.py`, `src/sie/config.py`, `src/sie/logging.py`, `src/sie/clock.py`, `tests/unit/test_config.py`, `tests/unit/test_logging.py`, `tests/unit/test_cli.py`.
- **Approach:**
  - `pyproject.toml` 声明 `sie` 包、Python 3.12、运行时依赖与 `sie = sie.cli:main` 入口；README 写明 venv、安装、`sie db migrate`、worker 启动与 `.env` 配置。
  - `config.py` 读取环境变量与可选 `.env`，集中提供数据库路径、备份目录、模型与 Gateway 配置、Telegram 配置、`MAX` 超时与版本常量；缺失或非法配置在启动前抛配置错误。
  - `cli.py` 用 `argparse` 建顶层 `sie` 和 `db`、`source`、`collect`、`import`、`process`、`build`、`analyze`、`bundle`、`opportunity`、`report`、`backup`、`health`、`worker` 子命令树；统一处理 `--dry-run` 与退出码 0/1/2，未知参数或配置错误返回 2。
  - `logging.py` 输出结构化 JSON 到 stderr，默认字段为 `ts`、`level`、`event`、`run_id`、`job_id`、`source_key`，提供脱敏过滤器。
  - `clock.py` 提供 `Clock.now()` 与 `Clock.today_cst()`，默认系统 UTC，测试可注入假时钟。
- **Patterns to follow:** 新仓库无既有实现；遵循方案 §7 部署命令与 systemd 样例。
- **Test scenarios:**
  - 缺少必填配置或配置值非法时，配置加载返回退出码 2 并指出具体键名。
  - 默认配置能解析出 `Asia/Shanghai` 展示时区、SQLite 路径和模型配置，且不会打印密钥。
  - `sie --help` 与各子命令 `--help` 可运行；未知子命令返回退出码 2。
  - 日志 JSON 包含 `run_id`/`event`，尝试记录含 `api_key`、token 或 message body 的字段被过滤器移除。
  - 注入固定 Clock 时，时间格式化在 UTC 存储与 Asia/Shanghai 展示之间转换一致。
  - 所有写命令统一支持 `--dry-run`，dry-run 下不触达数据库（通过 CLI 框架测试验证）。
- **Verification:** 安装 `-e .` 后 `sie --help` 与 `pytest tests/unit/test_config.py tests/unit/test_logging.py tests/unit/test_cli.py` 通过；日志快照不含任何敏感字面量。

### U2. 数据库连接、迁移器与不可变约束

- **Goal:** 把附录 C 的 core/opportunity DDL 固化为顺序 migration，并提供事务化连接与迁移记录，保证重复执行与失败回滚。
- **Requirements:** R6, R7, R8.
- **Dependencies:** U1.
- **Files:** `migrations/001_schema_core.sql`, `migrations/002_schema_opportunity.sql`, `src/sie/db.py`, `src/sie/migrations.py`, `tests/unit/test_migrations.py`, `tests/unit/test_db_invariants.py`.
- **Approach:**
  - 将附录 C 两段 SQL 原样拆入 `001` 与 `002`，保留全部表、索引、视图、触发器和注释；`db.py` 提供连接工厂统一设置 PRAGMA 与行工厂。
  - `migrations.py` 创建 `schema_migrations(filename PRIMARY KEY, checksum, applied_at)`，按文件名排序，逐个在事务内执行并记录校验和；已应用但校验和变化时报错退出 2；失败回滚当前文件。
  - 不在业务模块内散落 DDL；`sie db migrate [--dry-run]` 显示待执行文件但不写入，`--dry-run` 下不创建数据库文件。
- **Patterns to follow:** 方案 §6.1 与附录 C 的表/触发器/索引不变量。
- **Test scenarios:**
  - 新库执行迁移后 17 张业务表、3 个视图与全部触发器/索引存在，`schema_migrations` 有两行。
  - 对同一库连续执行两次迁移，第二次无待执行项且表结构与数据不变。
  - 构造含错误 SQL 的临时 migration 文件，执行失败后当前事务回滚且已成功迁移保持不变。
  - 对 `raw_signals` 执行 UPDATE/DELETE、对 `analyses.output_json` 执行 UPDATE、对 `bundle_members` 执行 UPDATE 均被触发器中止。
  - 迁移后 `PRAGMA foreign_keys` 为 ON、`journal_mode` 为 `wal`；插入违反 `from_signal_id < to_signal_id` 的关系被 CHECK 拒绝。
  - 校验和变化时迁移器拒绝继续并返回配置错误退出码。
- **Verification:** `pytest tests/unit/test_migrations.py tests/unit/test_db_invariants.py` 通过；临时库上 `sie db migrate --dry-run` 不产生文件。

### U3. 来源登记、调度时间与服务 CLI

- **Goal:** 实现 `sources` 表的增查启停、严格 schedule 校验与下一次运行时间计算，为采集与服务提供统一来源入口。
- **Requirements:** R9, R13.
- **Dependencies:** U2.
- **Files:** `src/sie/sources/service.py`, `src/sie/sources/repository.py`, `src/sie/sources/schedule.py`, `config/sources.yaml`, `src/sie/cli_commands/source.py`, `tests/unit/test_schedule.py`, `tests/unit/test_source_service.py`, `tests/unit/test_source_cli.py`.
- **Approach:**
  - `schedule.py` 解析两种形态并拒绝其他字段：`interval` 的 `minutes` 必须为正整数；`daily` 的 `at` 为 `HH:MM` 且 `tz` 为有效 IANA 时区。`next_run_at` 从当前 UTC 计算下一次本地时刻并转 UTC 存储；`schedule_json` 重新配置时立即重算。
  - `service.py` 提供 add/list/enable/disable/test；`add` 支持单条参数与 `--file config/sources.yaml` 批量导入，校验 source_key 唯一与条款字段；`test` 调用采集适配器的连通性探针但不改动启用状态。
  - `config/sources.yaml` 提供 hn、stackexchange、appstore_cn、jd_csv 示例与配额/条款字段；GitHub 示例默认 `enabled: false`。
- **Patterns to follow:** 方案 §5.1 与附录 D 的 `sources.yaml` 字段形态。
- **Test scenarios:**
  - interval 与 daily 调度计算得到正确的 UTC `next_run_at`，Asia/Shanghai 02:20 对应前一日 18:20 UTC。
  - 非法 schedule（负分钟、缺少 tz、非法时区、错误 at 格式）被拒绝且退出码为 2，数据库无写入。
  - 通过 YAML 批量导入多个来源，重复 source_key 返回业务失败且已有行不被覆盖。
  - `enable`/`disable` 更新 enabled 并保存 updated_at；停用不修改历史行。
  - `source test` 在适配器失败时只输出告警且不把 enabled 改为 0。
  - `--dry-run` 的 add/enable/disable/test 不产生数据库变更。
- **Verification:** `pytest tests/unit/test_schedule.py tests/unit/test_source_service.py tests/unit/test_source_cli.py` 通过；示例 `config/sources.yaml` 可被导入。

### U4. 采集核心、HN Adapter 与原始入库

- **Goal:** 建立可复用采集框架，完成 Hacker News 采集的端到端原始入库、运行记录、配额/超时与游标保存。
- **Requirements:** R10, R12.
- **Dependencies:** U3.
- **Files:** `src/sie/sources/base.py`, `src/sie/sources/http.py`, `src/sie/sources/ingest.py`, `src/sie/sources/hn.py`, `src/sie/cli_commands/collect.py`, `tests/unit/test_collect_core.py`, `tests/unit/test_hn.py`, `tests/unit/test_raw_integrity.py`.
- **Approach:**
  - `base.py` 定义 Adapter 协议：输入来源行、游标、`limit`、`since`、HTTP 客户端与请求计数器，输出规范化候选原始记录（external_id、url、published_at、payload_json、可选初步字段）；异常通过结果/异常交给 `collect_source` 记录。
  - `ingest.py` 在事务外执行网络调用：先插入 running 的 `source_runs`，记录每次请求计数，按 `source_runs` 滑动窗口执行 quota_limit/quota_window_sec，失败写 failed 与截断错误摘要，部分成功写 partial，成功写 ok；单条插入使用 `INSERT OR IGNORE`/唯一约束并统计 inserted/duplicate；游标只在成功后写入 `cursor_json`。
  - `http.py` 包装 `httpx.Client`，默认连接/读取超时覆盖单次请求 20 秒，单轮由截止时间检查 15 分钟，统一 User-Agent 与异常分类（网络错误、HTTP 状态、超时）。
  - `hn.py` 使用 Algolia `search_by_date`（可配置 base URL）按查询/标签/每页数量拉取，解析 stories/comments 的 objectID、作者、创建时间、URL 或 HN 讨论链接、标题与正文 HTML；payload 保存原始对象；游标保存最大 `created_at_i` 与 `since`。
- **Patterns to follow:** 方案 §4.2 采集 Adapter 责任、§9.1 HN 边界、附录 B 核实过的 HN Algolia 端点。
- **Test scenarios:**
  - MockTransport 返回两条评论与一条 story，`sie collect --source hn --limit 200` 写入 3 条 `raw_signals` 与 1 条 ok 的 `source_runs`，fetched/inserted/duplicate 计数正确。
  - 重复运行相同响应：第二次不新增 `raw_signals`，`duplicate` 增加且 `source_runs` 仍记一行。
  - 请求超时或连接错误：`source_runs` 最终为 failed、error_excerpt 截断且不含响应正文；无半条 `raw_signals`。
  - 配额耗尽或达到时间截止：停止后续分页，状态为 partial，已成功页的原始数据保留且游标只推进到最后成功位置。
  - 裁剪错误摘要与日志均不泄漏请求体、消息正文或 Authorization 头。
  - `--dry-run` 仅展示将拉取数量，不发起网络请求也不写表。
- **Verification:** `pytest tests/unit/test_collect_core.py tests/unit/test_hn.py tests/unit/test_raw_integrity.py` 全绿且不访问外网。

### U5. 其余来源 Adapter 与 CSV 导入

- **Goal:** 完成 Stack Exchange、App Store、GitHub（PAT 门禁）与 CSV 四条采集路径，使 300 条夹具可由真实适配器入口生成。
- **Requirements:** R10, R11, R12.
- **Dependencies:** U4.
- **Files:** `src/sie/sources/stackexchange.py`, `src/sie/sources/appstore.py`, `src/sie/sources/github.py`, `src/sie/sources/csv_import.py`, `src/sie/cli_commands/import_csv.py`, `tests/unit/test_stackexchange.py`, `tests/unit/test_appstore.py`, `tests/unit/test_github.py`, `tests/unit/test_csv_import.py`.
- **Approach:**
  - Stack Exchange 使用 API 2.3 `search/advanced` 带 `filter=withbody`，按站点与查询分页，读取响应 `quota_remaining`/`backoff` 并映射到配额停止与 partial；body 保留原始 HTML 在 payload，标准化层再剥离标签。
  - App Store 读取 `itunes.apple.com/{country}/rss/customerreviews/page=.../id=.../sortby=mostrecent/json`，跳过首个应用元数据 entry，解析评论 id、标题、正文、作者、评分、更新时间和链接，按配置 `app_ids` 循环并分页去重。
  - GitHub 使用 REST Search API 的只读 PAT（env `GITHUB_TOKEN`），无 token 时 Adapter 可用性为 false，`source test`/`collect` 返回明确错误且不发起未鉴权请求；携带 token 时设置 `Accept: application/vnd.github+json` 且不回写 Issue。
  - CSV 导入读取表头，映射 13 个公共字段到 `raw_signals.payload_json` 与基础元数据，要求目标来源 `jd_csv` 存在；逐行校验并汇总行错误，有效行入库，无效行保留错误行号与原因；`--dry-run` 输出统计不写库。
- **Patterns to follow:** U4 的 Adapter 协议与 `source_runs` 生命周期；方案 §9.1 各来源条款边界。
- **Test scenarios:**
  - Stack Exchange MockTransport 返回两页问题，正确分页并停止；`backoff` 字段触发等待/截止检查；配额消息映射为 partial。
  - App Store 响应含应用元数据与两条评论，只入库两条评论且 external_id/url/author/published_at 正确；遇到空 feed 不报错。
  - GitHub 无 PAT 时 `source test`/`collect` 明确失败且不发 HTTP 请求；有 PAT 时请求带正确 Accept 头，401/403 写 failed 与错误码。
  - CSV 有效行全部入库，含空正文/缺 external_id 的行被汇总报错跳过，重复行计入 duplicate；缺少 jd_csv 来源时返回业务失败。
  - 任一来源失败时其他来源的 `source_runs` 与已有 `raw_signals` 不受影响。
  - `import csv --dry-run` 不写 `raw_signals` 与 `source_runs`。
- **Verification:** `pytest tests/unit/test_stackexchange.py tests/unit/test_appstore.py tests/unit/test_github.py tests/unit/test_csv_import.py` 通过，全部使用本地响应夹具。

### U6. 标准化与精确去重

- **Goal:** 把原始记录按版本映射为 13 个公共字段并写入 `normalized_signals`，同时按内容哈希建立精确重复关系，供后续规则与聚合使用。
- **Requirements:** R14, R18, R8.
- **Dependencies:** U2, U5.
- **Files:** `src/sie/normalize.py`, `src/sie/relations.py`（精确去重部分）, `src/sie/cli_commands/process.py`（入口编排）, `tests/unit/test_normalize.py`, `tests/unit/test_exact_dedup.py`, `tests/unit/test_process_cli.py`.
- **Approach:**
  - `normalize.py` 提供原始 payload 到标准化记录的纯函数映射：按来源 Adapter 的字段提取规则填充 external_id、title、body、author_id、author_name、published_at、collected_at、source_url、lang、content_type、content_hash、metadata_json；正文做 NFC、CRLF→LF、首尾裁剪，HTML 来源先标签剥离与实体解码；记录缺失时保留空值但 `body` 必填。
  - 语言判定 `zh`（CJK 字符显著存在）、`en`（拉丁字母为主）、否则 `und`；`content_hash` 为标准化正文 UTF-8 字节的 sha256。
  - 精确去重按 `content_hash` 查找已有信号（排除自身），发现相同哈希写 `duplicate_of` 关系（from<to，唯一约束忽略重复），不删除记录；`normalization_version` 常量写入每行。
  - `process` 命令按 `--limit` 先为当前版本未标准化的原始记录生成标准化行，再进入规则处理；同版本重复运行不新增行；`--dry-run` 返回待处理数。
- **Patterns to follow:** 方案 §4.2 标准化层次与 §5.3 文本归一化边界；DDL 中 `normalized_signals` 字段约束。
- **Test scenarios:**
  - 正常英文评论、中文帖子、带 HTML 实体的 HN 条目分别映射出正确字段，title 可为空、body 非空。
  - 空正文、纯空白、纯 emoji、超长正文（>50k 字符）与中英混排分别得到确定结果，不崩溃且语言分类符合规则。
  - 相同正文经 CRLF 与首尾空白差异后 `content_hash` 相同；不同语言/不同正文哈希不同。
  - 重复内容入库生成一条 `duplicate_of` 关系且 from<to；重复运行 `process` 不重复写关系或标准化行。
  - 旧 `normalization_version` 行保留不变；升级版本后生成新行且 `(raw_id, version)` 正确。
  - `process --dry-run` 不写标准化/关系表。
- **Verification:** `pytest tests/unit/test_normalize.py tests/unit/test_exact_dedup.py tests/unit/test_process_cli.py` 通过；标准化输出字段与方案 13 字段清单一致。

### U7. 过滤、标签、分类、E 等级与 `process`

- **Goal:** 实现版本化规则引擎，对每个标准化信号给出过滤结论、10 个标签证据、多标签分类与确定性 E 等级。
- **Requirements:** R15, R16, R17.
- **Dependencies:** U6.
- **Files:** `src/sie/rules/engine.py`, `src/sie/rules/filter.py`, `src/sie/rules/tags.py`, `src/sie/rules/classify.py`, `src/sie/rules/egrade.py`, `rules/tags.yaml`, `rules/filters.yaml`, `rules/classification.yaml`, `src/sie/cli_commands/process.py`, `tests/unit/test_filter.py`, `tests/unit/test_tags.py`, `tests/unit/test_classification.py`, `tests/unit/test_egrade.py`, `tests/unit/test_process_rules.py`.
- **Approach:**
  - `engine.py` 加载 YAML 中的 `version` 与规则，编译正则并缓存；匹配返回第一个最佳规则、原文偏移和片段（`evidence_quote = body[start:end]`），语言不匹配 `/und` 的规则处理遵循 KTD6。
  - 过滤器规则拒绝空/过短正文、纯链接/纯噪声/推广模板等，产出 `rejected` 与 `filter_reason`；未被拒绝但存在等级 unknown 的信号落 `needs_review`；其余 accepted。
  - 十个标签固定枚举与规则组一一对应；命中 `true`，有适用规则但未命中 `false`，无适用规则 `unknown`；每条处理结果写 10 行 `signal_tags`。
  - 分类按多标签规则产生排序后的 JSON 数组，未命中归入 `other` 并可被周报统计；E 等级按 KD5/KTD6 从高到低推导并写 `e_grade_reason`。
  - 写 `processing_results` 与 `signal_tags` 同事务，唯一键防重；`process --limit` 限制本轮处理的标准化信号数。
- **Patterns to follow:** 方案 §5.4、附录 D `rules/tags.yaml` 片段；规则文件版本号写入处理结果。
- **Test scenarios:**
  - 每条英文/中文标签规则各至少一个正例命中，断言 `signal_tags.value=true`、rule_id、offset 与 slice 等于 quote；反例为 false。
  - 无适用语言规则时对应标签为 unknown；当更高等级决定标签为 unknown 时 `filter_status=needs_review`、`filter_reason` 含标签名且不升级 E。
  - E 等级：budget/supplier→E3，spending/workaround→E2，pain→E1，其余→E0；`e_grade_reason` 列出命中标签。
  - 分类中英混合正文得到多个排序标签；纯无关噪声落入 `other`；同输入同版本重复处理不产生重复结果。
  - 被过滤信号保留 normalized_signals 原文行，processing_results 为 rejected 且原因非空。
  - 规则版本从 v1 变更后旧处理结果保留，新结果带新版本；`--dry-run` 不写规则结果。
- **Verification:** `pytest tests/unit/test_filter.py tests/unit/test_tags.py tests/unit/test_classification.py tests/unit/test_egrade.py tests/unit/test_process_rules.py` 通过，重复运行断言幂等。

### U8. 近似相似度与跨源关系

- **Goal:** 在规则处理后的 accepted 信号上计算近似相似关系与跨源关联，使用倒排候选生成控制复杂度。
- **Requirements:** R18.
- **Dependencies:** U7.
- **Files:** `src/sie/similarity.py`, `src/sie/relations.py`, `tests/unit/test_similarity.py`, `tests/unit/test_relations.py`.
- **Approach:**
  - `similarity.py` 提供文本归一化（去 URL、邮箱、引用块行、小写、压缩空白）、语言 n-gram、Jaccard 与候选生成纯函数；英文按词三元组、中文按字符二元组，`und` 不比较。
  - `relations.py` 按分类与 14 天窗口分桶，建立关键词到 signal_id 的倒排索引，取交集候选；桶内超过 500 条时每对只取倒排命中前 20 的候选；同源写 `similar_to`、跨源写 `same_topic_candidate`，score 写 Jaccard 值，algorithm_version 写 `sim-v1`。
  - 关系写入使用 `INSERT OR IGNORE`，不物理删除信号；候选生成与写入按批次可重复执行。
- **Patterns to follow:** 方案 §5.3 规则与边界；DDL `signal_relations` 唯一约束和 `from < to` 约束。
- **Test scenarios:**
  - 英文同义改写近例命中相似、不同主题反例不命中；中文二元组正例与反例分别验证。
  - 边界输入：空正文、纯 emoji、URL/邮箱/引用块占主导、超长文本均返回确定 score（0 或合法 Jaccard）。
  - 相似度恰为 0.55 时写入关系，略低于阈值不写入；中英文混合/不同语言不比较。
  - 桶内 501 条信号时，只保留倒排命中前 20 的候选，结果仍确定且不会退化为全量两两比较。
  - 同一对信号重复运行 `build`/关系计算不重复写关系；`from_signal_id < to_signal_id` 始终成立。
  - 跨源相似写 `same_topic_candidate`，同源相似写 `similar_to`，精确重复不重复写近似关系。
- **Verification:** `pytest tests/unit/test_similarity.py tests/unit/test_relations.py` 通过；候选数与关系数与夹具基线一致。

### U9. 快速通道、聚合出包、分数与 bundle CLI

- **Goal:** 实现信号分流、单条与聚合包生成、簇扩容 supersede、优先级与展示分，以及人工合并/拆分/反馈 CLI。
- **Requirements:** R19, R20, R21, R22.
- **Dependencies:** U8.
- **Files:** `src/sie/routing.py`, `src/sie/bundling.py`, `src/sie/scoring.py`, `rules/routing.yaml`, `src/sie/cli_commands/build.py`, `src/sie/cli_commands/bundle.py`, `tests/unit/test_routing.py`, `tests/unit/test_bundling.py`, `tests/unit/test_scores.py`, `tests/unit/test_bundle_cli.py`.
- **Approach:**
  - `routing.py` 读取 `rules/routing.yaml`，实现五类快速通道的中英文规则并返回命中的 rule_id；快速通道信号直接生成 `single` 包，不管聚合规模。
  - `bundling.py` 读取 accepted 信号、分类与 `similar_to`/`same_topic_candidate` 关系，按同分类/14 天窗口取连通分量；计算独立作者（按 author_id/author_name 去重，同作者计 1）和独立来源（不同 source_id）；满足 ≥3 成员或 ≥2 独立作者出 `cluster` 包；`cluster_key` 使用最小 signal_id 代表的归一化关键词 + 分类的稳定哈希。
  - 包写入在事务中：同一 `cluster_key` 已有 active 包时先置 `superseded` 再插入新包，利用部分唯一索引保证唯一 active；`bundle_members` 只插不改；`bundle_key`、`input_hash`、`priority_key` 按 KTD8 公式计算；`display_score` 只作为计算/展示字段保存于可重算读取或报告查询中，带 `score_version`。
  - `build` 命令解析 `--window 14d` 与 `--min-members`，写出包并创建 `analysis_jobs`（初始 full；同簇新成员 <3 为 incremental，≥3 为 full），已有完全相同输入/版本/model 的 job 不重复创建。
  - `bundle merge/split/feedback` 只写 `user_feedback`，不修改 `signal_bundles`、`bundle_members` 或关系；命令支持 `--dry-run`。
- **Patterns to follow:** 方案 §5.2、§5.6、§6.1 `signal_bundles` 不变量；§6.2 CLI 接口表。
- **Test scenarios:**
  - 五类快速通道各有英文与中文正例生成 single 包，反例不命中；single 包 `cluster_key` 为空、成员 1。
  - 同分类 14 天内 3 条相似信号出 cluster 包；2 条但由 2 个独立作者发布也出包；2 条同作者只计 1 作者且不出包；同源转载不计独立来源。
  - 同一簇新增第 4 条成员后生成新包，旧包 `status=superseded`，同 `cluster_key` 只有一个 active。
  - `priority_key` 按 E 等级、单条加成、作者数和距今天数计算；`display_score` 用 base(E) 与作者/跨源/缺字段修正并 clamp 0–100。
  - `build --dry-run` 不写包/成员/任务；`build` 重复运行不重复生成相同 `bundle_key` 的包。
  - `bundle feedback/merge/split` 写 `user_feedback` 行且不改变原包成员/状态；缺必需参数返回退出码 2。
- **Verification:** `pytest tests/unit/test_routing.py tests/unit/test_bundling.py tests/unit/test_scores.py tests/unit/test_bundle_cli.py` 通过；关系与包计数与基线一致。

### U10. Worker 调度、租约、维护任务与健康检查

- **Goal:** 让单个常驻 worker 按 30 秒轮询完成到期来源采集、每日处理/出包/备份维护任务、分析队列消费与健康告警，并用数据库租约防止重跑。
- **Requirements:** R2, R9, R10, R25, R26, R34.
- **Dependencies:** U5, U9.
- **Files:** `migrations/003_internal_scheduler.sql`, `src/sie/worker.py`, `src/sie/scheduler.py`, `src/sie/repositories/worker_tasks.py`, `src/sie/cli_commands/worker.py`, `tests/unit/test_scheduler.py`, `tests/unit/test_worker.py`, `tests/acceptance/test_leases.py`.
- **Approach:**
  - `003_internal_scheduler.sql` 创建内部 `worker_tasks` 表并种子化 `pipeline`（daily 02:20 Asia/Shanghai）与 `backup`（daily 03:10 Asia/Shanghai）。
  - `scheduler.py` 从数据库读取到期来源与 `worker_tasks`，计算并推进 `next_run_at`；来源调用 `collect_source`，维护任务调用 process→build 与 backup；每日任务当天最多执行一次，重启后按到期补跑。
  - `worker.py` 主循环每 `--poll` 秒：处理到期来源/维护任务 → 以单批上限消费 pending `analysis_jobs`（复用 U12 runner 的 claim 接口）→ 执行健康检查；单进程串行，网络请求在事务外，进程信号优雅中断等待当前任务结束或到达超时。
  - 分析任务 lease 领取使用方案 §5.1 的 SQL，`attempts<3`、`lease_expires_at=now+10min`；心跳线程每 60 秒更新 `heartbeat_at`/`lease_expires_at`，完成后释放；租约过期可由下一个 worker/下一轮循环重领。
  - 健康检查按 R34 三条判据读数据库并通过 U14 告警接口发单条 Telegram；alert 失败只记日志。
- **Patterns to follow:** 方案 §5.1 SQL、§7 调度三行起步、systemd `sie worker --poll 30`。
- **Test scenarios:**
  - 到期来源按 `next_run_at` 被调用一次，采集后 `last_run_at`/`next_run_at` 推进；未到期来源不被调用。
  - 每日维护任务在模拟时钟 02:20/03:10 触发各一次；同日再次轮询不重复触发；模拟停机跨过 02:20 后启动立即补跑一次。
  - 两个竞争 claim 同一 pending job 时只有一个成功，另一个无返回值；部分唯一索引阻止第二个 processing。
  - 心跳线程每 60 秒延长 lease；模拟 worker 消失 10 分钟后另一循环可重领，`attempts` 增加。
  - pending 超过 6 小时、租约超过 10 分钟或 24 小时无新增原始行时健康检查产生对应告警事件；Telegram 未配置时只记日志不抛错。
  - worker 正常退出/收到终止信号时完成当前任务并释放 lease，不留下伪 processing 行。
- **Verification:** `pytest tests/unit/test_scheduler.py tests/unit/test_worker.py tests/acceptance/test_leases.py` 通过；租约 SQL 断言 `RETURNING` 行为。

### U11. AI Gateway 核心

- **Goal:** 建立唯一模型出口：DeepSeek JSON 请求、缓存、退避重试、Token/费用记账与硬预算闸门。
- **Requirements:** R23, R24, R25, R29.
- **Dependencies:** U2.
- **Files:** `src/sie/gateway/client.py`, `src/sie/gateway/budget.py`, `src/sie/gateway/cache.py`, `src/sie/gateway/usage.py`, `prompts/analysis_v1.txt`, `tests/unit/test_gateway.py`, `tests/unit/test_gateway_budget.py`, `tests/unit/test_gateway_cache.py`.
- **Approach:**
  - `client.py` 封装 `httpx.Client` 调用 DeepSeek `/chat/completions`，模型与 base URL 来自配置，API Key 只在请求头使用；请求 JSON Output 模式；解析 `choices[0].message.content`、usage token 与 HTTP 元数据。
  - 重试：429/5xx 按 2/4/8 秒退避最多 3 次；连接超时/网络错误按可重试处理；其他 4xx 不重试，返回带 `error_code` 的失败结果。每次实际 HTTP 请求写一行 `ai_usage`（含失败、latency_ms、http_status、error_code），缓存命中写 `cache_hit=1,cost_usd=0`。
  - `cache.py` 按 R24 key 查已 `verified` 的 `analyses`（关联 job 的 task_type/input_hash），返回输出 JSON 与来源 analysis id；无缓存时才进入预算检查与请求。
  - `budget.py` 在事务内统计 Asia/Shanghai 日调用数（`cache_hit=0`）与月费用、在当前请求前硬停，超限返回 `BudgetGateError` 并通过告警钩子只发一条告警；输入 token 估算超过 30k 在请求前拒绝。
  - `usage.py` 提供费用计算（env 单价）、tokens 统计与汇总查询，供报告/闸门复用。
- **Patterns to follow:** 方案 §5.7、§6.3 模型调用边界与附录 B DeepSeek 定价/JSON Output 事实。
- **Test scenarios:**
  - MockTransport 返回合法 JSON：正确解析 content、记录一条 `ai_usage`（tokens/费用/status=200/latency），日志不含 API Key。
  - 429 后成功：重试间隔为 2/4 秒（注入 sleep 断言），总请求数与 `ai_usage` 行数一致；5xx 连续 3 次后返回失败。
  - 400/401 等非重试 4xx：只请求一次，写入 error_code 与 http_status，不重试。
  - 相同缓存 key 第二次直接命中：不发起 HTTP，写 `cache_hit=1,cost_usd=0`，返回原分析输出。
  - 日调用数达到 200、月费用达到 $8、输入估算 >30k 三种闸门分别触发 `BudgetGateError`，不发起 HTTP 且 pending 保持。
  - 费用计算与 token 估算边界值（0、恰好阈值、超大输入）符合规格；失败请求仍写 `ai_usage`。
- **Verification:** `pytest tests/unit/test_gateway.py tests/unit/test_gateway_budget.py tests/unit/test_gateway_cache.py` 通过；所有测试使用假 transport，无真实网络。

### U12. 分析队列执行、Schema 与引用回验

- **Goal:** 把 analysis_jobs 从领取到结果落库的全流程接通：构建 Prompt、调用 Gateway、Schema/硬规则校验、六项引用回验、重试与终态更新。
- **Requirements:** R26, R27, R28, R29, R35.
- **Dependencies:** U9, U10, U11.
- **Files:** `src/sie/analysis/runner.py`, `src/sie/analysis/prompt.py`, `src/sie/analysis/schema.py`, `src/sie/analysis/hard_rules.py`, `src/sie/analysis/verify.py`, `src/sie/cli_commands/analyze.py`, `tests/unit/test_analysis_schema.py`, `tests/unit/test_analysis_verify.py`, `tests/unit/test_analysis_runner.py`.
- **Approach:**
  - `prompt.py` 读取 `prompts/analysis_v1.txt` 与 bundle 成员信号（id、来源、作者、标题/正文、标签、分类、E 等级），构造完整/增量输入；增量任务附带同簇上一已验证分析的引用与新增成员。
  - `schema.py` 用 Pydantic 定义 §6.3 输出契约；`hard_rules.py` 全树扫描禁止字段、`inferences` 金额/预算正则、独立作者 <2 时 confidence high 限制；`verify.py` 实现六项回验并计算原文 `quote_offset`，使用空白归一化映射。
  - `runner.py` 使用 U10 的 lease claim/heartbeat，调用 Gateway；校验或回验失败按 R27 重试（保持 job pending 直到 attempts 3），永久失败/最终失败写 `analyses`（含 `output_json` 原文、review_status、review_reason）并更新 job 状态；成功写 `analyses` 与全部 `evidence_items`，再触发 U13 机会匹配。
  - 只有 `review_status='verified'` 且全部证据通过时写 `evidence_items`；任何证据失败整条 `needs_review` 且不写证据表；`sie analyze --limit 20` 控制单次消费数，`--dry-run` 只列可领取任务。
- **Patterns to follow:** 方案 §5.5、§6.3 结构化契约与硬规则、附录 B DeepSeek JSON 约束。
- **Test scenarios:**
  - 合法模型输出通过 Schema/硬规则/六项回验，写 `analyses(review_status=verified)`、全部 `evidence_items`，job 变 succeeded；quote_offset 指向原文真实片段。
  - 出现 `evidence_grade`、`opportunity_score`、`validation_grade` 任一字段整条失败；推理文本出现金额/预算数字失败；独立作者 1 且 confidence=high 失败。
  - 六项回验逐项反例：不存在 signal_id、非本包 signal、quote 非连续子串、quote 14/201 字符（原文足够长）、type 与 field_path 不匹配、语言不符，均落 needs_review 且 `evidence_items` 行数为 0。
  - quote 与原文仅空白差异、原文短于 15 字符、长度恰好 15/200、边界类型映射等边界场景判定正确。
  - 校验失败连续 3 次后 job 终态 needs_review，attempts=3；前两次失败回到 pending；HTTP 4xx 永久失败不重试。
  - `sie analyze --limit 20` 只消费指定数量；缓存命中路径不调用模型但落库结果正确；`--dry-run` 不领取 lease。
- **Verification:** `pytest tests/unit/test_analysis_schema.py tests/unit/test_analysis_verify.py tests/unit/test_analysis_runner.py` 通过；重试与回验场景均含正反例。

### U13. 机会管理、评分与人工验证事件

- **Goal:** 把已验证分析转为可追踪的机会档案、信号挂接与四维机会分，并用人工事件维护生命周期和 V 等级。
- **Requirements:** R30, R31, R32.
- **Dependencies:** U12.
- **Files:** `src/sie/opportunities/service.py`, `src/sie/opportunities/scoring.py`, `src/sie/opportunities/repository.py`, `src/sie/cli_commands/opportunity.py`, `tests/unit/test_opportunity_service.py`, `tests/unit/test_opportunity_scoring.py`, `tests/unit/test_opportunity_events.py`.
- **Approach:**
  - `service.py` 从 verified analysis 的 `opportunity_hypotheses` 为每个假设生成归一化问题陈述与 `opp_key=sha256(statement)`；先精确匹配现有机会，未命中则用同算法 Jaccard ≥0.55 与现有机会 `problem_statement` 匹配取最高分；仍无则创建 `candidate` 机会并写标题/摘要/买家画像/假设；无论新建或匹配都 upsert `opportunity_signals` 并更新 `last_evidence_at`。
  - `scoring.py` 实现 KTD11 四维 rubric（买家可识别度、支出/预算证据、可触达性、交付可行性），每维返回分值与是否有依据；总分四舍五入，`scored_dims` 计数，`score_version="opp-v1"`；新证据/新分析时重算并更新 `opportunity_score`/`scored_dims`/`updated_at`，不改变 V。
  - `opportunity event add` 校验事件类型、金额必填规则（quote/pilot/payment 缺 amount 拒绝）、`occurred_at` 与当前状态；按 KTD11 映射推进 `v_grade`，写 `opportunity_events`（前后状态、前后 V、金额/币种、operator、payload）并更新机会当前状态/V；只允许单条人工命令，不提供批量导入 V 的入口。
  - 提供只读 `opportunity list/show` 辅助查询；所有写操作支持 `--dry-run`。
- **Patterns to follow:** 方案 §5.6、§6.1 二期四表、§6.2 `opportunity event add` 约束与 DDL 注释。
- **Test scenarios:**
  - 同一问题陈述两次分析生成同一 `opp_key`，机会档案只有一条且挂接两条信号/分析；相似但不同陈述按阈值匹配到既有机会。
  - 新证据到来更新 `last_evidence_at`、重算四维分与 `scored_dims`，不改变既有 V 等级；不同证据组合覆盖四维 0–5 与总分边界（0、100、四舍五入）。
  - `opportunity event add --type interview` 使 V0→V1 并写事件前后值；quote/pilot/payment 分别升到 V2/V3/V4；note/status_change 不改 V。
  - quote/pilot/payment 缺 `amount` 被拒绝且无事件写入；非法 `to_status` 或非人工批量输入被拒绝（退出码 1/2）。
  - `--dry-run` 不写机会、挂接或事件；事件表只追加不可 UPDATE/DELETE（虽然无触发器也要通过代码约束测试）。
  - 机会分不受模型字段 `opportunity_score` 影响（模型若输出该字段在 U12 已拒绝）。
- **Verification:** `pytest tests/unit/test_opportunity_service.py tests/unit/test_opportunity_scoring.py tests/unit/test_opportunity_events.py` 通过；每个 V 迁移都有事件行。

### U14. 周报/日报、来源质量、告警与备份

- **Goal:** 提供可读的 Markdown 周报/日报与来源质量报告、Telegram 单条告警、每日备份与恢复检查，让单人操作者只看报告与告警即可运维。
- **Requirements:** R33, R34.
- **Dependencies:** U13.
- **Files:** `src/sie/reporting/weekly.py`, `src/sie/reporting/daily.py`, `src/sie/reporting/source_quality.py`, `src/sie/reporting/alerts.py`, `src/sie/reporting/backup.py`, `src/sie/reporting/health.py`, `src/sie/cli_commands/report.py`, `src/sie/cli_commands/backup.py`, `tests/unit/test_weekly_report.py`, `tests/unit/test_source_quality.py`, `tests/unit/test_backup.py`, `tests/unit/test_alerts.py`.
- **Approach:**
  - `weekly.py` 按 KTD12 时间窗与排序取最多 8 条机会候选，生成 Markdown：每条包含标题、摘要、展示分/机会分与有依据维数、买家、事实引用（含 signal_id、quote、原文链接）与未知项/建议验证；文末附来源质量与成本摘要；无候选输出空周报文案并退出 0；`--week YYYY-Www` 可指定周。
  - `daily.py` 输出最近 24 小时新原始行、处理/包/分析计数与异常摘要的简短 Markdown/文本（可选命令）。
  - `source_quality.py` 汇总每个来源的 `source_runs` 成功率、fetched/inserted/duplicate/error、accepted 信号数与 E 等级分布、有效商业信号比例。
  - `backup.py` 使用 `Connection.backup` 创建 `backup/sie-YYYY-MM-DD.db`，做 `integrity_check` 与关键表行数校验，按 `--retain` 清理过期备份；`--verify <path>` 比对业务表行数并输出差异。
  - `alerts.py` 通过 `httpx` POST Telegram Bot API 发送单条纯文本，token 与 chat id 仅来自环境；未配置时返回未发送标志而不抛错；`health.py` 实现 R34 判据并供 worker 调用。
- **Patterns to follow:** 方案 §7 运维、§8.1 M6 验收、附录 D systemd 与 CLI 表。
- **Test scenarios:**
  - 固定夹具周报包含 3 条候选时按展示分降序，引用/链接/买家/未知项完整可点回；0 条候选输出空周报且退出码 0；超过 8 条截断为 8。
  - 指定 `--week` 时窗口边界按 Asia/Shanghai ISO 周转 UTC 正确；窗口外分析不出现。
  - 来源质量报告统计多来源 runs 的成功/失败/重复/错误与 E 分布，数字与数据库一致。
  - 备份生成文件、`integrity_check` 通过、关键表行数与源库一致；保留策略删除超过 14 天文件、保留最近 14 个；`--verify` 在篡改备份行数后报告差异。
  - Telegram MockTransport 收到单条文本且 URL 不含泄露到日志的 token；未配置 token 时不发请求不崩溃；告警发送失败不影响调用方返回。
  - 健康检查三类异常分别触发告警，正常状态不告警；`--dry-run` 备份不写文件。
- **Verification:** `pytest tests/unit/test_weekly_report.py tests/unit/test_source_quality.py tests/unit/test_backup.py tests/unit/test_alerts.py` 通过；周报样例在测试夹具中可读。

### U15. 300 条夹具、集成基线与验收测试

- **Goal:** 用一份覆盖主要分支的 300 条静态数据建立离线回归基线与可观察事实验收测试，证明全链路、幂等、断网、租约与备份恢复。
- **Requirements:** R35, R36, R12, R26, R34.
- **Dependencies:** U1–U14.
- **Files:** `tests/conftest.py`, `tests/fixtures/pipeline_300/`（原始响应/CSV 与期望基线），`tests/integration/test_pipeline_300.py`, `tests/integration/test_fixture_gateway.py`, `tests/acceptance/test_idempotency.py`, `tests/acceptance/test_network_failure.py`, `tests/acceptance/test_backup_restore.py`, `tests/acceptance/test_migrations.py`.
- **Approach:**
  - 构造 300 条跨来源静态数据（HN、Stack Exchange、App Store、CSV），覆盖多语言、精确重复、近似簇、五类快速通道、E0–E3、被过滤、unknown、有效与无效证据、缓存命中与预算边界；fake Gateway 按输入返回确定性 JSON。
  - `test_pipeline_300.py` 依次跑 collect/import→process→build→analyze→opportunity→report，断言各核心表行数、关系数、包数、任务状态、证据数与快照基线一致；基线保存在 `tests/fixtures/pipeline_300/baseline.json`，并提供差异打印。
  - 验收测试直接查数据库：同一输入连跑两次不产生重复原始行/标准化行/关系/包；断网/失败不留半条原始记录；租约过期可重领；备份恢复后行数一致；migration 连跑两次结果一致；所有写命令 `--dry-run` 不改变数据库快照。
  - 所有测试使用注入 Clock、fake HTTP transport 与 fake gateway，无外网、无真实 Key；CI 默认运行此套测试。
- **Patterns to follow:** 方案 §8.3 测试策略（正例/反例/边界、300 条基线、可观察事实验收）与 §8.1 M6 验收判据。
- **Test scenarios:**
  - 300 条夹具完整流水线输出与 `baseline.json` 一致；改变规则版本后差异报告明确列出新增/减少计数。
  - 连续执行完整流水线两次：`raw_signals`、`normalized_signals`、`signal_relations`、`signal_bundles`、`analyses`、`evidence_items` 行数不增长且状态稳定。
  - 模拟 HTTP 连接失败/超时：仅产生 failed/partial `source_runs`，`raw_signals` 无新增半条；其他来源与后续流水线不受影响。
  - 模拟一个 processing job 的租约过期，第二次 worker 轮询成功重领并完成，不重复写结果。
  - 备份到临时目录、删除源库/恢复后逐表比对行数一致；`sie backup --verify` 通过。
  - 每个写命令 `--dry-run` 前后数据库文件哈希或表快照一致；日志/输出扫描不含测试 Key 字面量。
- **Verification:** `pytest -q tests/unit tests/integration tests/acceptance` 在无网络环境通过；`python -m compileall src` 无错误；README 安装步骤可在干净虚拟环境复现。

---

## Verification Contract

| 检查 | 命令 | 适用单元 | 通过信号 |
|---|---|---|---|
| 安装依赖 | `python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"` | U1–U15 | 安装成功，`sie --help` 可运行 |
| 语法检查 | `.venv/bin/python -m compileall -q src` | 全部 | 退出码 0，无语法错误 |
| 单元测试 | `.venv/bin/pytest -q tests/unit` | U1–U14 | 全部通过，无网络请求 |
| 集成基线 | `.venv/bin/pytest -q tests/integration` | U15 | 300 条夹具与基线一致 |
| 验收测试 | `.venv/bin/pytest -q tests/acceptance` | U15 | 幂等、断网、租约、备份恢复与 migration 事实通过 |
| 全量回归 | `.venv/bin/pytest -q` | 全部 | 全部通过；重复运行结果稳定 |
| 迁移冒烟 | `.venv/bin/sie db migrate --dry-run && .venv/bin/sie db migrate && .venv/bin/sie db migrate` | U2, U15 | 第二次无待执行项，表结构存在 |
| 配置与密钥检查 | `git diff --check` 与测试中的日志/输出快照扫描 | 全部 | 无密钥、无message正文泄漏、无尾随空白 |

测试边界说明：`tests/unit` 用假 HTTP transport、固定 Clock 与内存/临时 SQLite；`tests/integration` 用 300 条静态夹具和 fake gateway，捕获跨模块持久化与证据回验；`tests/acceptance` 只查数据库可观察事实，不依赖业务函数断言；真实 DeepSeek/外部网络不进入默认测试。

---

## Definition of Done

- 所有 R1–R36 均有对应实现与测试证据；每个 U1–U15 的 Goal、Files、Test scenarios 和 Verification 已满足。
- 方案 §8.1 M0–M6 的验收判据全部可复现：新机器按 README 安装跑通；migration 幂等；来源失败隔离；规则处理可重放；出包/任务/租约可追踪；Gateway 全部调用有缓存/预算/记账/回验；机会挂接与 V 事件可追溯；周报可点回原文；告警与备份恢复检查通过。
- `docs/SIE-方案设计.md` 的 17 张业务表、触发器、唯一约束、CLI 契约和 §6.3 硬规则未被削弱；内部 `worker_tasks` 仅用于维护调度并在文档/README 中说明。
- 所有规则、算法、Prompt、Schema、评分变更都带版本号；300 条基线同步更新且差异报告记录在测试输出。
- 日志、仓库、测试夹具与错误摘要不含真实 API Key、token 或消息正文；`.env` 不入库，提供 `.env.example`。
- 清理完成：删除探索过程中未采用的原型/死代码、临时文件、调试输出与未使用依赖；最终 diff 只包含本计划交付的代码、规则、迁移、文档与测试。
- 交付者已完成 `.venv/bin/pytest -q` 全绿、README 安装路径验证与 `sie db migrate` 双跑验证。
