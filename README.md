# Signal Intelligence Engine（SIE）

SIE 是一个「公开信号 → 可追溯商机线索」的半自动情报系统。

它会定时采集 Hacker News、Stack Exchange、App Store 评论和人工导入的招聘 JD，先做确定性清洗与打标，再把高价值信号打包交给 DeepSeek 分析，最后产出**每条结论都能回溯到原文引用**的机会候选和日报/周报。

注意：SIE 产出的是**待人工验证的机会假设**，不是自动确认的销售线索。所有机会初始都是 `V0 / candidate`，需要你通过访谈、报价、试点、付款等人工事件逐步推进。

---

## 一、系统每天在做什么

```text
公开来源
  │  采集 / CSV 导入
  ▼
raw_signals → normalized_signals → processing_results
  │                                    │
  │                                    ├─ 过滤、分类
  │                                    ├─ E0–E3 证据等级（程序规则）
  │                                    └─ 10 个商业行为标签
  │
  ▼
signal_bundles（单条高价值信号 或 相似信号簇）
  │
  ▼
analysis_jobs → AI Gateway（单一入口）→ analyses + evidence_items
  │                                         │
  │                                         ├─ Schema 校验
  │                                         └─ 引用回验：必须能在原文中找到连续原句
  ▼
opportunities（机会档案）→ 日报 / 周报 / CLI / Datasette
```

### 核心等级说明

**E 等级：程序按标签推导，模型不能修改**

| 等级 | 含义 | 触发条件 |
|---|---|---|
| E3 | 强商业证据 | 命中预算证据或寻供应商 |
| E2 | 有花费或替代方案 | 命中花费信号或 workaround，且不是 E3 |
| E1 | 有痛点 | 命中 pain 信号，且不是 E2/E3 |
| E0 | 普通信号 | 未命中升级标签 |

**V 等级：只能由人工验证事件推进**

| 等级 | 含义 | 记录命令 |
|---|---|---|
| V0 | 候选假设，尚未验证 | 系统自动创建 |
| V1 | 已访谈 | `--type interview` |
| V2 | 已拿到报价 | `--type quote --amount ...` |
| V3 | 已试点 | `--type pilot --amount ...` |
| V4 | 已付款 | `--type payment --amount ...` |

---

## 二、5 分钟上手

### 1. 安装

要求 Python 3.12。

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
```

编辑 `.env`，至少填写：

```dotenv
DEEPSEEK_API_KEY=你的_key
```

不填 key 也可以采集、处理和生成报告，只是不会进行模型分析。

### 2. 初始化数据库和来源

```bash
.venv/bin/sie db migrate
.venv/bin/sie source add --file config/sources.yaml
```

查看来源是否添加成功：

```bash
.venv/bin/sie source list
```

### 3. 先手动跑一遍完整流程（可选）

```bash
.venv/bin/sie collect --source hn --limit 200
.venv/bin/sie collect --source stackexchange --limit 200
.venv/bin/sie process --limit 500
.venv/bin/sie build --window 14d --min-members 2
.venv/bin/sie analyze --limit 20
```

如果使用人工 JD CSV：

```bash
.venv/bin/sie import csv path/to/jobs.csv --source jd_csv
```

> 不要把 `tests/fixtures/` 里的测试数据导入生产库。测试/演示数据请使用下面的 `SIE_DATASET=test` 独立数据库。

### 4. 启动常驻 worker（推荐）

worker 会自动执行：到期来源采集、定时处理/打包、分析队列消费、日报/周报、备份和健康检查。

```bash
nohup .venv/bin/sie worker --poll 30 >> data/sie-worker.log 2>&1 &
echo $! > data/sie-worker.pid
```

停止：

```bash
kill $(cat data/sie-worker.pid)
```

前台运行（适合调试）：

```bash
make run
# 等价于
.venv/bin/sie worker --poll 30
```

### 5. 看结果

```bash
# 今日概览 + 今日机会 Top 3
.venv/bin/sie report daily

# 本周候选机会（最多 8 条，带证据原文和验证建议）
.venv/bin/sie report weekly

# 来源质量表
.venv/bin/sie report source-quality

