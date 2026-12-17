# Signal Intelligence Engine 方案设计

**版本** 1.0 ｜ **日期** 2026-12-17 ｜ **状态** 开发基线

---

## 1 项目定义

### 1.1 产品定位

SIE 是一套持续运行的公开信息采集与商业信号分析系统。它按各自节奏从公开来源取文本，由程序完成标准化、过滤、去重、标签提取、E 等级计算、聚合与排序，只把筛过的少数输入交给模型做语义判断，最终沉淀为可逐条回溯到原文的机会候选档案。

系统不预设行业：采购与招标、外包与服务采购、企业重复性人工成本、消费产品痛点、招聘岗位变化、工具与服务缺口都在范围内。技术社区只是其中一类来源，不是默认方向。

服务对象：单人使用者，日常只读周报与处理少量待确认项；系统替代的是「翻网页找线索」这一段时间。

### 1.2 核心原则

| 原则 | 具体要求 |
|---|---|
| 程序在前 | 标准化、过滤、标签、E 等级、聚合、评分全部由程序完成，模型不参与 |
| 单一模型入口 | 只有 AI Gateway 持有 Key；采集器、处理器、报告不得各自调用模型 |
| 证据先于结论 | 结论必须落到某条原文的连续片段；回验不过的结果不得进机会档案 |
| 原始不可覆盖 | 原始内容只增不改；标准化、过滤、分析结果均带版本，新版本不覆盖旧版本 |
| 两套等级分开 | E0–E3 由程序按标签推导；V0–V4 只由人工验证事件推进，模型无权写入 |
| 分流由规则定 | 快速通道与聚合的判定条件是程序规则，不由模型决定 |
| 不凑数 | 证据不足就输出空周报，不为报告数量降低标准 |
| 人工裁决 | 系统只提出候选与假设，不自动联系任何人、不自动认定机会成立 |

### 1.3 成功标准

连续四周，每周候选里人工判定「值得花一天研究」的比例不低于三成，且每条候选能十秒内点回原文。

---

## 2 设计决策摘要

**形态**：Python 3.12 模块化单体 + SQLite（WAL）+ 常驻 worker，单台 Linux 主机，无容器、无消息队列、无向量库、无 crontab。

**结论**：调度表、任务队列、租约全部落在数据库，进程内轮询执行；模型只做语义判断，E 等级与评分由程序算，V 等级由人填。

**代价**：worker 是常驻进程，必须由 systemd 托管并限内存；SQLite 单写者，网络请求一律在事务外，任务串行；字符级相似度对同义改写不敏感。

**主要风险**：三个首批来源都偏英文互联网，机会可能集中在软件与消费应用两类；验证方法见 §9.2 第 1 项。

**明确不做**：多租户与订阅付费；每条数据都调模型；抓取需登录或绕过验证的站点；自动发邮件、私信或报价；自建 Web 后台与向量库。

---

## 3 需求与约束

| 字段 | 内容 | 确定性 |
|---|---|---|
| 目标能力 | 每周把公开语料压成 3–8 个带证据、带买家线索的机会候选 | 已确认 |
| 必须项 | 原文可追溯、输出可校验、来源可增删、单机部署、无对外服务 | 已确认 |
| 可选项 | 每日运行简报、来源质量对比、机会分自动刷新 | 已确认 |
| 技术栈约束 | Python 3.12、SQLite、DeepSeek API、Linux 单机、Telegram Bot 已有 | 已确认 |
| 维护能力 | 单人，日均 ≤2 小时，无值班 | 假设 |
| 交付形态 | 私有仓库 + 单机常驻进程，Markdown 周报 | 已确认 |
| 预算 | 月现金支出 ≤¥200，其中模型 ≤¥60 | 已确认 |
| 时间盒 | 6 周跑通采集到机会档案全链路 | 假设 |

**假设与影响**：日均 2 小时若不成立（低于 1 小时），§8.1 的 M4–M6 合并为两步、周报降为双周报；6 周若不成立，优先保 M0–M4，机会管理与报告顺延，不影响采集与分析的正确性。

---

## 4 总体架构

### 4.1 处理流程

```text
worker 轮询调度表 ─► 采集 Adapter ─► 原始入库 ─► 标准化 ─► 过滤
                                                          │
                                           标签提取 + E 等级 + 分类
                                                          │
                                                精确/近似去重 + 关联
                                                          │
                                    ┌─────────────────────┴──────────┐
                              快速通道命中                    普通信号
                                    │                              │
                               单条成包                     聚合出包
                                    └──────────────┬───────────────┘
                                                   ▼
                                    分析队列 ─► AI Gateway ─► 引用回验
                                                   ▼
                                      机会匹配与评分 ─► 周报 / 告警
                                                   ▼
                                             人工验证事件
```

瓶颈在 AI Gateway：单次调用 5–20 秒，日 100 条约 20 分钟，可接受；日均超 500 条必须改并发。可跳过的一段是聚合，快速通道单条直接进队列。任一环节失败不阻塞全局：采集失败只影响该来源本轮，分析失败回队列，原始数据始终已落库。

### 4.2 模块职责

| 模块 | 负责 | 不负责 | 输入 → 输出 | 替换成本 |
|---|---|---|---|---|
| 采集 Adapter | 单来源分页、限流、增量游标、超时与异常记录 | 不做价值判断、不调模型、不决定留存 | 来源接口 → raw_signals | 低 |
| 原始层 | 原样保存响应体、来源 ID、原文链接、采集时间、Hash | 不清洗、不覆盖、不删改 | 响应 → raw_signals | 低 |
| 标准化 | 映射 13 个公共字段，写入 normalization_version | 不摘要、不翻译、不改写正文 | raw → normalized_signals | 低 |
| 规则处理器 | 过滤、10 类标签、多标签分类、E 等级 | 不生成商业结论、不判断机会成立 | 标准化 → processing_results | 中 |
| 去重与关联 | 精确去重、字符级近似、跨源关联 | 不物理删除记录，只写关系 | 标准化 → signal_relations | 中 |
| 组装器 | 分流判定、聚合出包、成员固定、优先级键 | 不调模型、不评估机会价值 | 标准化 + 关系 → signal_bundles | 中 |
| AI Gateway | 唯一模型出口：Prompt 与 Schema 版本、缓存、重试、记账、预算闸门 | 不做过滤、不给 E 等级、不给机会分、不推进 V 等级 | 信号包 → analyses | 中 |
| 结果校验器 | Schema 校验、signal_id 归属、quote 连续子串、证据类型匹配 | 不补造证据、不替模型改内容 | analyses → verified / needs_review | 低 |
| 机会管理 | 档案创建与匹配、信号挂接、机会分、生命周期、验证事件 | 不改信号、不推进 V 等级、不自动合并 | analyses → opportunities | 中 |
| 报告与运维 | 日报、周报、来源质量、告警、备份与恢复检查 | 不修改业务数据 | 库 → Markdown / Telegram | 低 |

模块之间只通过 Python 函数接口与数据库事务协作，不在模块里散落 SQL。

---

## 5 关键机制

### 5.1 调度与任务租约

**规则**：调度存在 `sources.schedule_json`，只允许两种形态——`{"kind":"interval","minutes":60}` 与 `{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}`；下次执行时间物化在 `next_run_at`。worker 常驻，每 30 秒扫到期任务；领任务用单条带 `RETURNING` 的 UPDATE 完成「查加锁」一步，靠部分唯一索引保证同一分析任务不会有两个活跃租约。心跳每 60 秒更新，10 分钟无心跳视为失效可被重领。系统不装 crontab，操作系统层只有一个 systemd unit 负责拉起 worker。

