#!/bin/sh
set -eu

TEST_ROOT=$(mktemp -d)
export TEST_ROOT
BACKUP_SCHEMA="$TEST_ROOT/schema.sql"
cat migrations/*.sql > "$BACKUP_SCHEMA"
export BACKUP_SCHEMA
trap 'rm -rf "$TEST_ROOT"' EXIT
FAKE_WRANGLER="$TEST_ROOT/wrangler"
TEST_HOME="$TEST_ROOT/home"
DEST="$TEST_ROOT/backups"

mkdir -p "$TEST_HOME"
cat > "$FAKE_WRANGLER" <<'EOF'
#!/bin/sh
set -eu
if [ "$2" = execute ]; then
  if [ "${COUNT_ERROR:-0}" = 1 ]; then exit 1; fi
  printf '[{"success":true,"results":[{"activities":8,"customers":1,"projects":4,"recommended_tasks":0,"timesheet_tokens":0,"timesheets":%s,"users":0,"timesheet_id_sequence":1,"last_id":0,"metadata_id_sequences":2,"projects_last_id":4,"recommended_tasks_last_id":0}]}]\n' "${SOURCE_TIMESHEETS:-0}"
  exit 0
fi
OUT=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output) OUT="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ -n "$OUT" ]
case "$OUT" in "$TEST_ROOT"/*) ;; *) echo 'export escaped test directory' >&2; exit 1 ;; esac
if [ "${EMPTY_EXPORT:-0}" = 1 ]; then
  : > "$OUT"
elif [ "${FAIL_EXPORT:-0}" = 1 ]; then
  printf 'partial export\n' > "$OUT"
  exit 1
elif [ "${OLD_SCHEMA:-0}" = 1 ]; then
  cp migrations/0001_initial_schema.sql "$OUT"
elif [ "${NO_TABLE:-0}" = 1 ]; then
  printf 'CREATE TABLE other (id TEXT);\n' > "$OUT"
else
  cp "$BACKUP_SCHEMA" "$OUT"
  if [ "${TRUNCATED_EXPORT:-0}" = 1 ]; then
    printf 'INSERT INTO timesheets VALUES (1,' >> "$OUT"
  elif [ "${BAD_REFERENCE:-0}" = 1 ]; then
    printf "INSERT INTO projects (id, name, customer_id) VALUES (1, 'orphan', 99);\n" >> "$OUT"
  fi
  printf '\n-- %s\n' "${TAG:-default}" >> "$OUT"
fi
sleep "${SLEEP_N:-0}"
EOF
cat > "$TEST_ROOT/osascript" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$FAKE_WRANGLER" "$TEST_ROOT/osascript"

PATH="$TEST_ROOT:$PATH" WRANGLER="$FAKE_WRANGLER" sh scripts/backup-d1.sh "$DEST"
EXPORT=$(find "$DEST" -name 'timetracker-*.sql' -type f)
[ -n "$EXPORT" ]
grep -q 'CREATE TABLE timesheets' "$EXPORT"

sed 's/CREATE TABLE timesheet_id_sequence/CREATE TABLE "timesheet_id_sequence"/' "$EXPORT" > "$TEST_ROOT/quoted.sql"
python3 scripts/verify-d1-backup.py "$TEST_ROOT/quoted.sql"
sed 's/ CHECK (last_id >= 0)//' "$EXPORT" > "$TEST_ROOT/missing-check.sql"
if python3 scripts/verify-d1-backup.py "$TEST_ROOT/missing-check.sql" > "$TEST_ROOT/schema-error" 2>&1; then exit 1; fi
grep -q 'unexpected schema for timesheet_id_sequence' "$TEST_ROOT/schema-error"
sed 's/CREATE INDEX timesheets_begin ON timesheets(begin)/CREATE INDEX timesheets_begin ON timesheets(end)/' "$EXPORT" > "$TEST_ROOT/wrong-index.sql"
if python3 scripts/verify-d1-backup.py "$TEST_ROOT/wrong-index.sql" > "$TEST_ROOT/schema-error" 2>&1; then exit 1; fi
grep -q 'unexpected schema for timesheets' "$TEST_ROOT/schema-error"

cp "$EXPORT" "$TEST_ROOT/stale-sequence.sql"
cat >> "$TEST_ROOT/stale-sequence.sql" <<'EOF'
INSERT INTO users (id, username, role, token_hash) VALUES (1, 'fixture', 'user', 'unused');
INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin)
VALUES (1, 1, 1, 1, 2, 'restored task', '2026-01-01T00:00:00Z');
UPDATE timesheet_id_sequence SET last_id = 1;
EOF
if python3 scripts/verify-d1-backup.py "$TEST_ROOT/stale-sequence.sql" > "$TEST_ROOT/sequence-error" 2>&1; then exit 1; fi
grep -q 'invalid timesheet ID sequence' "$TEST_ROOT/sequence-error"
printf '\nUPDATE timesheet_id_sequence SET last_id = 2;\n' >> "$TEST_ROOT/stale-sequence.sql"
python3 scripts/verify-d1-backup.py "$TEST_ROOT/stale-sequence.sql"

cp "$EXPORT" "$TEST_ROOT/stale-project-sequence.sql"
printf '\nUPDATE metadata_id_sequences SET last_id = 0 WHERE name = "projects";\n' >> "$TEST_ROOT/stale-project-sequence.sql"
if python3 scripts/verify-d1-backup.py "$TEST_ROOT/stale-project-sequence.sql" > "$TEST_ROOT/sequence-error" 2>&1; then exit 1; fi
grep -q 'invalid projects ID sequence' "$TEST_ROOT/sequence-error"

for object in \
  "CREATE TRIGGER extra AFTER INSERT ON timesheets BEGIN SELECT 1; END;" \
  "CREATE TEMP TRIGGER extra AFTER INSERT ON main.timesheets BEGIN SELECT 1; END;" \
  "CREATE VIEW extra AS SELECT id FROM timesheets;" \
  "CREATE TRIGGER extra AFTER INSERT ON timesheets BEGIN SELECT 1; END; DROP TRIGGER extra;"; do
  cp "$EXPORT" "$TEST_ROOT/extra-schema.sql"
  printf '\n%s\n' "$object" >> "$TEST_ROOT/extra-schema.sql"
  if python3 scripts/verify-d1-backup.py "$TEST_ROOT/extra-schema.sql" > "$TEST_ROOT/schema-error" 2>&1; then exit 1; fi
  grep -q 'unexpected trigger or view schema' "$TEST_ROOT/schema-error"
done

if PATH="$TEST_ROOT:$PATH" WRANGLER="$FAKE_WRANGLER" EMPTY_EXPORT=1 sh scripts/backup-d1.sh "$DEST"; then
  echo 'empty export unexpectedly succeeded' >&2
  exit 1
fi

[ "$(find "$DEST" -name 'timetracker-*.sql' -type f -size 0 | wc -l | tr -d ' ')" = 0 ] || { echo 'failed export left an empty file behind' >&2; exit 1; }

# A wrangler installed next to the script (the launchd runner layout) is used without WRANGLER set.
RUNNER_TEST="$TEST_ROOT/runner"
mkdir -p "$RUNNER_TEST/node_modules/.bin"
cp scripts/backup-d1.sh scripts/verify-d1-backup.py "$RUNNER_TEST/"
cp -R migrations "$RUNNER_TEST/"
cp "$FAKE_WRANGLER" "$RUNNER_TEST/node_modules/.bin/wrangler"
RUNNER_DEST="$TEST_ROOT/runner-backups"
PATH="$TEST_ROOT:$PATH" sh "$RUNNER_TEST/backup-d1.sh" "$RUNNER_DEST" >/dev/null 2>&1
[ -n "$(find "$RUNNER_DEST" -name 'timetracker-*.sql' -type f)" ] || { echo 'runner-layout wrangler was not used' >&2; exit 1; }

# The generated launchd plist runs from the runner directory and never from ~/Documents.
# Linux runners validate the plist with Python when macOS plutil is unavailable.
if ! command -v plutil >/dev/null 2>&1; then
  cat > "$TEST_ROOT/plutil" <<'EOF'
#!/bin/sh
set -eu
[ "$#" = 2 ] && [ "$1" = -lint ] || exit 2
exec python3 -c 'import plistlib, sys; plistlib.load(sys.stdin.buffer)' < "$2"
EOF
  chmod +x "$TEST_ROOT/plutil"
fi
PLIST_OUT="$TEST_ROOT/job.plist"
HOME="$TEST_HOME" RUNNER_DIR="$TEST_HOME/Library/Application Support/timetracker-backup" sh scripts/install-backup-job.sh --print-plist > "$PLIST_OUT"
PATH="$TEST_ROOT:$PATH" plutil -lint "$PLIST_OUT" >/dev/null
grep -q "Application Support/timetracker-backup/backup-d1.sh" "$PLIST_OUT"
grep -q "<key>WorkingDirectory</key>" "$PLIST_OUT"
! grep -q "/Documents/" "$PLIST_OUT" || { echo 'plist references ~/Documents' >&2; exit 1; }

JOB_RUNNER="$TEST_HOME/Library/Application Support/timetracker-backup"
JOB_PLIST="$TEST_HOME/Library/LaunchAgents/com.example.timetracker-d1-backup.plist"
mkdir -p "$JOB_RUNNER" "$(dirname "$JOB_PLIST")"
touch "$JOB_RUNNER/keep" "$JOB_PLIST"
for COMMAND in npm launchctl; do
  printf '#!/bin/sh\nexit 0\n' > "$TEST_ROOT/$COMMAND"
  chmod +x "$TEST_ROOT/$COMMAND"
done
install_job() {
  HOME="$TEST_HOME" PATH="$TEST_ROOT:$PATH" RUNNER_DIR="$JOB_RUNNER" sh scripts/install-backup-job.sh "$@"
}
if install_job --uninstall; then exit 1; fi
if install_job; then exit 1; fi
if HOME="$TEST_HOME" PATH="$TEST_ROOT:$PATH" RUNNER_DIR="$DEST" sh scripts/install-backup-job.sh --uninstall; then exit 1; fi
[ -f "$JOB_RUNNER/keep" ]
[ -f "$JOB_PLIST" ]
[ -f "$EXPORT" ]
mv "$JOB_RUNNER" "$TEST_ROOT/unmarked"
ln -s "$TEST_ROOT/unmarked" "$JOB_RUNNER"
if install_job --uninstall; then exit 1; fi
[ -L "$JOB_RUNNER" ]
[ -f "$TEST_ROOT/unmarked/keep" ]
rm "$JOB_RUNNER"
install_job
install_job
install_job --uninstall
install_job --uninstall
[ ! -e "$JOB_RUNNER" ]
[ ! -e "$JOB_PLIST" ]
[ -f "$TEST_ROOT/unmarked/keep" ]

cat > "$TEST_ROOT/date" <<'EOF'
#!/bin/sh
echo 20261014-120000
EOF
chmod +x "$TEST_ROOT/date"
export PATH="$TEST_ROOT:$PATH" WRANGLER="$FAKE_WRANGLER"
COLLISION_DEST="$TEST_ROOT/collision"
sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null
PRIOR=$(find "$COLLISION_DEST" -name 'timetracker-*.sql' -type f)
PRIOR_SUM=$(cksum "$PRIOR")
for MODE in FAIL_EXPORT EMPTY_EXPORT NO_TABLE; do
  if env "$MODE=1" sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null 2>&1; then
    echo "$MODE unexpectedly succeeded" >&2; exit 1
  fi
  [ -f "$PRIOR" ] && [ "$(cksum "$PRIOR")" = "$PRIOR_SUM" ] || { echo 'prior backup changed after failure' >&2; exit 1; }
  [ "$(find "$COLLISION_DEST" -type f | wc -l | tr -d ' ')" = 1 ]
  [ -z "$(find "$COLLISION_DEST" -name '.attempt.*')" ]
done
TAG=second sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null
[ "$(find "$COLLISION_DEST" -name 'timetracker-*.sql' -type f | wc -l | tr -d ' ')" = 2 ]
[ "$(cksum "$PRIOR")" = "$PRIOR_SUM" ]
grep -l -- '-- second' "$COLLISION_DEST"/timetracker-*.sql >/dev/null

CONCURRENT_DEST="$TEST_ROOT/concurrent"
TAG=one SLEEP_N=1 sh scripts/backup-d1.sh "$CONCURRENT_DEST" >/dev/null &
FIRST_PID=$!
TAG=two SLEEP_N=1 sh scripts/backup-d1.sh "$CONCURRENT_DEST" >/dev/null &
SECOND_PID=$!
wait "$FIRST_PID"
wait "$SECOND_PID"
[ "$(find "$CONCURRENT_DEST" -name 'timetracker-*.sql' -type f | wc -l | tr -d ' ')" = 2 ]
grep -l -- '-- one' "$CONCURRENT_DEST"/timetracker-*.sql >/dev/null
grep -l -- '-- two' "$CONCURRENT_DEST"/timetracker-*.sql >/dev/null
[ -z "$(find "$CONCURRENT_DEST" -name '.attempt.*')" ]

SLEEP_N=2 sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null &
INTERRUPTED_PID=$!
ATTEMPT_SEEN=0
for WAIT_STEP in 1 2 3 4 5 6 7 8 9 10; do
  if [ -n "$(find "$COLLISION_DEST" -name '.attempt.*')" ]; then ATTEMPT_SEEN=1; break; fi
  sleep 0.1
done
[ "$ATTEMPT_SEEN" = 1 ]
kill -TERM "$INTERRUPTED_PID"
if wait "$INTERRUPTED_PID"; then echo 'interrupted export succeeded' >&2; exit 1; fi
[ -z "$(find "$COLLISION_DEST" -name '.attempt.*')" ]
[ "$(cksum "$PRIOR")" = "$PRIOR_SUM" ]

mkdir "$COLLISION_DEST/.attempt.other"
printf 'foreign' > "$COLLISION_DEST/.attempt.other/x"
printf 'unrelated' > "$COLLISION_DEST/unrelated.txt"
OLD="$COLLISION_DEST/timetracker-old.sql"
printf 'CREATE TABLE timesheets (id TEXT);\n' > "$OLD"
NESTED="$COLLISION_DEST/.attempt.other/timetracker-nested.sql"
printf 'nested archive' > "$NESTED"
touch -t 202001010000 "$OLD" "$NESTED"
for MODE in FAIL_EXPORT TRUNCATED_EXPORT BAD_REFERENCE OLD_SCHEMA SOURCE_TIMESHEETS COUNT_ERROR; do
  if env "$MODE=1" sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null 2>&1; then exit 1; fi
  [ -f "$OLD" ]
done
python3 scripts/verify-d1-backup.py "$COLLISION_DEST" --max-age-hours 1 | grep -q 'timesheets=0'
if python3 scripts/verify-d1-backup.py "$OLD" --max-age-hours 1 >"$TEST_ROOT/stale" 2>&1; then exit 1; fi
grep -q 'limit 1h' "$TEST_ROOT/stale"
[ -f "$OLD" ]
[ "$(cat "$COLLISION_DEST/.attempt.other/x")" = foreign ]
[ "$(cat "$COLLISION_DEST/unrelated.txt")" = unrelated ]
sh scripts/backup-d1.sh "$COLLISION_DEST" >/dev/null
[ ! -e "$OLD" ]
[ -f "$COLLISION_DEST/.attempt.other/x" ]
[ -f "$COLLISION_DEST/unrelated.txt" ]

PRIVATE_DEST="$TEST_ROOT/private"
sh scripts/backup-d1.sh "$PRIVATE_DEST" >/dev/null
PRIVATE_EXPORT=$(find "$PRIVATE_DEST" -name 'timetracker-*.sql' -type f)
[ "$(ls -ld "$PRIVATE_DEST" | cut -c1-10)" = drwx------ ]
[ "$(ls -ld "$PRIVATE_EXPORT" | cut -c1-10)" = -rw------- ]

echo 'backup tests passed'

[ "$(cat "$NESTED")" = "nested archive" ]
