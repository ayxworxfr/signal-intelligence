PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

-- sources 来源配置：调度、配额、路由、条款核验状态
CREATE TABLE sources (
  id                       INTEGER PRIMARY KEY,
  source_key               TEXT    NOT NULL UNIQUE,
  display_name             TEXT    NOT NULL,
  kind                     TEXT    NOT NULL CHECK (kind IN ('api','feed','csv')),
  route                    TEXT    NOT NULL DEFAULT 'demand' CHECK (route IN ('demand','content')),
  enabled                  INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  schedule_json            TEXT    NOT NULL,
  next_run_at              TEXT,
  last_run_at              TEXT,
  quota_limit              INTEGER,
  quota_window_sec         INTEGER,
  content_daily_job_limit  INTEGER CHECK (content_daily_job_limit IS NULL OR content_daily_job_limit >= 0),
  terms_url                TEXT,
  allows_automation        INTEGER NOT NULL DEFAULT 0 CHECK (allows_automation IN (0,1)),
  allows_llm               INTEGER NOT NULL DEFAULT 0 CHECK (allows_llm IN (0,1)),
  verified_at              TEXT,
  config_json              TEXT    NOT NULL DEFAULT '{}',
  create_time              TEXT    NOT NULL,
  update_time              TEXT    NOT NULL
);

-- source_runs 每次采集运行的结果，用于来源质量与失败率统计
CREATE TABLE source_runs (
  id            INTEGER PRIMARY KEY,
  run_id        TEXT    NOT NULL UNIQUE,
  source_id     INTEGER NOT NULL REFERENCES sources(id),
  started_at    TEXT    NOT NULL,
  finished_at   TEXT,
  status        TEXT    NOT NULL CHECK (status IN ('running','ok','partial','failed')),
  request_count INTEGER NOT NULL DEFAULT 0,
  fetched       INTEGER NOT NULL DEFAULT 0,
  inserted      INTEGER NOT NULL DEFAULT 0,
  duplicate     INTEGER NOT NULL DEFAULT 0,
  error_count   INTEGER NOT NULL DEFAULT 0,
  error_excerpt TEXT,
  cursor_json   TEXT
);
CREATE INDEX idx_runs_source ON source_runs(source_id, started_at DESC);

-- raw_signals 原始响应，只增不改，用于追溯与重跑
CREATE TABLE raw_signals (
  id           INTEGER PRIMARY KEY,
  source_id    INTEGER NOT NULL REFERENCES sources(id),
  external_id  TEXT    NOT NULL,
  url          TEXT,
  published_at TEXT,
  fetched_at   TEXT    NOT NULL,
  http_status  INTEGER,
  content_hash TEXT    NOT NULL,
  payload_json TEXT    NOT NULL,
  UNIQUE (source_id, external_id)
);
CREATE INDEX idx_raw_published ON raw_signals(published_at);
CREATE TRIGGER trg_raw_no_update BEFORE UPDATE ON raw_signals
BEGIN SELECT RAISE(ABORT,'raw_signals is append-only'); END;
CREATE TRIGGER trg_raw_no_delete BEFORE DELETE ON raw_signals
BEGIN SELECT RAISE(ABORT,'raw_signals is append-only'); END;

-- normalized_signals 标准化结果，字段名与来源无关，按版本可多份
CREATE TABLE normalized_signals (
  id                    INTEGER PRIMARY KEY,
  raw_id                INTEGER NOT NULL REFERENCES raw_signals(id),
  normalization_version TEXT    NOT NULL,
  external_id           TEXT    NOT NULL,
  title                 TEXT,
  body                  TEXT    NOT NULL,
  author_id             TEXT,
  author_name           TEXT,
  published_at          TEXT,
  collected_at          TEXT    NOT NULL,
  source_url            TEXT,
  lang                  TEXT    CHECK (lang IN ('en','zh','und')),
  content_type          TEXT    CHECK (content_type IN ('post','comment','review','issue','jd')),
  content_hash          TEXT    NOT NULL,
  metadata_json         TEXT    NOT NULL DEFAULT '{}',
  create_time           TEXT    NOT NULL,
  UNIQUE (raw_id, normalization_version)
);
CREATE INDEX idx_norm_hash ON normalized_signals(content_hash);
CREATE INDEX idx_norm_published ON normalized_signals(published_at);