**为什么这样定**：调度是业务数据的一部分，改频率、按日期补采、幂等重跑都要求不重启进程就生效；定时器放内存，重启即丢；放 crontab，就变成配置散两处，且挡不住上一轮没跑完时下一轮又起来。

**边界**：worker 单进程串行，任务必须自带超时（单次 HTTP 20 秒、单轮采集 15 分钟）；备份这类维护任务也是调度表里的一行，不走系统定时器。

```sql
-- 领任务：查与锁合成一步；同时接管过期租约，并拦住超过 3 次重试的任务
UPDATE analysis_jobs
   SET status='processing', lease_owner=:owner, attempts=attempts+1,
       started_at=:now, heartbeat_at=:now, lease_expires_at=:now_plus_10min
 WHERE id = (SELECT id FROM analysis_jobs
              WHERE attempts < 3
                AND ( (status IN ('pending','failed')
                       AND (next_attempt_at IS NULL OR next_attempt_at <= :now))
                   OR (status='processing' AND lease_expires_at < :now) )
              ORDER BY priority_key DESC, id ASC
              LIMIT 1)
RETURNING id, bundle_id, attempts;
```

### 5.2 信号分流

**规则**：命中任一条件走单条快速通道——出现货币金额且同句有采购语义；出现征集供应商或招标措辞；出现「谁能承接」类求助；出现「愿意付费」且描述具体问题；有可识别主体且有明确交付物。其余进入聚合：同分类、时间差 ≤14 天、归一化文本相似度 ≥0.55，簇内 ≥3 条或 ≥2 个独立作者即出包；同作者多条计 1，同源转载不计独立来源。

**为什么这样定**：单条高价值信号等聚合会被大量 E0 稀释；全量单条分析又把成本推到不可控。

**边界**：0.55 是初始值，M3 用真实样本校准；该阈值只在同一语言内有效，跨语言不比较。同一簇后续新增成员时新建一个包、把旧包置 `superseded`，由部分唯一索引保证同簇只有一个 `active` 包；周报与队列只读 `active`，同一簇不会重复出现。单条包的 `cluster_key` 为空，不受该约束。

### 5.3 相似度算法

**规则**：先归一化（去 URL、去邮箱、去引用块、小写、压缩空白），再按语言取 n-gram：英文按词三元组、中文按字符二元组，用 Jaccard 计算。不做全量两两比较：先按「分类 + 14 天窗口」分桶，桶内用关键词倒排取交集生成候选对；桶内超过 500 条时只取倒排命中前 20 的同桶信号。相似只写 `similar_to` 关系，不删除记录。

**为什么这样定**：全量两两比较在 10 万条量级是 50 亿次配对，跑不完；倒排取交集把候选对压到千级。

**边界**：字符 n-gram 抓不到同义改写（换了说法就不同）。这是刻意接受的代价——用 embedding 换召回率要引入向量库与不可解释的阈值，V1 不做。

### 5.4 标签与 E 等级

**规则**：10 个标签各取 `true`/`false`/`unknown`，命中记 rule_id、原文偏移与原文片段，规则版本存 `tag_rule_version`：pain_signal、spending_signal、purchase_intent、supplier_seeking、budget_evidence、workaround_signal、recurring_signal、buyer_identifiable、urgency_signal、alternative_signal。

E 等级由标签推导，取满足的最高一级：`budget_evidence` 或 `supplier_seeking` 为 true → E3；`spending_signal` 或 `workaround_signal` 为 true → E2；`pain_signal` 为 true → E1；均不成立 → E0。决定该等级的标签为 unknown 时落 `needs_review`，不自动升级。关键词命中数不参与升级。

**为什么这样定**：E 等级若由模型给，同一批数据两次调用结果不同，历史分析不可比；由标签推导，每次可重放。

**边界**：`false` 只表示本条规则没找到证据，不代表现实中不存在；统计漏标率时 false 计入分母。

### 5.5 引用回验

**规则**：每条证据必须带 `signal_id`、`quote`、`type`、`field_path`。程序校验六项：signal_id 存在；属于本分析包；quote 是原文连续子串（比较前对空白做归一化）；长度 15–200 字符，原文更短则按原文长度；`type` 与所在字段允许取值一致；quote 保留原语言。任一不过，整条落 `needs_review`，不写 evidence_items。

**为什么这样定**：这是唯一能低成本挡住「编造预算」「把抱怨读成购买意愿」「翻译后冒充原文」的闸门。

**边界**：回验只证明引用存在，不证明解释正确；后者靠每周抽 50 条人工复核。

### 5.6 优先级与两类评分

**规则**：出包时算一次 `priority_key`（整数，越大越先分析）＝ `E 等级 × 1000000 + 单条包 100000 + min(独立作者数,99) × 1000 + (999 − 距今天数)`，入库后队列只按它排序，查询走索引。展示分 `display_score = base(E) + min(20, 2×独立作者数) + 5×跨来源 − 10×缺时间或缺链接`，clamp 到 0–100，只用于周报展示。机会分四维各 0–5：买家可识别度、支出或预算证据、可触达性、交付可行性，`opportunity_score = 四项之和 / 20 × 100`，无依据的维度记 unknown 按 0 计，展示时同时写「4 项中 n 项有依据」。

**为什么这样定**：给队列硬造加权公式，权重没数据支撑，调一次谁也说不出好坏；把排序键物化成整数列，队列查询才走索引，不必每次 join 五张表算分数。

**边界**：机会数不足 20 个前不动机会分权重；任何公式改动升 `score_version`，保证历史分可比。

### 5.7 成本与失败语义

**规则**：调用前查缓存，Key = 输入 Hash + prompt_version + model_name + task_type + schema_version。闸门：日调用 ≤200 次、单次输入 ≤30k token、月 ≤$8；触线暂停新任务、保留 pending、发一条告警。HTTP 429 与 5xx 重试，退避 2/4/8 秒，最多 3 次；其余 4xx 不重试，直接 failed 并记错误码。聚合包只在新增证据 ≥3 条时重做完整分析，否则跑增量。

**为什么这样定**：聚合包每来一条新信号就整包重算，费用会随簇存活时间线性膨胀，而结论几乎不变。

**边界**：闸门是硬停不是降级；超预算宁可当天不出结果，也不换便宜模型——换模型会让输出质量漂移，污染历史分析的可比性。

---

## 6 数据与契约

### 6.1 数据模型

一期 13 张表，机会管理上线时增补 4 张。完整可执行 DDL 见附录 C——它就是仓库里 `migrations/001_schema_core.sql` 与 `migrations/002_schema_opportunity.sql` 的全部内容，`sie db migrate` 按文件名顺序执行，不再维护第二份 DDL。所有时间存 UTC ISO8601 文本，展示时转 Asia/Shanghai。