# 机会列表和详情
.venv/bin/sie opportunity list
.venv/bin/sie opportunity show 1
```

worker 自动生成的报告文件在：

```text
data/reports/report_daily-YYYYMMDD.md
data/reports/report_weekly-YYYYMMDD.md
```

---

## 三、你平时应该怎么用

### 每天

1. 打开或运行 `sie report daily`，看：
   - 今天采集、处理、分析数量
   - 待分析任务数
   - 模型调用次数和费用
   - 「今日机会 Top 3」
   - 健康状态
2. 打开 `sie report weekly`，重点看通过回验的候选机会（最多 8 条）：
   - 标题、摘要、展示分、机会分
   - 买家线索
   - 事实与引用（点击原文链接核对）
   - 未知项
   - 建议验证动作
3. 选取 1–3 个值得跟进的机会，先打开原文确认证据，再执行下一步人工验证。

### 每周

1. 生成或查看周报。
2. 检查来源质量：哪些来源 E1+、E2+ 占比高，哪些来源噪声大。
3. 对分析包做反馈（可选）：

```bash
.venv/bin/sie bundle feedback --bundle-id 1 --label good --note "有用"
.venv/bin/sie bundle merge --into 1 --from 2
.venv/bin/sie bundle split --bundle-id 1 --signal-id 12
```

### 有真实进展时，记录事件推进机会

```bash
# 已访谈，推进到 V1
.venv/bin/sie opportunity event add --opportunity-id 1 --type interview --note "聊了 30 分钟，确认有预算"

# 已拿到报价，推进到 V2（quote/pilot/payment 必须带金额）
.venv/bin/sie opportunity event add --opportunity-id 1 --type quote --amount 3000 --currency USD --note "对方询价"

# 已试点，推进到 V3
.venv/bin/sie opportunity event add --opportunity-id 1 --type pilot --amount 5000 --currency USD

# 已付款，推进到 V4
.venv/bin/sie opportunity event add --opportunity-id 1 --type payment --amount 12000 --currency USD

