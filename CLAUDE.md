# CLAUDE.md

本文件是 Claude Code 在 SIE（Signal Intelligence Engine）仓库中的实现指南。
产品设计见 `docs/SIE-方案设计.md`，面向使用者的操作说明见 `README.md`；修改行为时先对齐这两份文档。

## 项目定位

SIE 是一个 Python 3.12 的模块化单体 + SQLite（WAL）系统：定时采集公开信号，先做确定性的清洗、标签、过滤、分类和 E 等级推导，再把高价值信号打包交给 DeepSeek 做结构化分析，最后产出每条结论都能回溯到原文引用的机会候选和日报/周报。

- 入口：`sie` CLI（`src/sie/cli.py`）和常驻进程 `sie worker --poll 30`。
- 不使用 Web 框架；Datasette 只是可选的只读查看器，不是运行依赖。
- 当前运行依赖只有 `httpx`、`PyYAML`、`pydantic`；开发依赖只有 `pytest`。不要无必要新增依赖。
- 机会是待人工验证的假设：`V0` 到 `V4` 只能由人工验证事件推进，模型无权写等级或分数。

## 常用命令

```bash
make install      # 创建 .venv 并安装 editable 包与开发依赖
make test         # 全量 pytest
make lint         # compileall 检查 src 与 tests
make build        # compileall + 打印 sie 版本
make migrate      # 应用 SQL migration
make run          # 前台运行 worker（sie worker --poll 30）

.venv/bin/sie db migrate
.venv/bin/sie source add --file config/sources.yaml
.venv/bin/sie source update --file config/sources.yaml
.venv/bin/sie source list
.venv/bin/sie source test hn
.venv/bin/sie collect --source hn --limit 200
.venv/bin/sie import csv path/to/jobs.csv --source jd_csv
.venv/bin/sie process --limit 500
.venv/bin/sie build --window 14d --min-members 2
.venv/bin/sie analyze --limit 20
.venv/bin/sie report daily
.venv/bin/sie report weekly
.venv/bin/sie report source-quality
.venv/bin/sie opportunity list
.venv/bin/sie opportunity show <id>
.venv/bin/sie backup [--retain 14] [--verify backup/sie-YYYY-MM-DD.db]
.venv/bin/sie health --no-alert
.venv/bin/sie worker --poll 30
```

所有写命令支持 `--dry-run`。退出码：`0` 成功，`1` 业务错误，`2` 参数/配置错误。
提交前至少运行 `make lint` 和 `make test`；涉及规则或流水线改动时，还要检查集成基线测试。

## 数据流与模块

```text
sources
  └─ 采集/导入 → raw_signals → normalized_signals → processing_results
                                                   └─ signal_tags（10 个标签）
  └─ signal_bundles（single / cluster）→ analysis_jobs
       └─ AI Gateway → analyses → evidence_items
                        └─ 仅 verified 进入 opportunities → reports / CLI / Datasette
```

- `src/sie/config.py`：环境变量与 `.env` 加载、`Settings`、密钥不进 repr/公开字典。
- `src/sie/dataset.py`：`production` / `test` 数据集隔离和保留测试域名判断。
- `src/sie/db.py`：SQLite 连接 PRAGMA（WAL、foreign_keys、busy_timeout）与 `transaction()`。
- `src/sie/migrations.py`：按文件名执行 SQL migration，并校验已应用文件的 checksum。
- `src/sie/sources/`：采集适配器与编排。
  - `base.py`：`RawCandidate`、`FetchResult`、`FetchContext`。
  - `http.py`：`HttpClient` 统一处理请求预算、deadline、超时/网络错误。
  - `ingest.py`：`source_runs` 生命周期、配额、游标、原始信号入库、测试域名拦截。
  - `service.py`：来源校验/增改查、`resolve_adapter`、连通性 `test_source`。
  - `csv_import.py`：CSV 人工导入（使用 `kind='csv'` 来源，不走网络采集）。
  - 现有适配器：`hn.py`、`stackexchange.py`、`appstore.py`、`github.py`、`rss.py`。
