UPDATE timesheets SET task_id = id WHERE task_id IS NULL;

-- Match legacy task identity lookups even if an older writer inserts a null task ID.
CREATE INDEX timesheets_task_owner ON timesheets(COALESCE(task_id, id), user_id);
