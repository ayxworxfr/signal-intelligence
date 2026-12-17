-- 014 opportunities 机会档案：一条信号簇变成可跟踪的对象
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
                        ('candidate','researching','validation','pilot','active','paused','rejected','stale')),
  v_grade             TEXT    NOT NULL DEFAULT 'V0' CHECK (v_grade IN ('V0','V1','V2','V3','V4')),
  first_seen_at       TEXT    NOT NULL,
  last_evidence_at    TEXT,
  create_time         TEXT    NOT NULL,
  update_time         TEXT    NOT NULL
);

-- 015 opportunity_signals 机会与信号的多对多关系
CREATE TABLE opportunity_signals (
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  signal_id      INTEGER NOT NULL REFERENCES normalized_signals(id),
  analysis_id    INTEGER REFERENCES analyses(id),
  PRIMARY KEY (opportunity_id, signal_id)
);

-- 016 opportunity_events 机会的推进流水，只追加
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

-- 017 user_feedback 人工纠错，作为规则与 Prompt 的校准输入
CREATE TABLE user_feedback (
  id          INTEGER PRIMARY KEY,
  target_type TEXT    NOT NULL CHECK (target_type IN ('bundle','classification','opportunity_match')),
  target_id   TEXT    NOT NULL,
  label       TEXT    NOT NULL,
  note        TEXT,
  create_time TEXT    NOT NULL
);