# 手动改状态
.venv/bin/sie opportunity event add --opportunity-id 1 --type status_change --to-status researching
```

可用状态：`candidate`、`researching`、`validation`、`pilot`、`active`、`paused`、`rejected`、`stale`。

---

## 四、worker 自动任务时间表

默认时区为 `Asia/Shanghai`：

| 任务 | 频率 | 内容 |
|---|---|---|
| 来源采集 | 按来源配置，HN/SE 默认每小时 | 到期的来源自动采集 |
| `pipeline` | 每 120 分钟 | 处理最多 2000 条信号，构建 14 天窗口分析包 |
| `pipeline_full` | 每天 02:20 | 30 天窗口全量重建分析包 |
| `backup` | 每天 03:10 | SQLite 备份，默认保留 14 份 |
| `report_daily` | 每天 07:10 | 写入日报文件，配置 Telegram 时发送 15 行摘要 |
| `report_weekly` | 每周一 08:10 | 生成周报 |

采集/处理/打包/分析都受预算和上限保护：

- 日模型调用上限：`SIE_DAILY_CALL_LIMIT`，默认 `45`
- 月模型费用上限：`SIE_MONTHLY_USD_LIMIT`，默认 `$3`
- 单次 build 新建任务上限：`SIE_MAX_JOBS_PER_BUILD`，默认 `120`
- 超出 build 上限的包会标记为 `backlog`，不会进入 `pending`

---

## 五、来源管理

来源配置在 `config/sources.yaml`，当前包含：

- `hn`：Hacker News（启用，短语查询）
- `stackexchange`：Stack Exchange / Stack Overflow（启用）
- `kr36_rss`：36氪 RSS 资讯（默认关闭，通用 RSS 适配器）
- `appstore_cn`：中国区 App Store 商家侧评论（启用，1–3 星差评）
- `jd_csv`：人工导入招聘 JD CSV（默认关闭；当前无生产 CSV，导入后再 `source enable`）
- `github`：GitHub Issues（默认关闭，需要 `GITHUB_TOKEN`）
- `lenny_rss`、`woshipm_rss`、`latent_space_rss`、`simon_willison_rss`、`pragmatic_engineer_rss`：内容模式 RSS 资讯源（启用）
- `saastr_rss`（403 封禁）、`kr36_rss`（feed 缺 pubDate）：内容模式 RSS 资讯源（默认关闭）
- 每个来源通过 `sources.route`（`demand`/`content`）标记：纯 `content` 包只保存分析并标记为 explainer，不创建机会；含任一 `demand` 成员的包正常创建机会。explainer 摘要随 `report_daily` 写入 `reports/report_explainer-YYYYMMDD.md`，也可用 `sie report explainer` 查看。
- `route=content` 来源不走商业强度过滤（`weak_commercial_signal` 只作用于 `demand` 源）；content 仍保留空正文/过短/纯噪声/标题广告/纯链接/垃圾推广等安全质量拦截与精确去重，被商业门槛挡下的 content 信号按 `accepted` + `E0` 入库。
- content 来源的 `sources.content_daily_job_limit` 是单源每日突发上限：`simon_willison_rss` 10、`latent_space_rss` 8、`pragmatic_engineer_rss` 8、`woshipm_rss` 5、`lenny_rss` 4，合计大于全局 `SIE_CONTENT_DAILY_JOB_LIMIT=15`，留出余量。build 选包按来源轮转（每轮每源最多 1 条），单源上限仍是硬顶，因此单个源爆发不会按优先级挤占其他源；Simon 可在其他源空闲时吃余量，Latent 长文每轮都有固定轮次。正文超过 12000 字符时 Prompt 只保留前 12000 字符，避免长文触发 30k 输入预算阻塞队列。
- 首次接入某个 content 源留下存量时，可一次性清库存：临时调高全局与单源上限，执行 `sie build` 和 `sie analyze`，再用 `sie source update --file config/sources.yaml` 恢复每日上限；常规日更按每日预算轮转消化。`sie source list` 会展示 route 与单源上限。

常用命令：

```bash
.venv/bin/sie source list
.venv/bin/sie source add --file config/sources.yaml
.venv/bin/sie source update --file config/sources.yaml
.venv/bin/sie source update --key hn --config '{"queries":["\"looking for an alternative to\""]}'
.venv/bin/sie source enable hn
.venv/bin/sie source disable hn
.venv/bin/sie source test hn
```

修改来源配置不会丢失已有启用状态和运行时间字段。

### 测试数据与真实数据隔离

SIE 通过 `SIE_DATASET` 将测试数据和真实数据完全分库，避免示例数据进入生产报告和模型分析：

| 模式 | `SIE_DATASET` | 默认数据库 | 默认备份 | 测试域名 |
|---|---|---|---|---|
| 生产（默认） | `production` | `data/sie.db` | `backup/` | 拒绝导入 |
| 测试/演示 | `test` | `data/test/sie.db` | `backup/test/` | 允许导入 |

- 生产模式会拒绝保留测试域名（RFC 2606）：`*.example`、`example.com`、`example.net`、`example.org`、`*.test`、`*.invalid`、`*.localhost`、`localhost`、`127.0.0.1`。
- 测试模式使用独立数据库和报告目录（`data/test/reports/`），不会影响生产库。
- 测试模式不允许复用生产数据库路径或备份路径，配置冲突会直接报错。

使用测试库导入夹具：

```bash
# 使用 tests/fixtures 时请显式切换到 test 数据集
SIE_DATASET=test .venv/bin/sie db migrate
SIE_DATASET=test .venv/bin/sie source add --file config/sources.yaml
SIE_DATASET=test .venv/bin/sie import csv tests/fixtures/pipeline_300/jd.csv --source jd_csv
SIE_DATASET=test .venv/bin/sie report daily
```

生产环境下导入 CSV 时，如果文件里包含测试域名，该行会被拒绝并记入错误统计（`test_data_blocked`），不会入库。

---

## 六、常用命令速查

| 目的 | 命令 |
|---|---|
| 应用数据库迁移 | `sie db migrate` |
| 添加来源 | `sie source add --file config/sources.yaml` |
| 更新来源 | `sie source update --file config/sources.yaml` |
| 查看来源 | `sie source list` |
| 采集单个来源 | `sie collect --source hn --limit 200` |
| 导入 CSV | `sie import csv data/jd.csv --source jd_csv` |
| 清洗、打标、过滤 | `sie process --limit 500` |
| 生成分析包和任务 | `sie build --window 14d --min-members 2` |
| 消费分析队列 | `sie analyze --limit 20` |
| 查看机会列表 | `sie opportunity list` |
| 查看机会详情 | `sie opportunity show <id>` |
| 记录验证事件 | `sie opportunity event add ...` |
| 每日报告 | `sie report daily` |
| 每周报告 | `sie report weekly [--week 2026-W51]` |
| 来源质量报告 | `sie report source-quality` |
| 健康检查 | `sie health --no-alert` |
| 创建/校验备份 | `sie backup [--retain 14] [--verify backup/sie-2026-12-17.db]` |
| 运行常驻 worker | `sie worker --poll 30` |

所有写命令都支持 `--dry-run`。退出码：`0` 成功，`1` 业务失败，`2` 参数或配置错误。

---

## 七、环境变量

配置文件默认读取项目根目录的 `.env`，也可以通过 `SIE_ENV_FILE` 指定。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SIE_DATASET` | `production` | 数据集模式：`production` 真实数据，`test` 独立测试库 |
| `SIE_DB_PATH` | `data/sie.db`（test 模式为 `data/test/sie.db`） | SQLite 数据库路径 |
| `SIE_BACKUP_DIR` | `backup`（test 模式为 `backup/test`） | 备份目录 |
| `SIE_RULES_DIR` | `rules` | 规则目录 |
| `SIE_CONFIG_DIR` | `config` | 来源配置目录 |
| `SIE_PROMPTS_DIR` | `prompts` | Prompt 目录 |
| `SIE_PROMPT_VERSION` | `v2` | Prompt 模板版本，对应 `analysis_<version>.txt`，缺文件直接报错 |
| `SIE_DISPLAY_TZ` | `Asia/Shanghai` | 展示和报告时区 |
| `SIE_OPERATOR` | `owner` | 人工事件操作者标识 |
| `DEEPSEEK_API_KEY` | 无 | AI Gateway 使用的模型密钥 |
| `SIE_MODEL_NAME` | `deepseek-chat` | 模型名 |
| `SIE_MODEL_BASE_URL` | `https://api.deepseek.com` | 模型接口地址 |
| `SIE_INPUT_PRICE_PER_MTOK` | `0.30` | 输入单价（美元/百万 token） |
| `SIE_OUTPUT_PRICE_PER_MTOK` | `1.20` | 输出单价（美元/百万 token） |
| `SIE_DAILY_CALL_LIMIT` | `45` | 每日模型调用上限 |
| `SIE_MONTHLY_USD_LIMIT` | `3.0` | 每月模型费用上限 |
| `SIE_CONTENT_DAILY_JOB_LIMIT` | `15` | 每日 content 路由单条分析包全局上限（按优先级取前 N，0 为关闭 content 单条分析）；单源上限由 `sources.content_daily_job_limit` 控制 |
| `SIE_MAX_INPUT_TOKENS` | `30000` | 单次输入 token 上限 |
| `SIE_MAX_OUTPUT_TOKENS` | `3000` | 单次输出 token 上限 |
| `SIE_MAX_JOBS_PER_BUILD` | `120` | 单次 build 最大新建任务数 |
| `SIE_WORKER_ANALYSIS_BATCH` | `5` | worker 每轮最多分析任务数 |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | 无 | 可选 Telegram 告警与报告摘要 |
| `GITHUB_TOKEN` | 无 | 可选 GitHub 只读 PAT |