| 表 | 作用 | 关键不变量 |
|---|---|---|
| sources | 来源配置、调度、配额、条款核验 | source_key 唯一；停用不改历史行 |
| source_runs | 每次采集运行结果 | run_id 唯一；成功与失败都记一行 |
| raw_signals | 原样响应体与元信息 | (source_id, external_id) 唯一；UPDATE、DELETE 被触发器拒绝 |
| normalized_signals | 标准化结果 | (raw_id, normalization_version) 唯一 |
| processing_results | 过滤状态、分类、E 等级、各规则版本 | (signal_id, 三个规则版本) 唯一；rejected 必须有原因 |
| signal_tags | 10 个标签的取值与证据位置 | (processing_id, tag) 唯一；取值限 true/false/unknown |
| signal_relations | 重复、相似、跨源关系 | (from, to, rel_type) 唯一；from < to 抹平方向 |
| signal_bundles | 单条或聚合分析包 | bundle_key 唯一；priority_key 入库即定；同簇只有一个 active 包 |
| bundle_members | 包与信号成员关系 | 复合主键；只插不改 |
| analysis_jobs | 队列、租约、重试 | (bundle, prompt, schema, model, input_hash) 唯一；同组合只允许一个 processing |
| analyses | 模型输出与版本 | 同输入同版本唯一；output_json 不可 UPDATE |
| evidence_items | 通过校验的证据引用 | (analysis, signal, field_path, quote) 唯一 |
| ai_usage | 请求、Token、费用、缓存命中 | 一次请求一行，失败请求也记 |

二期四张表：opportunities（档案与当前 V 等级）、opportunity_signals（机会与信号挂接）、opportunity_events（状态变更与访谈、报价、试点、收款）、user_feedback（对聚合与分类的人工反馈，不覆盖算法结果）。

### 6.2 接口契约

所有写操作走 CLI，每个命令带 `--dry-run`；退出码 0 成功、1 业务失败、2 参数或配置错误。

| 方法 | 路径／命令 | 用途 | 关键字段 | 失败处理 |
|---|---|---|---|---|
| CLI | `sie db migrate` | 执行 migration，可重复跑 | target | 失败回滚到迁移前，非零退出 |
| CLI | `sie source add/list/enable/test` | 来源管理与连通性自检 | schedule、quota | 自检失败只告警，不禁用已启用来源 |
| CLI | `sie collect --source hn --limit 200` | 单来源增量采集 | since、limit | 超时即断，记 source_runs，不写半条 |
| CLI | `sie import csv <path>` | CSV 导入，走同一流水线 | 13 个公共字段 | 行级报错汇总，不整体回滚 |
| CLI | `sie process --limit 500` | 过滤、标签、分类、E 等级 | limit、rule_version | 单条异常跳过并记原因 |
| CLI | `sie build --window 14d` | 分流与聚合出包 | window、min_members | 不足阈值不出包，正常退出 |
| CLI | `sie analyze --limit 20` | 消费队列 | limit、budget_left | 触闸门即停；失败退回 pending |
| CLI | `sie bundle merge/split/feedback` | 人工修正聚合，写独立反馈 | bundle_id、label | 不覆盖算法原始结果 |
| CLI | `sie opportunity event add` | 记录访谈、报价、试点、收款 | type、对象、金额、日期 | 只接受人工执行，拒绝批量导入 V 等级 |
| CLI | `sie report weekly` / `sie backup` | 周报与备份 | week、retain | 无候选输出空报，不报错 |

### 6.3 结构化输出契约

`type` 与 `field_path` 必填，回验按它们判断证据是否落在正确字段下。

```json
{
  "bundle_id": "b-7f3a91",
  "finding_summary": "多语言站点校对环节的人力成本被反复提到",
  "buyer_segments": [
    {"segment": "5 人以下 SaaS 团队",
     "evidence": [{"signal_id": 3312, "field_path": "buyer_segments[0]", "type": "buyer",
                   "quote": "we pay a freelancer $400 a month just for proofreading"}]}
  ],
  "facts": [
    {"statement": "至少 4 位独立作者提到校对环节",
     "evidence": [{"signal_id": 3312, "field_path": "facts[0]", "type": "fact",
                   "quote": "we pay a freelancer $400 a month just for proofreading"}]}
  ],
  "inferences": [
    {"statement": "现有工具对长尾语言覆盖不足", "basis_signal_ids": [3312], "confidence": "low"}
  ],
  "commercial_evidence": {"spending": [], "budget": [], "purchase_intent": [], "supplier_seeking": [], "workaround": []},
  "existing_solutions": ["Grammarly", "外包校对"],
  "opportunity_hypotheses": [
    {"hypothesis": "按语言对拆分的批量校对 API", "buyer": "独立开发者",
     "why_now": "多语言发布成本上升", "key_unknowns": ["是否接受 API 形态"]}
  ],
  "unknowns": ["是否愿意为 API 付费"],
  "recommended_validation": ["访谈 3 位提到该问题的作者"],
  "analysis_confidence": "medium"
}
```

**硬规则**：① 出现 `evidence_grade`、`opportunity_score`、`validation_grade` 任一字段，整条作废；② 证据必须带 signal_id、field_path、type、quote，缺一落 needs_review；③ inferences 里出现金额或预算数字，判违规；④ 校验失败整条重试，最多 3 次，不做局部修补；⑤ 包内独立作者少于 2 人时 `analysis_confidence` 不得为 high。

---

## 7 运行与成本

| 项 | 内容 |
|---|---|
| 部署 | `python3.12 -m venv .venv && .venv/bin/pip install -e . && .venv/bin/sie db migrate`；`systemctl enable --now sie-worker`（Restart=always，MemoryMax=1G） |
| 调度 | 无 crontab。调度表三行起步：采集每小时、处理与出包每日 02:20、备份每日 03:10；worker 轮询 30 秒 |
| 暴露面 | 不开放公网端口；Datasette 若启用只绑 127.0.0.1:8001 走 SSH 隧道；Telegram 只做出站 |
| 成本 | 单次入 1.5k + 出 0.4k token，峰值未命中 $0.30/$1.20 每百万 → 约 $0.00093；日 100 次约 $0.093，月约 $2.8（≈¥20）；闸门日 200 次、月 $8 |
| 容量 | 24 个检索式每小时各 1 次、每次 50 条上限，日上限 2.88 万条；去重与时间窗过滤后实际 300–800 条/天，一年约 20 万原始行，单库 <1GB；raw_signals 超 200 万行或库超 5GB 时把 12 个月前数据移入 archive 库 |
| 观测 | 日志进 journald 带 run_id；健康判据为 24 小时内有新增原始行、无超 6 小时 pending、无超 10 分钟租约；异常经 Telegram 单条推送 |
| 备份与回滚 | 每日 03:10 `sqlite3 sie.db ".backup backup/sie-$(date +%F).db"`，留 14 天；代码用 git tag 回滚，数据用最近备份加重跑当日采集 |

---

## 8 阶段与验收

### 8.1 里程碑

| 阶段 | 交付 | 验收（工程判据） |
|---|---|---|
| M0（第 1 周） | 仓库骨架、配置加载、migration、CLI 基础命令、日志与 run_id | 新机器照 README 装完即跑通；migration 连跑两次结果一致；Key 不出现在代码与日志 |
| M1（第 1–2 周） | 采集 Adapter 接口、HN 采集、CSV 导入、原始入库、调度表与租约 | 重复采集不产生重复原始行；断网不留半条；单来源失败不影响其他来源 |
| M2（第 2–3 周） | 标准化、过滤规则、标签提取、分类、E 等级、精确去重 | 每条信号有状态与规则版本；被过滤的保留原文；同输入同版本结果一致 |
| M3（第 3 周） | 近似去重、跨源关联、分流与聚合、人工合并拆分、来源质量报告 | 簇成员可追溯；重跑出包稳定；三来源各 100–200 条样本完成人工抽查 |
| M4（第 4–5 周） | AI Gateway、Prompt 与 Schema、缓存、重试、预算闸门、引用回验 | 调用全部过 Gateway；回验不通过率可统计；同输入复跑命中缓存；失败可恢复 |
| M5（第 5 周） | 机会档案、匹配、机会分、生命周期、验证事件 | 一个机会挂多条信号；新证据更新既有机会；V 等级只能由事件推导 |
| M6（第 6 周） | 日报、周报、告警、备份与恢复检查 | 连续运行 14 天；来源异常有告警；备份恢复后行数一致；周报每条可点回证据 |

