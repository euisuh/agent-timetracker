CREATE INDEX timesheets_owner_task_begin ON timesheets(user_id, COALESCE(task_id, id), julianday(begin) DESC, id DESC);

CREATE TABLE metadata_id_sequences (
  name TEXT PRIMARY KEY CHECK (name IN ('projects', 'recommended_tasks')),
  last_id INTEGER NOT NULL CHECK (last_id >= 0)
);

INSERT INTO metadata_id_sequences (name, last_id)
SELECT 'projects', COALESCE(MAX(id), 0) FROM projects
UNION ALL
SELECT 'recommended_tasks', COALESCE(MAX(id), 0) FROM recommended_tasks;
