-- 019 excluded_signals 逻辑作废的信号：保留原始行用于追溯，但不再进入打包与分析
CREATE TABLE excluded_signals (
  signal_id   INTEGER PRIMARY KEY REFERENCES normalized_signals(id),
  reason      TEXT    NOT NULL,
  create_time TEXT    NOT NULL
);
CREATE INDEX idx_excluded_signals_reason ON excluded_signals(reason);

-- 清理已从 appstore_cn 配置中移除的微信评论（app id 414478124）
INSERT OR IGNORE INTO excluded_signals (signal_id, reason, create_time)
SELECT n.id, 'appstore_cn removed app 414478124', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM normalized_signals n
JOIN raw_signals r ON r.id = n.raw_id
WHERE r.url LIKE '%id=414478124%';
