-- 018 processing_results 去重并约束同一信号/规则版本只有一行
DELETE FROM signal_tags
WHERE processing_id NOT IN (
  SELECT MAX(id) FROM processing_results GROUP BY signal_id
);

DELETE FROM processing_results
WHERE id NOT IN (
  SELECT MAX(id) FROM processing_results GROUP BY signal_id
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_pr_signal_versions
  ON processing_results(signal_id, filter_rule_version, tag_rule_version);