- `src/sie/normalize.py`：把不同来源 payload 归一为公共字段，HTML 清洗、语言检测、内容 hash。
- `src/sie/process.py`：归一化、精确去重、标签、过滤、分类、E 等级，写入 `processing_results`/`signal_tags`。
- `src/sie/rules/`：确定性规则引擎。
  - `engine.py`：YAML 规则加载与编译，按语言过滤。
  - `tags.py`：固定的 10 个商业行为标签。
  - `filter.py`：标签门槛、来源级 override、噪声规则。
  - `egrade.py`：E0–E3 推导。
  - `classify.py`：多标签分类。
- `src/sie/routing.py`、`relations.py`、`similarity.py`：快速通道、精确/相似关系和聚合候选。
- `src/sie/bundling.py`、`scoring.py`：单条/簇出包、优先级、展示分、任务预算保护。
- `src/sie/analysis/`：Prompt、输出 schema、硬规则、证据回验、队列执行器。
- `src/sie/gateway/`：系统唯一的模型调用边界；DeepSeek 兼容接口、缓存、预算闸门、费用统计。
- `src/sie/opportunities/`：机会档案、分析匹配、四维评分和人工事件。
- `src/sie/reporting/`：日报、周报、来源质量、健康检查、Telegram 告警、SQLite 备份。
- `src/sie/scheduler.py`、`worker.py`：到期来源、内部定时任务、分析队列、健康检查的单进程循环。
- `src/sie/repositories/`：按表拆分的 SQL 访问层；业务逻辑不要直接堆积 SQL。
- `src/sie/cli_commands/`：每个 CLI 子命令的薄适配层。

## 数据库与不变量

- 当前开发基线只有一份 `migrations/001_schema_core.sql`，包含 17 张业务表、内部调度表 `worker_tasks` 及初始调度配置。需要结构变更时直接更新该基线（开发阶段）并同步测试 `tests/unit/test_db_invariants.py`、`tests/unit/test_migrations.py`；不要保留历史数据兼容分支。
- `sources.route`（`demand`/`content`，默认 `demand`）与 `sources.content_daily_job_limit` 是正式列，不要再塞进 `config_json`。`signal_bundles.status` 与 `analysis_jobs.status` 的 CHECK 约束原生支持 `backlog`。
- 当前 schema 的硬约束：
  - `sources.kind` 只能是 `api`、`feed`、`csv`。RSS 来源使用 `kind: feed`（或 `source_key` 以 `_rss` 结尾），不要凭空写 `html`/`rss` 而不加迁移。
  - `signal_tags.tag` 被 CHECK 限制为 10 个标签：`pain_signal`、`spending_signal`、`purchase_intent`、`supplier_seeking`、`budget_evidence`、`workaround_signal`、`recurring_signal`、`buyer_identifiable`、`urgency_signal`、`alternative_signal`。新关键词规则必须落到现有标签上，不能直接发明新标签。
  - `processing_results.e_grade` 只能是 `E0`–`E3`；`analyses.review_status` 只能是 `verified`、`needs_review`、`rejected`。
- `raw_signals` 有禁止 UPDATE/DELETE 的触发器；`bundle_members` 不可更新；`analyses.output_json` 不可更新。保持 append-only 追溯语义，不要用改历史行来“修正”结果。
- 时间统一存 UTC ISO8601 字符串；展示/报告按 `SIE_DISPLAY_TZ`（默认 `Asia/Shanghai`）换算。
- 字段命名沿用 `create_time` / `update_time` / `processed_at` / `finished_at` 等项目现有风格。

## 规则与 E 等级

