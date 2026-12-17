-- Internal scheduler table. It is deliberately not part of the 17 business tables.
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
  ('pipeline', '{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z'),
  ('backup',   '{"kind":"daily","at":"03:10","tz":"Asia/Shanghai"}', NULL, '1970-01-01T00:00:00Z', '1970-01-01T00:00:00Z');