-- processing_results 每轮规则处理的结果：过滤、分类、E 等级
CREATE TABLE processing_results (
  id                     INTEGER PRIMARY KEY,
  signal_id              INTEGER NOT NULL REFERENCES normalized_signals(id),
  filter_status          TEXT    NOT NULL CHECK (filter_status IN ('accepted','rejected','needs_review')),
  filter_reason          TEXT,
  category_json          TEXT    NOT NULL DEFAULT '[]',
  e_grade                TEXT    NOT NULL CHECK (e_grade IN ('E0','E1','E2','E3')),
  e_grade_reason         TEXT    NOT NULL,
  filter_rule_version    TEXT    NOT NULL,
  tag_rule_version       TEXT    NOT NULL,
  classification_version TEXT    NOT NULL,
  processed_at           TEXT    NOT NULL,
  UNIQUE (signal_id, filter_rule_version, tag_rule_version),
  CHECK (filter_status = 'accepted' OR filter_reason IS NOT NULL)
);
CREATE INDEX idx_proc_grade ON processing_results(e_grade, filter_status);

-- signal_tags 10 个商业行为标签的取值与证据位置
CREATE TABLE signal_tags (
  id              INTEGER PRIMARY KEY,
  processing_id   INTEGER NOT NULL REFERENCES processing_results(id),
  tag             TEXT    NOT NULL CHECK (tag IN (
                    'pain_signal','spending_signal','purchase_intent','supplier_seeking',
                    'budget_evidence','workaround_signal','recurring_signal',
                    'buyer_identifiable','urgency_signal','alternative_signal')),
  value           TEXT    NOT NULL CHECK (value IN ('true','false','unknown')),
  rule_id         TEXT    NOT NULL,
  evidence_offset INTEGER,
  evidence_quote  TEXT,
  UNIQUE (processing_id, tag)
);

-- signal_relations 重复、相似、跨源关联，只写关系不删数据
CREATE TABLE signal_relations (
  id                INTEGER PRIMARY KEY,
  from_signal_id    INTEGER NOT NULL REFERENCES normalized_signals(id),
  to_signal_id      INTEGER NOT NULL REFERENCES normalized_signals(id),
  rel_type          TEXT    NOT NULL CHECK (rel_type IN ('duplicate_of','similar_to','same_topic_candidate')),
  score             REAL,
  algorithm_version TEXT    NOT NULL,
  create_time       TEXT    NOT NULL,
  UNIQUE (from_signal_id, to_signal_id, rel_type),
  CHECK (from_signal_id < to_signal_id)
);

-- signal_bundles 分析输入包：单条高价值信号或一簇普通信号
CREATE TABLE signal_bundles (
  id                INTEGER PRIMARY KEY,
  bundle_key        TEXT    NOT NULL UNIQUE,
  bundle_type       TEXT    NOT NULL CHECK (bundle_type IN ('single','cluster')),
  cluster_key       TEXT,
  algorithm_version TEXT    NOT NULL,
  input_hash        TEXT    NOT NULL,
  window_start      TEXT    NOT NULL,
  window_end        TEXT    NOT NULL,
  member_count      INTEGER NOT NULL,
  author_count      INTEGER NOT NULL,
  source_count      INTEGER NOT NULL,
  max_e_grade       TEXT    NOT NULL CHECK (max_e_grade IN ('E0','E1','E2','E3')),
  priority_key      INTEGER NOT NULL,
  status            TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active','superseded','backlog')),
  create_time       TEXT    NOT NULL
);
CREATE INDEX idx_bundles_queue ON signal_bundles(priority_key DESC, create_time);
CREATE UNIQUE INDEX uq_bundle_active_cluster
  ON signal_bundles(cluster_key) WHERE status = 'active' AND cluster_key IS NOT NULL;

-- bundle_members 包与信号的成员关系，生成后不可改
CREATE TABLE bundle_members (
  bundle_id INTEGER NOT NULL REFERENCES signal_bundles(id),
  signal_id INTEGER NOT NULL REFERENCES normalized_signals(id),
  PRIMARY KEY (bundle_id, signal_id)
);
CREATE TRIGGER trg_members_no_update BEFORE UPDATE ON bundle_members
BEGIN SELECT RAISE(ABORT,'bundle_members is immutable'); END;

