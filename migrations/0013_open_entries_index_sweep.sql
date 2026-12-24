-- Heartbeat lease: the sweep closes an open entry at COALESCE(last_seen, begin) + stale hours.
ALTER TABLE timesheets ADD COLUMN last_seen TEXT;
-- The cron sweep has no user_id condition, so the user_id-first index could not serve it.
DROP INDEX timesheets_open;
CREATE INDEX timesheets_open ON timesheets(julianday(COALESCE(last_seen, begin))) WHERE end IS NULL;