### 8.2 实验指标

业务判据，内部实验值，不代表行业标准。

| 指标 | 目标 |
|---|---:|
| 原始记录可追溯到原文 | 100% |
| 引用回验程序通过率 | 100% |
| 引用解释人工抽查正确率 | ≥95% |
| 精确重复识别率（构造 100 条样本） | ≥99% |
| 近似聚合误聚率（人工抽 30 簇） | ≤10% |
| 模型调用经 Gateway 比例 | 100% |
| 每周候选人工判定「值得研究」 | ≥3 条 |
| 候选中有明确商业行为证据的比例 | 首月建基线 |
| 六周内接触潜在买家 | ≥5 个 |
| 六周内完成真实访谈 | ≥3 次 |

采集量与调用量不作为成功标准。来源是否值得维护按「有效商业信号比例」逐源统计，不看总量。

### 8.3 测试策略

单元测试覆盖纯函数：归一化、n-gram 相似度、E 等级映射、priority_key 计算、quote 校验。每个函数三类夹具——正例、反例、边界（空正文、纯 emoji、超长文本、中英混排）。

集成测试用一份 300 条的静态响应夹具跑完整流水线，断言行数与关系数与基线一致；这套夹具同时是回归基线，规则升版本时必须给出差异报告。

验收测试只验可观察事实：连跑两次不产生重复行、断网不留半条、租约过期能被重领、备份恢复后行数一致。断言直接查数据库，不走业务函数。

---

## 9 边界与风险

### 9.1 数据与合规边界

Hacker News：走官方 API 与 Algolia 检索接口，只取公开帖子与评论，控制请求频率；不采集非公开字段。

Stack Exchange：走 API 2.3，免 key 配额 300 次/天，超配额停当日；不解析网页。

App Store 评论：走 iTunes 公开评论 feed，只取公开评论与评分，限频率；该接口未写入官方文档，每周巡检，失效降级为 CSV。

GitHub：只走 REST Search API，必须带只读 PAT；未鉴权配额 60 次/小时，一次全量核实就能耗尽，无 PAT 不启用；不回写 Issue。

中国政府采购网：不接入自动采集。官网返回 403，检索接口提示访问过于频繁。境内信号走招聘 JD，人工整理为 CSV 导入，单条约 30 秒，每周上限 30 条。

Reddit 与境内平台（知乎、微博、豆瓣）：不接入。前者条款未授予模型训练用途且实测不可达，后者均需授权或返回 4xx。

来源启用前必须在 sources 表记录：官方入口、条款链接、是否允许自动化、是否允许提交第三方模型、配额、核实日期。

### 9.2 风险与待验证

| 风险／未知 | 触发条件 | 验证方法 | 判定阈值 | 若失败怎么办 |
|---|---|---|---|---|
| 来源偏英文互联网，机会集中在软件与消费应用 | 连续三周候选行业少于 3 类 | 按分类标签统计周报候选 | 出现 ≥3 类 | 增接服务采购类来源或中文 JD，砍掉贡献最低的来源 |
| 字符 n-gram 对同义改写不敏感 | 簇成员被人判「不是同一问题」 | 抽 30 簇人工标注 | 误聚 ≤10% | 加停用词与实体抽取，仍不行再评估向量方案 |
| 倒排分桶漏掉跨表述的同一问题 | 人工发现同一问题散落在多个簇 | 每周人工扫一遍未被聚合的高分信号 | 漏聚 ≤15% | 放宽桶内候选上限，或把同分类信号全配对 |
| 模型把抱怨读成购买意图 | E3 判定被人工推翻 | 每周抽 20 条 E3 复核 | 推翻率 ≤15% | 收紧 E3 为必须含金额或明确征集，并对该来源降权 |
| 费用触顶 | 日调用 >200 | 读 ai_usage 日汇总 | 月费用 ≤$8 | 拉长聚合窗口、提高重算门槛到 ≥5 条新证据 |
| 单人维护跟不上 | 连续两周有任务堆积未处理 | 看 pending 堆积与周报延迟 | 无堆积超 3 天 | 砍 M6 报告项，保采集、处理与出包 |
| worker 单点故障 | 进程反复重启或心跳中断 | journald 里连续两次非零退出 | 24 小时内无中断 | 拆出采集与分析两个 unit，各自独立重启 |

---

## 10 最终设计决策

1. 程序承担标准化、过滤、标签、E 等级、去重、聚合与评分，模型只做语义理解与假设生成。
2. 调度表、任务队列、租约全部落在数据库，进程内轮询执行，不使用 crontab。
3. 原始数据只增不改并由触发器兜底；标准化、过滤、分析、评分结果全部带版本，新版本不覆盖旧版本。
4. 信号走两条通道：规则命中的单条快速通道直接出包，其余按相似度与时间窗聚合出包。
5. E0–E3 由标签推导且可重放，模型不输出 E 等级、机会分与 V 等级。
6. 所有模型调用经 AI Gateway，Gateway 统一管 Prompt、Schema、缓存、重试与记账。
7. 每条证据都必须通过六项校验：signal_id 存在、属于本分析包、quote 为原文连续子串、长度 15–200 字符、type 与所在字段匹配、quote 保留原语言。
8. 队列用物化的整数排序键，不用加权公式；展示分与机会分分开计算，均带版本号。
9. 人工修正聚合只写反馈记录，不覆盖算法结果；V 等级只能由人工验证事件推进。
10. 证据不足就输出空周报，不降低标准凑数量。

---

## 附录 A 候选与选型

核实日期 2026-12-17。

| 候选 | 最终地址 | star／规模 | 语言 | 协议 | 最近更新 | 运行依赖 | 已知限制 |
|---|---|---|---|---|---|---|---|
| 数据库调度 + 常驻 worker | 本项目自建 | — | Python | — | — | 单进程 | 需心跳与租约，进程挂了靠 systemd 拉起 |
| crontab + 短进程 | 系统自带 | — | — | — | — | 无 | 无法阻止任务重叠，调度与业务配置散两处 |
| APScheduler | https://github.com/agronholm/apscheduler | ★7771 | Python | MIT | 2026-12 | 一个库 | 定时器在内存，重启丢，不能按日期补采 |
| DeepSeek JSON Output + Pydantic | https://api-docs.deepseek.com/guides/json_mode/ | — | — | 官方能力 | 2026-12 | 无新增 | 嵌套过深时报错率上升，需自建重试 |
| instructor | https://github.com/567-labs/instructor | ★14195 | Python | MIT | 2026-12 | 一个库 | 多一层封装，调试栈更深 |
| Datasette | https://github.com/simonw/datasette | ★11823 | Python | Apache-2.0 | 2026-12 | 单进程 | 只读，写操作要另开接口 |
| SQLAdmin | https://github.com/smithyhq/sqladmin | ★2870 | Python | BSD-3-Clause | 2026-12 | 需 FastAPI | 仓库已迁组织，旧地址 301 |
| NocoDB | https://github.com/nocodb/nocodb | ★65747 | TypeScript | Sustainable Use License 1.0 | 2026-12 | 需 Postgres + Node | 根目录无 LICENSE，许可限内部或非商业使用 |