- 标签、过滤、分类和快速通道的配置都在 `rules/`，版本号写在 YAML 顶部。
- 当前版本：`tags-v6`、`filters-v9`、`cls-v1`、`routing-v1`。修改规则必须同步提升对应版本号，并更新测试中的版本断言；规则版本参与 `processing_results` 唯一键，升级后旧信号会被重新处理并新增一行结果。
- `filters.yaml` 默认要求至少 2 个有效标签；`pain_signal` 必须搭配买家/花费/购买/重复/变通等标签；`hn` 和 `stackexchange` 的 `tag_gate` 为 0。
- 过滤边界按来源 `route` 区分：`demand` 源完整保留 `weak_commercial_signal` 商业强度门槛，语义不变；`content` 源不套商业强度过滤，只保留安全/质量类拦截（空正文、过短、纯噪声、标题合集/广告、纯链接、垃圾推广）与精确去重，被 `weak_commercial_signal` 拦下的内容信号按 `accepted` + `E0` 入库（`e_grade_reason=content_route_no_commercial_gate`）。
- `filters.yaml` 的 `source_overrides` 支持按来源覆盖 `min_true_tags`、`min_body_length`、`require_all` 以及 `require_combo_override`。当前 `kr36_rss` 按资讯源处理（命中任意 1 个有效商业标签即可），但默认关闭；`appstore_cn` 为商家侧评论，最短 15 字、1 个有效标签即可放行，并放宽 `pain_signal` 的 combo 限制。`cebpub` 未接入，不要保留死配置。
- 规则可用 `exclude` 正则做同句排除：匹配命中后若所在句子也命中 `exclude`，该规则不生效并继续尝试后续规则/匹配。`budget_*` 规则用它在出现融资/轮次/估值等词时跳过，避免融资新闻被判为预算证据。
- 过滤规则支持 `field: title` 按标题匹配；当前 `digest_article` 与 `advert_content` 分别拦截合集/早报和招募/大会类内容，并记录独立 reason。
- 标签规则包含中文商家评论词表：`complaint_zh`（痛点/闪退/退款/客服等 → `pain_signal`）和 `wish_zh`（希望能/增加功能/导出/批量等 → `workaround_signal`），不新增 tag 名称。
- E 等级只由 `rules/egrade.py` 根据标签推导：`budget_evidence` 或 `supplier_seeking` → E3；`spending_signal` 或 `workaround_signal` → E2；`pain_signal` → E1；否则 E0。决定等级的高等级标签为 `unknown` 时落 `needs_review`。模型输出中禁止出现 `evidence_grade`、`opportunity_score`、`validation_grade`。
- 中文规则包含 `budget_amount_zh`（预算/采购/中标/合同/成交/经费/补贴/专项资金须在金额前 12 字内）和 `tender_notice_zh`（招标公告/采购公告/招标人/采购人等），均落在现有可用标签下。RSS 适配器同时支持 RSS 2.0 与 Atom（`{http://www.w3.org/2005/Atom}feed`），36氪抓取间隔为 240 分钟。

## 来源与数据集隔离

- 来源定义在 `config/sources.yaml`。当前启用：需求源 `hn`、`stackexchange`、`appstore_cn`（中国区商家侧 1–3 星评论），内容源 `lenny_rss`、`woshipm_rss`、`latent_space_rss`、`simon_willison_rss`、`pragmatic_engineer_rss`；`jd_csv`（缺少生产 CSV 时保持关闭）、`saastr_rss`、`kr36_rss` 与 `github` 默认关闭。来源的 `route: demand|content` 存于 `sources.route` 列，content 源在配置中设置单源每日突发上限（Simon 10、Latent 8、Pragmatic 8、Woshipm 5、Lenny 4，合计大于全局 15 留余量；NULL 仅表示回退到全局上限）；build 对 content 单条包按来源轮转、每轮每源最多 1 条，单源上限仍是硬顶，避免突发源按优先级挤占其他源并保证长文源有轮次；纯 content 包不创建机会，分析标记 `review_reason='explainer'`，并随日报写入 `report_explainer-YYYYMMDD.md`。
- 新增来源适配器时实现 `fetch(ctx) -> FetchResult` 和 `probe(ctx)`，必须使用 `ctx.http`（走统一预算和 deadline），用 `ctx.limit` 截断候选，捕获 `RequestLimitError`/`DeadlineExceeded`/`AdapterError` 并设置 `partial_reason`。然后在 `sources/service.py::resolve_adapter` 注册分支。
- 适配器产生的 `RawCandidate.payload` 应能被 `normalize.py` 的通用字段（`external_id`、`title`、`body`、`source_url`、`published_at`、`metadata` 等）正确消费；`url` 用于原始追溯。
- `sources.kind == 'csv'` 是人工来源，调度器会自动跳过，只能用 `sie import csv` 导入。启用来源必须有 `terms_url` 和 `verified_at`。
- `SIE_DATASET` 默认 `production`：
  - production：`data/sie.db`、`backup/`，拒绝导入/采集 RFC 2606 保留测试域名（`*.example`、`example.com|net|org`、`*.test`、`*.invalid`、`*.localhost`、`localhost`、`127.0.0.1` 等）。
  - test：独立 `data/test/sie.db`、`backup/test/`、`data/test/reports/`，允许 fixtures；若配置成生产路径会直接报 `ConfigError`。
