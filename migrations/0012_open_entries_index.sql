-- Serves the stale-entry sweep (end IS NULL AND julianday(begin) < cutoff) without a full scan.
CREATE INDEX timesheets_open ON timesheets(user_id, julianday(begin)) WHERE end IS NULL;