加权按六维权重 30／20／15／15／10／10 折算百分制（单项 0–3 分换算为 得分 ÷ 3 × 权重），≥75 视为主推门槛。

| 候选 | 能力匹配 | 维护活跃 | 许可 | 集成成本 | 运行时 | 可替换 | 加权总分 | 结论 |
|---|---|---|---|---|---|---|---|---|
| 数据库调度 + 常驻 worker | 3 | 3 | 3 | 2 | 2 | 3 | 92 | 主推 |
| crontab + 短进程 | 1 | 3 | 3 | 3 | 3 | 2 | 77 | 备选 |
| APScheduler | 1 | 3 | 3 | 2 | 3 | 2 | 72 | 淘汰 |
| DeepSeek JSON + Pydantic | 3 | 3 | 3 | 3 | 3 | 2 | 97 | 主推 |
| instructor | 3 | 3 | 3 | 2 | 2 | 3 | 92 | 备选 |
| Datasette | 3 | 2 | 3 | 3 | 3 | 3 | 93 | 主推 |
| SQLAdmin | 2 | 2 | 3 | 2 | 2 | 3 | 75 | 备选 |
| NocoDB | 2 | 3 | 1 | 1 | 1 | 1 | 57 | 淘汰 |

**淘汰理由**：APScheduler 的定时器活在内存里，重启即丢，且无法按日期补采，与「调度是业务数据」直接冲突；NocoDB 出局不是许可而是运行时——它要 Postgres 加 Node 常驻，与单机零新增基础设施冲突；crontab 只作应急备选，它挡不住任务重叠，补上锁就长成了 worker；instructor 在需要多模型或复杂嵌套重试时启用，SQLAdmin 仅在需要网页标注时启用。

## 附录 B 事实来源

| 事实 | 来源链接 | 核实日期 |
|---|---|---|
| HN Algolia 检索接口返回 200，无需鉴权 | https://hn.algolia.com/api/v1/search?query=alternative&tags=comment&hitsPerPage=100 | 2026-12-17 |
| Stack Exchange API 2.3 免 key 配额 300 次/天 | https://api.stackexchange.com/docs/throttle | 2026-12-17 |
| iTunes 评论 feed 的 cn 与 us 两个区域均返回 200 | https://itunes.apple.com/cn/rss/customerreviews/page=1/id=414478124/sortby=mostrecent/json | 2026-12-17 |
| GitHub Search 未鉴权 60 次/小时 | https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api | 2026-12-17 |
| 中国政府采购网返回 403（403 本身即结论），检索接口提示访问过于频繁 | https://www.ccgp.gov.cn/ | 2026-12-17 |
| DeepSeek flash 峰值未命中 $0.30 / $1.20 每百万 token | https://api-docs.deepseek.com/quick_start/pricing/ | 2026-12-17 |
| DeepSeek 支持 JSON Output 模式 | https://api-docs.deepseek.com/guides/json_mode/ | 2026-12-17 |
| Datasette PyPI 稳定版 0.65.7 | https://pypi.org/project/datasette/ | 2026-12-17 |
| NocoDB 根目录无 LICENSE，LICENSE.md 为 Sustainable Use License 1.0 | https://raw.githubusercontent.com/nocodb/nocodb/develop/LICENSE.md | 2026-12-17 |

实测明细：以上端点均由本机 curl 直连核实，出口 IP 60.205.164.205（北京）。

**待验证项**：① iTunes 评论 feed 的长期可用性与频率上限——见 §9.1，每周巡检；② 相似度阈值 0.55 需用真实样本校准——见 §9.2 第 2 项；③ 倒排分桶的漏聚率——见 §9.2 第 3 项；④ 机会分四维权重在 20 个机会后回看——见 §5.6 边界；⑤ 招聘 JD 单条 30 秒为估计值，首次导入 100 条后据实修订。

## 附录 C 数据库 DDL

以下 SQL 为建库原文，按序执行即可。表和每个字段都带 `--` 注释：SQLite 没有 `COMMENT ON`，注释随 DDL 存放，`sqlite3 sie.db ".schema"` 能直接读出。时间字段为 UTC ISO8601 文本，布尔用 0/1 并加 CHECK。

