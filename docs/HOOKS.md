# Agent hooks (Claude Code)

Zero-compliance logging: hooks call the existing CLI, so no model cooperation is needed.
Add to `.claude/settings.json` (replace `PROFILE`; `$CLAUDE_PROJECT_DIR` is the work dir):

```json
{
  "hooks": {
    "PostToolUse": [{ "hooks": [{ "type": "command", "command": "python3 /path/to/backend/timetracker_log.py heartbeat PROFILE \"$(cat /tmp/tt-entry)\" || true" }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "python3 /path/to/backend/timetracker_log.py pause PROFILE \"$(cat /tmp/tt-entry)\" --work-dir \"$CLAUDE_PROJECT_DIR\" || true" }] }]
  }
}
```

`/tmp/tt-entry` holds the id printed by `start PROFILE PROJECT DESC` (run from a `UserPromptSubmit` hook or by hand).
Heartbeats keep the lease alive; a crash is closed at the last heartbeat. A packaged plugin is not shipped yet.