不要把真实 `.env` 提交到 Git。

---

## 八、目录结构

```text
config/        来源配置（sources.yaml）
rules/         确定性规则：过滤、打标、分类、快速通道
prompts/       模型分析 Prompt
migrations/    数据库迁移（当前开发基线 001_schema_core.sql）
src/sie/       核心代码
tests/         单元测试、集成测试、验收测试
docs/          方案设计与实施计划
data/          默认数据库、worker 日志和生成的报告；data/test/ 为隔离的测试数据库
deploy/        systemd 服务示例
docker/        容器入口脚本
```

数据库包含 17 张业务表和内部调度表 `worker_tasks`。所有 `created_at` / `updated_at` 风格字段统一命名为 `create_time` / `update_time`。

---

## 九、部署、Docker 与 Datasette

### systemd

仓库提供 `deploy/sie-worker.service` 示例。生产环境按需修改路径、用户和环境文件后安装。

### Docker / Compose

```bash
cp .env.example .env
docker compose pull && docker compose up -d
# 或本地构建
docker compose build && docker compose up -d
```

容器以 `sie worker --poll 30` 运行，数据卷：

- `sie-data` → `/data`（SQLite 数据库）
- `sie-backup` → `/backup`（备份）

在容器内执行单次命令示例：

```bash
docker run --rm --env-file .env \
  -e SIE_DB_PATH=/data/sie.db -e SIE_BACKUP_DIR=/backup \
  -v sie-data:/data -v sie-backup:/backup \
  signal-intelligence:dev report weekly
```