```sql
PRAGMA journal_mode = WAL;      -- 读写并发：读不阻塞写
PRAGMA synchronous = NORMAL;    -- WAL 下的推荐级别，掉电最多丢最后一个事务
PRAGMA foreign_keys = ON;       -- 外键必须显式打开，SQLite 默认关闭
PRAGMA busy_timeout = 5000;     -- 写锁等待 5 秒再报 database is locked

-- 001 sources 来源配置：调度、配额、条款核验状态
CREATE TABLE sources (
  id                INTEGER PRIMARY KEY,                                   -- 主键
  source_key        TEXT    NOT NULL UNIQUE,                               -- 来源标识：hn / se / appstore_cn / jd_csv
  display_name      TEXT    NOT NULL,                                      -- 展示名
  kind              TEXT    NOT NULL CHECK (kind IN ('api','feed','csv')), -- 采集方式：接口 / 订阅源 / 人工导入
  enabled           INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),   -- 是否启用：1 启用 0 停用
  schedule_json     TEXT    NOT NULL,                                      -- 调度：{"kind":"interval","minutes":60} 或 {"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}
  next_run_at       TEXT,                                                  -- 下次到期时间，worker 据此取任务
  last_run_at       TEXT,                                                  -- 最近一次运行开始时间
  quota_limit       INTEGER,                                               -- 单位时间请求上限
  quota_window_sec  INTEGER,                                               -- 配额时间窗（秒）
  terms_url         TEXT,                                                  -- 使用条款地址
  allows_automation INTEGER NOT NULL DEFAULT 0 CHECK (allows_automation IN (0,1)), -- 条款是否允许自动化采集
  allows_llm        INTEGER NOT NULL DEFAULT 0 CHECK (allows_llm IN (0,1)),        -- 条款是否允许提交第三方模型
  verified_at       TEXT,                                                  -- 条款与接口的最近核验日期
  config_json       TEXT    NOT NULL DEFAULT '{}',                         -- 来源专有配置：检索式、国家、app_ids
  created_at        TEXT    NOT NULL,                                      -- 创建时间
  updated_at        TEXT    NOT NULL                                       -- 更新时间
);

-- 002 source_runs 每次采集运行的结果，用于来源质量与失败率统计
CREATE TABLE source_runs (
  id            INTEGER PRIMARY KEY,                                                -- 主键
  run_id        TEXT    NOT NULL UNIQUE,                                            -- 运行标识，日志里同一个值
  source_id     INTEGER NOT NULL REFERENCES sources(id),                            -- 所属来源
  started_at    TEXT    NOT NULL,                                                   -- 开始时间
  finished_at   TEXT,                                                               -- 结束时间，运行中为空
  status        TEXT    NOT NULL CHECK (status IN ('running','ok','partial','failed')), -- 运行状态
  request_count INTEGER NOT NULL DEFAULT 0,                                         -- 发出的 HTTP 请求数
  fetched       INTEGER NOT NULL DEFAULT 0,                                         -- 拉到条目数
  inserted      INTEGER NOT NULL DEFAULT 0,                                         -- 新写入原始表条数
  duplicate     INTEGER NOT NULL DEFAULT 0,                                         -- 命中唯一约束而跳过的条数
  error_count   INTEGER NOT NULL DEFAULT 0,                                         -- 出错条数
  error_excerpt TEXT,                                                               -- 首条错误的截断文本
  cursor_json   TEXT                                                                -- 增量游标：上次拉到的位置
);
CREATE INDEX idx_runs_source ON source_runs(source_id, started_at DESC);  -- 按来源看最近运行

-- 003 raw_signals 原始响应，只增不改，用于追溯与重跑
CREATE TABLE raw_signals (
  id           INTEGER PRIMARY KEY,                     -- 主键
  source_id    INTEGER NOT NULL REFERENCES sources(id), -- 所属来源
  external_id  TEXT    NOT NULL,                        -- 来源内唯一 ID
  url          TEXT,                                    -- 原文链接
  published_at TEXT,                                    -- 来源给出的发布时间
  fetched_at   TEXT    NOT NULL,                        -- 采集时间
  http_status  INTEGER,                                 -- 采集时的 HTTP 状态码
  content_hash TEXT    NOT NULL,                        -- 响应体 sha256，用于判重与变更检测
  payload_json TEXT    NOT NULL,                        -- 原始响应体，原样保存
  UNIQUE (source_id, external_id)                       -- 同来源同 ID 只允许一条
);
CREATE INDEX idx_raw_published ON raw_signals(published_at);  -- 按时间取近期数据
CREATE TRIGGER trg_raw_no_update BEFORE UPDATE ON raw_signals
BEGIN SELECT RAISE(ABORT,'raw_signals is append-only'); END;  -- 禁止改原始数据
CREATE TRIGGER trg_raw_no_delete BEFORE DELETE ON raw_signals
BEGIN SELECT RAISE(ABORT,'raw_signals is append-only'); END;  -- 禁止删原始数据

-- 004 normalized_signals 标准化结果，字段名与来源无关，按版本可多份
CREATE TABLE normalized_signals (
  id                    INTEGER PRIMARY KEY,                                                  -- 主键
  raw_id                INTEGER NOT NULL REFERENCES raw_signals(id),                            -- 对应原始记录
  normalization_version TEXT    NOT NULL,                                                     -- 标准化规则版本
  external_id           TEXT    NOT NULL,                                                     -- 来源内唯一 ID
  title                 TEXT,                                                                 -- 标题，评论类可空
  body                  TEXT    NOT NULL,                                                     -- 正文，永不因清洗而改写
  author_id             TEXT,                                                                 -- 作者 ID，匿名来源为空
  author_name           TEXT,                                                                 -- 作者显示名
  published_at          TEXT,                                                                 -- 发布时间
  collected_at          TEXT    NOT NULL,                                                     -- 采集时间
  source_url            TEXT,                                                                 -- 原文链接
  lang                  TEXT    CHECK (lang IN ('en','zh','und')),                             -- 语言：英文 / 中文 / 未识别
  content_type          TEXT    CHECK (content_type IN ('post','comment','review','issue','jd')), -- 内容类型
  content_hash          TEXT    NOT NULL,                                                     -- 归一化后正文的 sha256，用于精确去重
  metadata_json         TEXT    NOT NULL DEFAULT '{}',                                        -- 来源特有字段
  created_at            TEXT    NOT NULL,                                                     -- 创建时间
  UNIQUE (raw_id, normalization_version)                                                      -- 同一原始记录每版本只留一条
);
CREATE INDEX idx_norm_hash ON normalized_signals(content_hash);        -- 按内容哈希快速判重
CREATE INDEX idx_norm_published ON normalized_signals(published_at);   -- 按时间取窗口

-- 005 processing_results 每轮规则处理的结果：过滤、分类、E 等级
CREATE TABLE processing_results (
  id                     INTEGER PRIMARY KEY,                                                          -- 主键
  signal_id              INTEGER NOT NULL REFERENCES normalized_signals(id),                            -- 被处理的信号
  filter_status          TEXT    NOT NULL CHECK (filter_status IN ('accepted','rejected','needs_review')), -- 过滤结论
  filter_reason          TEXT,                                                                          -- 过滤原因，rejected 与 needs_review 必填
  category_json          TEXT    NOT NULL DEFAULT '[]',                                                  -- 多标签分类，如 ["software_and_technology"]
  e_grade                TEXT    NOT NULL CHECK (e_grade IN ('E0','E1','E2','E3')),                       -- 公开证据等级
  e_grade_reason         TEXT    NOT NULL,                                                                -- 判定依据，写明命中哪些标签
  filter_rule_version    TEXT    NOT NULL,                                                                -- 过滤规则版本
  tag_rule_version       TEXT    NOT NULL,                                                                -- 标签规则版本
  classification_version TEXT    NOT NULL,                                                                -- 分类规则版本
  processed_at           TEXT    NOT NULL,                                                                -- 处理时间
  UNIQUE (signal_id, filter_rule_version, tag_rule_version, classification_version),                      -- 同版本组合只留一条
  CHECK (filter_status = 'accepted' OR filter_reason IS NOT NULL)                                         -- 被拒必须给原因
);
CREATE INDEX idx_proc_grade ON processing_results(e_grade, filter_status);  -- 按等级取高分信号

-- 006 signal_tags 10 个商业行为标签的取值与证据位置
CREATE TABLE signal_tags (
  id              INTEGER PRIMARY KEY,                        -- 主键
  processing_id   INTEGER NOT NULL REFERENCES processing_results(id), -- 所属处理结果
  tag             TEXT    NOT NULL CHECK (tag IN (            -- 标签名，共 10 个
                    'pain_signal','spending_signal','purchase_intent','supplier_seeking',
                    'budget_evidence','workaround_signal','recurring_signal',
                    'buyer_identifiable','urgency_signal','alternative_signal')),
  value           TEXT    NOT NULL CHECK (value IN ('true','false','unknown')), -- 取值：命中 / 未命中 / 无法判断
  rule_id         TEXT    NOT NULL,                           -- 命中的规则 ID
  evidence_offset INTEGER,                                    -- 证据在正文中的起始偏移
  evidence_quote  TEXT,                                       -- 证据原文片段
  UNIQUE (processing_id, tag)                                 -- 一次处理里每个标签只留一行
);

-- 007 signal_relations 重复、相似、跨源关联，只写关系不删数据
CREATE TABLE signal_relations (
  id                INTEGER PRIMARY KEY,                                                              -- 主键
  from_signal_id    INTEGER NOT NULL REFERENCES normalized_signals(id),                                -- 起点信号，恒为较小 ID
  to_signal_id      INTEGER NOT NULL REFERENCES normalized_signals(id),                                -- 终点信号，恒为较大 ID
  rel_type          TEXT    NOT NULL CHECK (rel_type IN ('duplicate_of','similar_to','same_topic_candidate')), -- 关系类型
  score             REAL,                                                                              -- 相似度得分 0–1
  algorithm_version TEXT    NOT NULL,                                                                  -- 算法版本
  created_at        TEXT    NOT NULL,                                                                  -- 创建时间
  UNIQUE (from_signal_id, to_signal_id, rel_type),                                                     -- 同关系不重复写
  CHECK (from_signal_id < to_signal_id)                                                                -- 无向关系存成有向，抹掉方向
);

-- 008 signal_bundles 分析输入包：单条高价值信号或一簇普通信号
CREATE TABLE signal_bundles (
  id                INTEGER PRIMARY KEY,                                                         -- 主键
  bundle_key        TEXT    NOT NULL UNIQUE,                                                     -- 包指纹 sha256(类型 + 算法版本 + 成员 ID)
  bundle_type       TEXT    NOT NULL CHECK (bundle_type IN ('single','cluster')),                -- 单条包 / 聚合包
  cluster_key       TEXT,                                                                        -- 聚合键：归一化关键词 + 分类
  algorithm_version TEXT    NOT NULL,                                                            -- 聚合算法版本
  input_hash        TEXT    NOT NULL,                                                            -- 包内容哈希，供缓存与重算判定
  window_start      TEXT    NOT NULL,                                                            -- 时间窗起点
  window_end        TEXT    NOT NULL,                                                            -- 时间窗终点
  member_count      INTEGER NOT NULL,                                                            -- 成员信号数
  author_count      INTEGER NOT NULL,                                                            -- 独立作者数，同作者多条只计 1
  source_count      INTEGER NOT NULL,                                                            -- 独立来源数，同源转载不另计
  max_e_grade       TEXT    NOT NULL CHECK (max_e_grade IN ('E0','E1','E2','E3')),                -- 包内最高证据等级
  priority_key      INTEGER NOT NULL,                                                            -- 排队键 = E×1000000 + 单条 100000 + min(作者,99)×1000 + (999−天数)
  status            TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active','superseded')),   -- 包状态：簇扩大后旧包置 superseded，只留痕不进报告
  created_at        TEXT    NOT NULL                                                             -- 创建时间
);
CREATE INDEX idx_bundles_queue ON signal_bundles(priority_key DESC, created_at);  -- 按优先级出包
CREATE UNIQUE INDEX uq_bundle_active_cluster                                     -- 同一簇同时只有一个活跃包
  ON signal_bundles(cluster_key) WHERE status = 'active' AND cluster_key IS NOT NULL;

-- 009 bundle_members 包与信号的成员关系，生成后不可改
CREATE TABLE bundle_members (
  bundle_id INTEGER NOT NULL REFERENCES signal_bundles(id),      -- 所属包
  signal_id INTEGER NOT NULL REFERENCES normalized_signals(id),  -- 成员信号
  PRIMARY KEY (bundle_id, signal_id)                             -- 同包同信号只一行
);
CREATE TRIGGER trg_members_no_update BEFORE UPDATE ON bundle_members
BEGIN SELECT RAISE(ABORT,'bundle_members is immutable'); END;   -- 成员固定，改就重出包

-- 010 analysis_jobs 分析队列：状态机、租约、重试
CREATE TABLE analysis_jobs (
  id               INTEGER PRIMARY KEY,                                                              -- 主键
  bundle_id        INTEGER NOT NULL REFERENCES signal_bundles(id),                                    -- 输入包
  prompt_version   TEXT    NOT NULL,                                                                  -- Prompt 版本
  schema_version   TEXT    NOT NULL,                                                                  -- 输出 Schema 版本
  model_name       TEXT    NOT NULL,                                                                  -- 模型名
  input_hash       TEXT    NOT NULL,                                                                  -- 输入哈希，与上面三项共同决定是否复用已有结果
  task_type        TEXT    NOT NULL CHECK (task_type IN ('full','incremental')),                       -- 全量分析 / 增量分析
  status           TEXT    NOT NULL CHECK (status IN                                                 -- 队列状态
                     ('pending','processing','succeeded','failed','needs_review','cancelled')),
  priority_key     INTEGER NOT NULL,                                                                  -- 继承自包的排队键
  lease_owner      TEXT,                                                                              -- 租约持有者标识
  lease_expires_at TEXT,                                                                              -- 租约到期时间，过期可被重领
  heartbeat_at     TEXT,                                                                              -- 最近心跳时间
  attempts         INTEGER NOT NULL DEFAULT 0,                                                        -- 已尝试次数，上限 3
  next_attempt_at  TEXT,                                                                              -- 下次可尝试时间，退避用
  last_error       TEXT,                                                                              -- 最近一次错误摘要
  created_at       TEXT    NOT NULL,                                                                  -- 创建时间
  started_at       TEXT,                                                                              -- 开始时间
  finished_at      TEXT,                                                                              -- 结束时间
  UNIQUE (bundle_id, prompt_version, schema_version, model_name, input_hash)                           -- 同输入同版本只排一次
);
CREATE INDEX idx_jobs_queue ON analysis_jobs(status, priority_key DESC, next_attempt_at);  -- 取任务走索引
CREATE UNIQUE INDEX uq_jobs_active                                                        -- 同组合只允许一个在跑
  ON analysis_jobs(bundle_id, prompt_version, schema_version, model_name)
  WHERE status = 'processing';

-- 011 analyses 模型输出，只追加版本，不覆盖
CREATE TABLE analyses (
  id                  INTEGER PRIMARY KEY,                                                       -- 主键
  job_id              INTEGER NOT NULL REFERENCES analysis_jobs(id),                              -- 来源任务
  bundle_id           INTEGER NOT NULL REFERENCES signal_bundles(id),                             -- 输入包
  prompt_version      TEXT    NOT NULL,                                                           -- Prompt 版本
  schema_version      TEXT    NOT NULL,                                                           -- Schema 版本
  model_name          TEXT    NOT NULL,                                                           -- 模型名
  input_hash          TEXT    NOT NULL,                                                           -- 本次分析的输入哈希，与任务一致
  output_json         TEXT    NOT NULL,                                                           -- 模型原始输出，经 Schema 校验后落库
  analysis_confidence TEXT    CHECK (analysis_confidence IN ('low','medium','high')),              -- 模型自评置信度
  review_status       TEXT    NOT NULL CHECK (review_status IN ('verified','needs_review','rejected')), -- 回验结论
  review_reason       TEXT,                                                                       -- 回验失败原因
  created_at          TEXT    NOT NULL,                                                           -- 创建时间
  UNIQUE (bundle_id, prompt_version, schema_version, model_name, input_hash)                      -- 同输入同版本只有一版
);
CREATE TRIGGER trg_analyses_no_update BEFORE UPDATE OF output_json ON analyses
BEGIN SELECT RAISE(ABORT,'analyses.output_json is immutable'); END;  -- 历史分析不可改写

-- 012 evidence_items 通过回验的证据片段
CREATE TABLE evidence_items (
  id            INTEGER PRIMARY KEY,                                        -- 主键
  analysis_id   INTEGER NOT NULL REFERENCES analyses(id),                   -- 所属分析
  signal_id     INTEGER NOT NULL REFERENCES normalized_signals(id),         -- 证据所在信号
  field_path    TEXT    NOT NULL,                                           -- 证据在输出里的位置，如 facts[0]
  evidence_type TEXT    NOT NULL,                                           -- 证据类型：fact / buyer / spending 等
  quote         TEXT    NOT NULL,                                           -- 原文连续片段
  quote_offset  INTEGER,                                                    -- 片段在正文中的偏移，供界面跳转
  verified_at   TEXT    NOT NULL,                                           -- 回验通过时间
  UNIQUE (analysis_id, signal_id, field_path, quote)                        -- 同一条证据不重复写
);

-- 013 ai_usage 每次模型请求的用量与费用
CREATE TABLE ai_usage (
  id                INTEGER PRIMARY KEY,                                    -- 主键
  job_id            INTEGER REFERENCES analysis_jobs(id),                   -- 关联任务，失败请求也可为空
  model_name        TEXT    NOT NULL,                                       -- 模型名
  prompt_tokens     INTEGER NOT NULL DEFAULT 0,                             -- 输入 token
  completion_tokens INTEGER NOT NULL DEFAULT 0,                             -- 输出 token
  cached_tokens     INTEGER NOT NULL DEFAULT 0,                             -- 命中服务端缓存的 token
  cost_usd          REAL    NOT NULL DEFAULT 0,                             -- 本次费用（美元）
  cache_hit         INTEGER NOT NULL DEFAULT 0 CHECK (cache_hit IN (0,1)),  -- 是否命中本地分析缓存
  http_status       INTEGER,                                                -- HTTP 状态码
  latency_ms        INTEGER,                                                -- 耗时（毫秒）
  error_code        TEXT,                                                   -- 失败错误码
  created_at        TEXT    NOT NULL                                        -- 请求时间
);
CREATE INDEX idx_usage_created ON ai_usage(created_at);  -- 按天汇总成本

-- 视图：队列健康
CREATE VIEW v_queue_stats AS
SELECT status, COUNT(*) AS n, MIN(created_at) AS oldest_at
FROM analysis_jobs GROUP BY status;

-- 视图：每日成本
CREATE VIEW v_daily_cost AS
SELECT substr(created_at,1,10) AS day, COUNT(*) AS calls,
       SUM(cache_hit) AS hits, ROUND(SUM(cost_usd),4) AS cost_usd
FROM ai_usage GROUP BY day;
```