- 测试数据绝不能进生产库；用 `tests/fixtures/` 时必须显式 `SIE_DATASET=test`。CSV 和采集都被拦截时，统计字段是 `test_data_blocked`。
- 不要把 `tests/fixtures/pipeline_300/` 的 `jobs.example` 数据导入生产库。
- `cebpub` 招标站没有接入：其 `robots.txt` 禁止抓取且接口有阿里云 WAF/JS 加密；在没有授权数据源前不要硬写爬虫。

## AI 分析与机会

- 所有模型调用只经过 `src/sie/gateway/client.py::AiGateway`；不要在别处直接调用 DeepSeek。
- 默认模型 `deepseek-chat`，`temperature=0`，要求 JSON。调用前查本地缓存：key 由 `input_hash + prompt_version + schema_version + model_name + task_type` 构成；命中缓存仍写 `ai_usage`（`cache_hit=1`，费用 0）。
- 预算闸门（`gateway/budget.py`）：默认日调用上限 45、月费用上限 `$3`、单次输入估算上限 30k token；按 `SIE_DISPLAY_TZ` 计算日/月窗口。预算不足时任务退回 pending 并停止当轮消费，不换模型。`build_bundles` 对 content 路由单条包另设每日全局上限 `SIE_CONTENT_DAILY_JOB_LIMIT`（默认 15），在 `sources.content_daily_job_limit` 列设置单源每日突发上限（build 选包和 runner claim 两处同时生效），选包按来源轮转而非全局 priority 抢占，避免大 RSS feed 一次灌满模型队列或挤掉慢更/长文源；Prompt 的单条正文超过 12000 字符截断，防止长文超过输入预算阻塞队列；模型返回 `finish_reason=length` 的截断输出不再重试。
- HTTP 429/5xx/网络超时重试最多 3 次（间隔 2/4/8 秒）；其余 4xx 不重试。失败请求也写 `ai_usage`。
- 分析输入是 `build_bundle_payload()` 生成的 bundle JSON；Prompt 默认 `prompts/analysis_v2.txt`（v2 增加输出简洁预算与各字段长度/数量上限，避免单篇长文 JSON 超过 3000 token 被截断；模板必须与任务 `prompt_version` 精确匹配，缺文件直接报错，不回退旧模板），输出必须满足 `analysis/schema.py` 的 `AnalysisOutput`。
- 结果必须通过三层检查：硬规则（无禁止字段、推断中无金额、作者不足不能 high confidence）、pydantic schema、六项证据回验（signal 属于 bundle、quote 经空白与标点归一化后是原文连续子串、长度 10–200、type 与 field_path 匹配、语言匹配等）。
- 校验失败会按 `SIE_MAX_ATTEMPTS` 重试并退避；最终失败写 `needs_review`，不会写 `evidence_items`，也不会进入机会。content 路由单条包的校验失败不重试，首次失败直接落 `needs_review`，避免长文截断连续付费。
- 只有 `review_status='verified'` 且 bundle 含 `route=demand` 成员的分析能通过 `opportunities/service.py` 创建/匹配机会；纯 content 包标记 explainer；人工验证事件才能推进 V 等级（quote/pilot/payment 必须带金额）。
- 单条包规则：`route=content` 的信号不受 E 等级限制，单条即可出包（参与簇聚合时仍按原簇逻辑优先聚合）；`route=demand` 保持 E3 直接可出单条包、E2 必须命中 `purchase_intent`/`spending_signal`/`budget_evidence`/`supplier_seeking` 之一；其余信号进入簇聚合或等待。簇成员变化时，活跃旧簇只要与候选簇共享成员就会被 `superseded`；新增成员少于 3 个时新增 `incremental` 任务且 Prompt 的 Bundle 只包含新增成员（复用上一版 verified 分析作上下文），避免旧成员被反复付费分析；候选簇仅是单一旧簇子集时不重复建包。`claim_job()` 只领取 `signal_bundles.status='active'` 的任务，已 `superseded` 包的遗留 pending/failed/过期任务不会被取走分析（不修改历史任务状态）。`source_id → route` 在每次 `build_bundles` 中一次性从 `sources.route` 列读取。单次 build 新建任务超过 `SIE_MAX_JOBS_PER_BUILD`（默认 120）时，低优先级包置 `backlog`，不进入 pending。
- 不要在日志里输出原文正文、引用、prompt、token 或 API key；`logging.py` 会过滤敏感字段并做错误文本脱敏。

