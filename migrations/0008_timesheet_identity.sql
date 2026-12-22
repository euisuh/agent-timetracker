-- Keep the high-water mark in an ordinary table so SQL exports preserve it.
CREATE TABLE timesheet_id_sequence (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  last_id INTEGER NOT NULL CHECK (last_id >= 0)
);

INSERT INTO timesheet_id_sequence (singleton, last_id)
SELECT 1, MAX(COALESCE(MAX(id), 0), COALESCE(MAX(task_id), 0)) FROM timesheets;

INSERT OR IGNORE INTO activities (name) VALUES ('Assigned Task');