二期四张表在 M5 前执行：

```sql
-- 014 opportunities 机会档案：一条信号簇变成可跟踪的对象
CREATE TABLE opportunities (
  id                  INTEGER PRIMARY KEY,                                                                -- 主键
  opp_key             TEXT    NOT NULL UNIQUE,                                                            -- 机会指纹 sha256(归一化问题陈述)
  title               TEXT    NOT NULL,                                                                   -- 机会标题，一句话说清谁缺什么
  summary             TEXT    NOT NULL,                                                                   -- 摘要，含买家、缺口、可交付物
  problem_statement   TEXT,                                                                               -- 归一化后的问题陈述，参与指纹计算
  buyer_segments_json TEXT    NOT NULL DEFAULT '[]',                                                      -- 可能买家画像，如 ["中小物流","跨境卖家"]
  hypothesis          TEXT,                                                                               -- 可被推翻的商业假设
  opportunity_score   INTEGER CHECK (opportunity_score BETWEEN 0 AND 100),                                -- 四维总分，满分 100
  scored_dims         INTEGER CHECK (scored_dims BETWEEN 0 AND 4),                                        -- 4 项中有几项有依据
  score_version       TEXT,                                                                               -- 打分版本
  status              TEXT    NOT NULL CHECK (status IN                                                    -- 生命周期状态
                        ('candidate','researching','validation','pilot','active','paused','rejected','stale')),
  v_grade             TEXT    NOT NULL DEFAULT 'V0' CHECK (v_grade IN ('V0','V1','V2','V3','V4')),          -- 验证等级，由人工推进
  first_seen_at       TEXT    NOT NULL,                                                                   -- 首次出现时间
  last_evidence_at    TEXT,                                                                               -- 最近一条新证据时间
  created_at          TEXT    NOT NULL,                                                                   -- 创建时间
  updated_at          TEXT    NOT NULL                                                                    -- 更新时间
);

-- 015 opportunity_signals 机会与信号的多对多关系
CREATE TABLE opportunity_signals (
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),        -- 所属机会
  signal_id      INTEGER NOT NULL REFERENCES normalized_signals(id),    -- 支撑信号
  analysis_id    INTEGER REFERENCES analyses(id),                       -- 该信号进入机会时的分析
  PRIMARY KEY (opportunity_id, signal_id)                              -- 同机会同信号只一行
);

-- 016 opportunity_events 机会的推进流水，只追加
CREATE TABLE opportunity_events (
  id              INTEGER PRIMARY KEY,                                                             -- 主键
  opportunity_id  INTEGER NOT NULL REFERENCES opportunities(id),                                    -- 所属机会
  event_type      TEXT    NOT NULL CHECK (event_type IN                                            -- 事件类型
                    ('status_change','interview','quote','pilot','payment','note')),
  from_status     TEXT,                                                                             -- 变更前状态
  to_status       TEXT,                                                                             -- 变更后状态
  v_before        TEXT    CHECK (v_before IN ('V0','V1','V2','V3','V4')),                           -- 变更前验证等级
  v_after         TEXT    CHECK (v_after IN ('V0','V1','V2','V3','V4')),                            -- 变更后验证等级
  amount_value    REAL,                                                                             -- 金额，报价与付款必填
  amount_currency TEXT,                                                                             -- 币种，如 CNY
  payload_json    TEXT    NOT NULL DEFAULT '{}',                                                    -- 事件明细
  operator        TEXT    NOT NULL,                                                                 -- 操作者
  occurred_at     TEXT    NOT NULL,                                                                 -- 事件实际发生时间
  created_at      TEXT    NOT NULL                                                                  -- 记录写入时间
);
CREATE INDEX idx_events_opp ON opportunity_events(opportunity_id, occurred_at DESC);  -- 按机会看时间线

-- 017 user_feedback 人工纠错，作为规则与 Prompt 的校准输入
CREATE TABLE user_feedback (
  id          INTEGER PRIMARY KEY,                                                         -- 主键
  target_type TEXT    NOT NULL CHECK (target_type IN ('bundle','classification','opportunity_match')), -- 反馈对象类型
  target_id   TEXT    NOT NULL,                                                            -- 对象 ID
  label       TEXT    NOT NULL,                                                            -- 判定标签
  note        TEXT,                                                                        -- 备注
  created_at  TEXT    NOT NULL                                                             -- 创建时间
);
```

