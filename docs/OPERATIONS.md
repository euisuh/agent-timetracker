# Operations

Use the pinned Wrangler installed by `npm ci`. Do not use `npx ...@latest`.
Production commands below require the intended Cloudflare credentials. Run them
from the repository root, one at a time.

## Deploy

Migrations are additive. Apply them before deploying code because the Worker
can read columns introduced by new migrations.

Take a backup before applying a migration; `npm run deploy` applies pending
migrations to production without prompting. The pre-migration export uses
the schema already deployed in production.

```sh
npm ci
BACKUP_DIR=$(umask 077 && mktemp -d /tmp/timetracker-backup.XXXXXXXX)
BACKUP="$BACKUP_DIR/timetracker-before-migration-$(date +%Y%m%d-%H%M%S).sql"
(umask 077 && npm exec -- wrangler d1 export timetracker --remote --output "$BACKUP")
npm run test:worker
(cd frontend && node --test)
python3 -m pytest backend/tests -q
npm run deploy
```

Move the export to private backup storage before relying on it for recovery.

Verify the deployed Worker through the dashboard and API health endpoint, then
inspect logs:

```sh
npm run tail
```

Cloudflare dashboard observability also retains Worker logs and traces. The
scheduled stale-entry sweep logs its own failures there.

## Rollback

Roll back Worker code to a known-good deployment:

```sh
npm exec -- wrangler rollback
```

If data also needs recovery, identify the incident timestamp first. D1 Time
Travel restore overwrites the production database in place. Its output returns
a bookmark; retain that bookmark to undo the restore if needed.

```sh
npm exec -- wrangler d1 time-travel restore timetracker --timestamp=2026-10-05T00:00:00Z
```

Run the verification commands above after either rollback. Do not use a data
restore to roll back code-only incidents.

## Backup verification and restore drills

The backup runner uses Python 3 and its standard SQLite module to restore each
export in memory. It compares the restored schema with the shipped migrations,
including table constraints, indexes, triggers, and views. It
checks SQLite integrity and foreign keys, and matches the restored counts and
timesheet, project, and favorite ID high-water marks against independent source queries taken before and
after the export. Retention removes expired archives directly inside the
backup destination. A verification mismatch leaves existing backups in place. Reinstall the
launchd job with `scripts/install-backup-job.sh` to deploy the updated verifier and
its locked Wrangler dependencies. Apply pending migrations before running the
updated scheduled job. Keep the pre-migration export separately.

Install and uninstall use the dedicated
`~/Library/Application Support/timetracker-backup` directory. Uninstall
requires the ownership marker written by the installer. To upgrade an older
unmarked installation, move its runner directory aside before reinstalling
and keep the old copy until the new job has passed a backup check.

Verify a particular export or check the newest backup at the intended destination.

```sh
python3 scripts/verify-d1-backup.py "$BACKUP"
python3 scripts/verify-d1-backup.py /Volumes/BACKUP_DISK/backups/timetracker --max-age-hours 36
```

The verifier prints the backup age and restored row counts on success. Schedule
the second command in your monitoring system and alert on its nonzero exit.
Use the intended disk path to catch stale external copies even when fallback
backups still succeed. Counts show whether rows are missing and cannot validate the contents of each row.

### Local D1 restore drill

Observed recovery checks are recorded in the private source repository, not in this snapshot.

Run this drill periodically against a real SQL export from
`scripts/backup-d1.sh`. It creates isolated local D1 state; it never contacts
remote D1. Replace `BACKUP` with an existing backup path.

```sh
BACKUP="$HOME/Backups/timetracker/timetracker-YYYYMMDD-HHMMSS.sql"
DRILL_DIR=$(mktemp -d)
npm exec -- wrangler d1 execute timetracker --local --persist-to "$DRILL_DIR" --file "$BACKUP"
npm exec -- wrangler d1 execute timetracker --local --persist-to "$DRILL_DIR" --command 'SELECT count(*) AS timesheets FROM timesheets;'
rm -rf "$DRILL_DIR"
```

Record the backup filename, restored count, and command output in the operator
log. Remove the temporary directory only after the count query succeeds.
