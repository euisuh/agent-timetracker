#!/bin/sh
# Install (or remove) the nightly D1 backup as a launchd job.
#
# launchd jobs cannot read ~/Documents (macOS privacy protection), so the job cannot run a
# script, or the repo's wrangler, from inside this repo. It runs from a self-contained copy in
# ~/Library/Application Support instead: the backup script, the pinned wrangler, and a minimal
# config holding the D1 database id.
#
#   scripts/install-backup-job.sh               install or update, then load the job
#   scripts/install-backup-job.sh --print-plist print the launchd plist and exit
#   scripts/install-backup-job.sh --uninstall   unload the job and remove plist and runner
set -eu

REPO=$(cd "$(dirname "$0")/.." && pwd)
DEFAULT_RUNNER="$HOME/Library/Application Support/timetracker-backup"
RUNNER="${RUNNER_DIR:-$DEFAULT_RUNNER}"
LABEL=com.example.timetracker-d1-backup
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGS="$HOME/Library/Logs"
DOMAIN="gui/$(id -u)"

print_plist() {
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
      <string>$RUNNER/backup-d1.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$RUNNER</string>
    <key>StartCalendarInterval</key>
    <dict>
      <key>Hour</key>
      <integer>4</integer>
      <key>Minute</key>
      <integer>30</integer>
    </dict>
    <key>RunAtLoad</key>
    <false/>
    <key>StandardOutPath</key>
    <string>$LOGS/timetracker-d1-backup.out</string>
    <key>StandardErrorPath</key>
    <string>$LOGS/timetracker-d1-backup.err</string>
    <key>EnvironmentVariables</key>
    <dict>
      <key>PATH</key>
      <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
  </dict>
</plist>
EOF
}

unload() { launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true; }

refuse_runner() { echo "Refusing unsafe or unmarked backup runner: $RUNNER" >&2; exit 1; }

validate_runner() {
  [ "$RUNNER" = "$DEFAULT_RUNNER" ] && [ ! -L "$RUNNER" ] || refuse_runner
  support=$(cd "$HOME" && pwd -P)/Library/'Application Support'
  [ ! -L "$HOME/Library" ] && [ ! -L "$(dirname "$RUNNER")" ] || refuse_runner
  if [ -d "$(dirname "$RUNNER")" ]; then
    [ "$(cd "$(dirname "$RUNNER")" && pwd -P)" = "$support" ] || refuse_runner
  fi
}

require_marker() {
  [ -f "$MARKER" ] && [ ! -L "$MARKER" ] &&
    [ "$(cat "$MARKER")" = "$LABEL:$(cd "$RUNNER" && pwd -P)" ] || refuse_runner
}

MARKER="$RUNNER/.timetracker-backup-runner"
case "${1:-}" in
  --print-plist) print_plist; exit 0 ;;
  --uninstall)
    validate_runner
    if [ -e "$RUNNER" ]; then require_marker; fi
    unload
    rm -f "$PLIST"
    rm -rf "$RUNNER"
    echo "removed $LABEL"
    exit 0 ;;
  "") ;;
  *) echo "usage: $0 [--print-plist|--uninstall]" >&2; exit 2 ;;
esac

validate_runner
if [ -e "$RUNNER" ]; then require_marker; fi
database_id=$(sed -n 's/.*"database_id": *"\([^"]*\)".*/\1/p' "$REPO/wrangler.jsonc" | head -1)
[ -n "$database_id" ] || { echo "could not read database_id" >&2; exit 1; }

mkdir -p "$(dirname "$RUNNER")" "$LOGS" "$(dirname "$PLIST")"
if [ ! -e "$RUNNER" ]; then
  mkdir "$RUNNER"
  printf '%s\n' "$LABEL:$(cd "$RUNNER" && pwd -P)" > "$MARKER"
fi
cp "$REPO/scripts/backup-d1.sh" "$REPO/scripts/verify-d1-backup.py" "$RUNNER/"
mkdir -p "$RUNNER/migrations"
cp "$REPO"/migrations/*.sql "$RUNNER/migrations/"
cp "$REPO"/scripts/backup-runner/package*.json "$RUNNER/"
chmod 755 "$RUNNER/backup-d1.sh"
cat > "$RUNNER/wrangler.jsonc" <<EOF
{
  "name": "timetracker-backup",
  "compatibility_date": "2026-09-23",
  "d1_databases": [{ "binding": "DB", "database_name": "timetracker", "database_id": "$database_id" }]
}
EOF
npm ci --prefix "$RUNNER" --no-audit --no-fund --silent

unload
print_plist > "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "installed $LABEL (runs daily 04:30) from $RUNNER"
echo "run once now:  launchctl kickstart $DOMAIN/$LABEL"