-- analysis_jobs 分析队列：状态机、租约、重试
CREATE TABLE analysis_jobs (
  id               INTEGER PRIMARY KEY,
  bundle_id        INTEGER NOT NULL REFERENCES signal_bundles(id),
  prompt_version   TEXT    NOT NULL,
  schema_version   TEXT    NOT NULL,
  model_name       TEXT    NOT NULL,
  input_hash       TEXT    NOT NULL,
  task_type        TEXT    NOT NULL CHECK (task_type IN ('full','incremental')),
  status           TEXT    NOT NULL CHECK (status IN
                     ('pending','processing','succeeded','failed','needs_review','cancelled','backlog')),
  priority_key     INTEGER NOT NULL,
  lease_owner      TEXT,
  lease_expires_at TEXT,
  heartbeat_at     TEXT,
  attempts         INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  TEXT,
  last_error       TEXT,
  create_time      TEXT    NOT NULL,
  started_at       TEXT,
  finished_at      TEXT,
  UNIQUE (bundle_id, prompt_version, schema_version, model_name, input_hash)
);
CREATE INDEX idx_jobs_queue ON analysis_jobs(status, priority_key DESC, next_attempt_at);
CREATE UNIQUE INDEX uq_jobs_active
  ON analysis_jobs(bundle_id, prompt_version, schema_version, model_name)
  WHERE status = 'processing';

-- analyses 模型输出，只追加版本，不覆盖
CREATE TABLE analyses (
  id                  INTEGER PRIMARY KEY,
  job_id              INTEGER NOT NULL REFERENCES analysis_jobs(id),
  bundle_id           INTEGER NOT NULL REFERENCES signal_bundles(id),
  prompt_version      TEXT    NOT NULL,
  schema_version      TEXT    NOT NULL,
  model_name          TEXT    NOT NULL,
  input_hash          TEXT    NOT NULL,
  output_json         TEXT    NOT NULL,
  analysis_confidence TEXT    CHECK (analysis_confidence IN ('low','medium','high')),
  review_status       TEXT    NOT NULL CHECK (review_status IN ('verified','needs_review','rejected')),
  review_reason       TEXT,
  create_time         TEXT    NOT NULL,
  UNIQUE (bundle_id, prompt_version, schema_version, model_name, input_hash)
);
CREATE TRIGGER trg_analyses_no_update BEFORE UPDATE OF output_json ON analyses
BEGIN SELECT RAISE(ABORT,'analyses.output_json is immutable'); END;

-- evidence_items 通过回验的证据片段
CREATE TABLE evidence_items (
  id            INTEGER PRIMARY KEY,
  analysis_id   INTEGER NOT NULL REFERENCES analyses(id),
  signal_id     INTEGER NOT NULL REFERENCES normalized_signals(id),
  field_path    TEXT    NOT NULL,
  evidence_type TEXT    NOT NULL,
  quote         TEXT    NOT NULL,
  quote_offset  INTEGER,
  verified_at   TEXT    NOT NULL,
  UNIQUE (analysis_id, signal_id, field_path, quote)
);

-- ai_usage 每次模型请求的用量与费用
CREATE TABLE ai_usage (
  id                INTEGER PRIMARY KEY,
  job_id            INTEGER REFERENCES analysis_jobs(id),
  model_name        TEXT    NOT NULL,
  prompt_tokens     INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens     INTEGER NOT NULL DEFAULT 0,
  cost_usd          REAL    NOT NULL DEFAULT 0,
  cache_hit         INTEGER NOT NULL DEFAULT 0 CHECK (cache_hit IN (0,1)),
  http_status       INTEGER,
  latency_ms        INTEGER,
  error_code        TEXT,
  create_time       TEXT    NOT NULL
);
CREATE INDEX idx_usage_created ON ai_usage(create_time);

