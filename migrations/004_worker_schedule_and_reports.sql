-- Keep processing close to collection cadence, add a daily full rebuild, and
-- schedule daily/weekly report generation. This table is internal scheduler
-- state, not one of the 17 business tables.
UPDATE worker_tasks
SET schedule_json = '{"kind":"interval","minutes":120}',
    next_run_at = '1970-01-01T00:00:00Z',
    update_time = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
WHERE task_key = 'pipeline';

INSERT OR IGNORE INTO worker_tasks
  (task_key, schedule_json, next_run_at, create_time, update_time)
VALUES
  ('pipeline_full', '{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('report_daily',  '{"kind":"daily","at":"07:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('report_weekly', '{"kind":"daily","at":"08:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z');
