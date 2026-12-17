PRAGMA foreign_keys = OFF;

-- 020 opportunities 支持二次归并：merged 状态与 parent_id 指向保留的机会

CREATE TABLE opportunities_new (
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

INSERT INTO opportunities_new (
  id, opp_key, title, summary, problem_statement, buyer_segments_json, hypothesis,
  opportunity_score, scored_dims, score_version, status, parent_id, v_grade,
  first_seen_at, last_evidence_at, create_time, update_time
)
SELECT
  id, opp_key, title, summary, problem_statement, buyer_segments_json, hypothesis,
  opportunity_score, scored_dims, score_version, status, NULL, v_grade,
  first_seen_at, last_evidence_at, create_time, update_time
FROM opportunities;

DROP TABLE opportunities;
ALTER TABLE opportunities_new RENAME TO opportunities;
CREATE INDEX idx_opportunities_parent ON opportunities(parent_id);