V 等级只存当前值，历史由 `opportunity_events` 的 `v_before`/`v_after` 还原；`to_status` 为 `pilot` 或 `payment` 的事件必须带 `amount_value`，否则 CLI 拒绝写入。

## 附录 D 配置与运行样例

`sources.yaml` 片段：

```yaml
- source_key: hn
  kind: api
  schedule: {kind: interval, minutes: 60}
  quota_limit: 500
  quota_window_sec: 3600
  allows_automation: true
  allows_llm: true
  config:
    queries:
      - '"looking for an alternative to"'
      - '"is there a tool that"'
      - '"would pay for"'
    tags: [comment, story]
    hits_per_page: 50

- source_key: appstore_cn
  kind: feed
  schedule: {kind: interval, minutes: 360}
  allows_automation: true
  allows_llm: true
  config: {country: cn, sortby: mostrecent}

- source_key: jd_csv
  kind: csv
  schedule: {kind: daily, at: "02:20", tz: Asia/Shanghai}
  allows_automation: false
  allows_llm: true
```

`rules/tags.yaml` 片段：

```yaml
- id: budget_amount_en
  lang: en
  pattern: '(budget|spend|pay)[^.]{0,40}([$€£]\s?\d[\d,.]*)'
  tag: budget_evidence
  value: true
- id: supplier_seek_zh
  lang: zh
  pattern: '(求推荐|谁能|有没有).{0,20}(外包|承接|服务商|供应商)'
  tag: supplier_seeking
  value: true
- id: would_pay_en
  lang: en
  pattern: '(would|happy to|willing to)\s+pay'
  tag: purchase_intent
  value: true
```

systemd unit：

```ini
[Unit]
Description=SIE worker
After=network-online.target

[Service]
Type=simple
User=sie
WorkingDirectory=/opt/sie
ExecStart=/opt/sie/.venv/bin/sie worker --poll 30
Restart=always
RestartSec=5
MemoryMax=1G
EnvironmentFile=/opt/sie/.env

[Install]
WantedBy=multi-user.target
```

> （注：部分内容由豆包 AI 生成）