设置 `SIE_AUTO_MIGRATE=0` 可跳过容器启动时的自动迁移。

### Datasette（可选只读浏览器）

Datasette 是独立可选工具，不是运行依赖。建议使用单独虚拟环境：

```bash
python3 -m venv /opt/datasette-venv
/opt/datasette-venv/bin/pip install datasette
/opt/datasette-venv/bin/datasette data/sie.db \
  --host 0.0.0.0 --port 8080 --setting sql_time_limit_ms 8000 \
  --plugins-dir deploy/datasette_plugins
```

`deploy/datasette_plugins/sie_beijing_time.py` 将页面中的 UTC 时间按北京时间显示（保留原始 UTC 作为悬停提示），数据库内仍保存 UTC，JSON/CSV 导出不受影响。

数据库包含原始帖子和作者名，只应在可信网络暴露；对公网开放前请加认证或反向代理。

---

## 十、开发、测试与 CI

```bash
make install      # 创建 .venv 并安装可编辑包与开发依赖
make test         # 运行全部 pytest
make lint         # 编译检查 src 与 tests
make build        # 编译并打印 CLI 版本
make migrate      # 应用数据库迁移
make run          # 前台运行 worker
```

CI（`.github/workflows/ci.yml`）在 push / PR / tag 时运行源码编译、pytest、Docker 构建和镜像冒烟测试；推送 `v*` tag 时发布 `ghcr.io/ayxworxfr/signal-intelligence:<tag>` 与 `:latest`。

测试使用临时 SQLite、`httpx.MockTransport`、确定性 fake Gateway 和固定时钟，不访问真实网络。

---

## 十一、常见问题

**为什么日报/周报里没有机会？**

- 检查是否有待分析任务：`sie report daily` 中的「待分析任务」
- 检查模型 key 是否配置
- 只有通过回验的 `verified` 分析才会进入机会和周报；`needs_review` 不会进入
- 新采集的信号需要经过 `process → build → analyze` 才会产生机会

**为什么单条包变少了？**

`route=demand` 来源的单条包只接受 E3 信号，或命中商业强标签（购买意向、花费、预算、寻供应商）的 E2 信号；`route=content` 来源不受 E 等级限制，单条即可出包（若与其他信号形成簇，仍按原簇逻辑处理）。其他信号进入簇分析或暂时不打包。

**为什么 build 后很多包变成 backlog？**

单次 build 新建任务超过 `SIE_MAX_JOBS_PER_BUILD`（默认 120）时，优先保留 `priority_key` 最高的任务，其余标记为 `backlog`。可以调大环境变量，或等待下一轮。

**我不想让测试数据影响真实报告怎么办？**

- 默认使用 `SIE_DATASET=production`，测试域名（如 `jobs.example`）会被拒绝导入。
- 需要用 fixtures 做演示或测试时，使用 `SIE_DATASET=test`，它会自动使用 `data/test/sie.db` 和 `data/test/reports/`。
- 如果历史数据库已经混入测试数据，请用测试库重新导入验证流程，或从干净备份恢复生产库。

**为什么日志里看不到正文？**

日志只记录结构化事件和计数，不记录原始正文、引用、token 或 API key。

**模型费用如何控制？**

- 每日调用数和每月费用达到闸门后不再发起新调用
- 相同输入相同版本优先命中本地缓存
- 日报和 `sie report weekly` 都会显示调用次数和费用

**如何备份和恢复？**

```bash
.venv/bin/sie backup
.venv/bin/sie backup --verify backup/sie-2026-12-17.db
```

备份使用 SQLite 在线备份，生成在 `SIE_BACKUP_DIR`；恢复时停止 worker 后用备份文件替换 `SIE_DB_PATH` 并重启。
