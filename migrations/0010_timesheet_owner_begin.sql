CREATE INDEX timesheets_owner_begin ON timesheets(user_id, julianday(begin) DESC, id DESC);