## Worker 与本地服务

`run_worker` 每个 poll 周期依次执行：到期来源采集 → 到期内部任务 → 分析队列（默认每轮最多 5 个任务）→ 健康检查。

默认内部任务（时区 `Asia/Shanghai`）：

- `pipeline`：每 120 分钟，处理最多 2000 条信号并构建 14 天窗口包（`min_members=2`）。
- `pipeline_full`：每天 02:20，30 天窗口重建。
- `backup`：每天 03:10，SQLite 在线备份保留 14 份。
- `report_daily`：每天 07:10，写 `data/reports/report_daily-YYYYMMDD.md`，配置 Telegram 时发摘要。
- `report_weekly`：每周一 08:10（`schedule_json` 为 `{"kind":"weekly","weekday":1,...}`）生成周报。

报告文件写入数据库同级的 `reports/` 目录（生产即 `data/reports/`）。Telegram 推送要求 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID` 同时配置；健康检查告警也走 Telegram。

本地常驻运行示例：

```bash
nohup .venv/bin/sie worker --poll 30 >> data/sie-worker.log 2>&1 &
echo $! > data/sie-worker.pid
kill $(cat data/sie-worker.pid)
```

Datasette 是独立的只读查看进程，常见启动方式：

```bash
/opt/datasette-venv/bin/datasette data/sie.db \
  --host 10.1.0.3 --port 8080 --setting sql_time_limit_ms 8000 --setting default_page_size 50 \
  --plugins-dir deploy/datasette_plugins
```

`deploy/datasette_plugins/sie_beijing_time.py` 通过 `render_cell` 钩子把 HTML 页面里的 UTC ISO 时间显示为北京时间（悬停显示原始 UTC），不影响数据库存储与 JSON/CSV 导出。

更换/重建 `data/sie.db` 后，除了重启 worker，也必须重启 Datasette，否则旧进程可能继续持有已删除旧文件的句柄，网页显示陈旧数据。不要把数据库和原始帖子暴露到不可信网络。

## 测试约定

- 测试不访问真实网络、不依赖真实模型：使用临时 SQLite、`httpx.MockTransport`、`FixedClock` 和 fake Gateway。
- `tests/unit/` 覆盖配置、迁移、数据库不变量、适配器、归一化/规则、打包评分、分析回验、机会、报告、调度和 worker；`tests/acceptance/` 覆盖关键验收路径；`tests/integration/test_pipeline_300.py` 用固定 300 条 fixtures 跑完整流水线并对比 `tests/fixtures/pipeline_300/baseline.json`。
- 改动规则、打包、分析或 fixture 行为时，先确认基线差异是否预期；不要为了让测试通过而随意改基线或断言。
- 新增采集适配器/规则/配置时补对应单元测试，并测试失败路径（HTTP 错误、非法 XML、空数据、保留测试域名等）。
- 新增依赖需同步 `pyproject.toml` 并重新 `make install`；优先使用标准库和已有依赖。

## 部署与安全

- `compose.yaml`、`Dockerfile`、`docker/entrypoint.sh`：容器默认以 `worker --poll 30` 运行，挂载 `/data` 和 `/backup`，入口在非 dry-run 的数据库命令前自动执行 `sie db migrate`；设置 `SIE_AUTO_MIGRATE=0` 可关闭。
- `deploy/sie-worker.service` 是 systemd 示例；真实部署按环境调整路径、用户和 EnvironmentFile。
- 不要提交 `.env`、真实密钥、`data/`、`backup/`、本地数据库、日志或生成报告；`.gitignore` 已排除这些路径。
- 日志保持结构化 JSON；异常文本通过 `sanitize_error`，不要拼接密钥或正文。
- 提交信息沿用 Conventional Commits（如 `feat:`、`fix:`、`docs:`、`build:`），只暂存本次任务相关文件，避免提交运行产物和本地数据。