-- opportunities 机会档案：一条信号簇变成可跟踪的对象
CREATE TABLE opportunities (
  id                  INTEGER PRIMARY KEY,
  opp_key             TEXT    NOT NULL UNIQUE,
  title               TEXT    NOT NULL,
  summary             TEXT    NOT NULL,
  problem_statement   TEXT,
  buyer_segments_json TEXT    NOT NULL DEFAULT '[]',
  hypothesis          TEXT,
  opportunity_score   INTEGER CHECK (opportunity_score BETWEEN 0 AND 100),
  scored_dims         INTEGER CHECK (scored_dims BETWEEN 0 AND 4),
  score_version       TEXT,
  status              TEXT    NOT NULL CHECK (status IN
                        ('candidate','researching','validation','pilot','active','paused','rejected','stale','merged')),
  parent_id           INTEGER REFERENCES opportunities(id),
  v_grade             TEXT    NOT NULL DEFAULT 'V0' CHECK (v_grade IN ('V0','V1','V2','V3','V4')),
  first_seen_at       TEXT    NOT NULL,
  last_evidence_at    TEXT,
  create_time         TEXT    NOT NULL,
  update_time         TEXT    NOT NULL
);
CREATE INDEX idx_opportunities_parent ON opportunities(parent_id);

-- opportunity_signals 机会与信号的多对多关系
CREATE TABLE opportunity_signals (
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  signal_id      INTEGER NOT NULL REFERENCES normalized_signals(id),
  analysis_id    INTEGER REFERENCES analyses(id),
  PRIMARY KEY (opportunity_id, signal_id)
);

-- opportunity_events 机会的推进流水，只追加
CREATE TABLE opportunity_events (
  id              INTEGER PRIMARY KEY,
  opportunity_id  INTEGER NOT NULL REFERENCES opportunities(id),
  event_type      TEXT    NOT NULL CHECK (event_type IN
                    ('status_change','interview','quote','pilot','payment','note')),
  from_status     TEXT,
  to_status       TEXT,
  v_before        TEXT    CHECK (v_before IN ('V0','V1','V2','V3','V4')),
  v_after         TEXT    CHECK (v_after IN ('V0','V1','V2','V3','V4')),
  amount_value    REAL,
  amount_currency TEXT,
  payload_json    TEXT    NOT NULL DEFAULT '{}',
  operator        TEXT    NOT NULL,
  occurred_at     TEXT    NOT NULL,
  create_time     TEXT    NOT NULL
);
CREATE INDEX idx_events_opp ON opportunity_events(opportunity_id, occurred_at DESC);

-- user_feedback 人工纠错，作为规则与 Prompt 的校准输入
CREATE TABLE user_feedback (
  id          INTEGER PRIMARY KEY,
  target_type TEXT    NOT NULL CHECK (target_type IN ('bundle','classification','opportunity_match')),
  target_id   TEXT    NOT NULL,
  label       TEXT    NOT NULL,
  note        TEXT,
  create_time TEXT    NOT NULL
);

-- excluded_signals 逻辑作废的信号：保留原始行用于追溯，但不再进入打包与分析
CREATE TABLE excluded_signals (
  signal_id   INTEGER PRIMARY KEY REFERENCES normalized_signals(id),
  reason      TEXT    NOT NULL,
  create_time TEXT    NOT NULL
);
CREATE INDEX idx_excluded_signals_reason ON excluded_signals(reason);

-- worker_tasks 内部调度状态（不属于业务表）
CREATE TABLE worker_tasks (
  id            INTEGER PRIMARY KEY,
  task_key      TEXT    NOT NULL UNIQUE,
  schedule_json TEXT    NOT NULL,
  next_run_at   TEXT,
  last_run_at   TEXT,
  last_status   TEXT,
  last_error    TEXT,
  create_time   TEXT    NOT NULL,
  update_time   TEXT    NOT NULL
);
INSERT INTO worker_tasks
  (task_key, schedule_json, next_run_at, create_time, update_time)
VALUES
  ('pipeline',      '{"kind":"interval","minutes":120}', '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('pipeline_full', '{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('backup',        '{"kind":"daily","at":"03:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('report_daily',  '{"kind":"daily","at":"07:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('report_weekly', '{"kind":"weekly","weekday":1,"at":"08:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z');

-- 视图：队列健康
CREATE VIEW v_queue_stats AS
SELECT status, COUNT(*) AS n, MIN(create_time) AS oldest_at
FROM analysis_jobs GROUP BY status;

-- 视图：每日成本
CREATE VIEW v_daily_cost AS
SELECT substr(create_time,1,10) AS day, COUNT(*) AS calls,
       SUM(cache_hit) AS hits, ROUND(SUM(cost_usd),4) AS cost_usd
FROM ai_usage GROUP BY day;
