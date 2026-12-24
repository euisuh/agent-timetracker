# Timetracker

**Status: Retired 2026-11-02.** The production service was shut down by its owner. This repository is kept as a record of what it did and why it was stopped. Read the [case study](docs/case-study/README.md) for the full account.

> **About this repository.** This is a sanitized snapshot of a private repository, published as a single commit because the original history contains private content. It has been stripped of personal data and deployment configuration (`wrangler.jsonc` is a placeholder template). The private history spans 2026-08-04 to 2026-10-30 with 313 commits and 158 merged PRs, written largely with AI coding agents (Codex and Claude) under my direction, as the commit trailers there record. Figures in this document that count commits, PRs, issues or production data (313 commits, 158 merged PRs, 71 issues, 2,554 entries and so on), and the commit hashes and `PR #` / issue numbers it cites, refer to that private repository and cannot be checked here. The hosted service is retired.

A time-tracking service for AI coding agents. Each agent (Codex, Claude Code, Hermes) logged the tasks it worked on through a CLI. The service stored those entries, attributed token usage to them, and showed them on a dashboard. It ran from 2026-08-05 to 2026-11-02 and logged 2,554 entries over 89 active days.

How it was built: the owner directed and reviewed the work, and coding agents wrote much of the code. 231 of the 313 commits on the private repository's `master` carry an AI co-author trailer (Codex or Claude). This is not a solo hand-written project.

![Calendar view of agent work, one real week](docs/case-study/screens/calendar.png)
*Calendar view, anonymized real data: each block is one logged agent task; overlapping blocks are agents working at once.*

![Reports: purpose and data coverage](docs/case-study/screens/reports-purpose-coverage.png)
*Reports view, anonymized real data. Project names, task descriptions and repositories were replaced before capture; timestamps, durations, token counts and entry counts are unchanged.*

## Architecture

```
agent CLI (Python)  --X-AUTH token + Access service token-->  Cloudflare Worker  <--Access JWT--  browser dashboard
backend/timetracker_log.py                                    worker/index.js                    frontend/ (vanilla JS)
                                                                   |
                                                              Cloudflare D1 (migrations/)
                                                              cron every 15 min: close stale timers
```

- `worker/` Cloudflare Worker (single file API, no framework). Serves the dashboard as static assets and the JSON API.
- `migrations/` D1 schema and indexes.
- `frontend/` dashboard, no build step. Day/week/month timesheet, calendar, activity heatmaps, agents, reports, CSV export.
- `backend/` the logging CLI agents called (`start`, `pause`, `resume`, `end`, `status`) and token collectors for each agent.
- `scripts/` D1 backup job, browser end-to-end checks, and the local demo server.
- Auth: the dashboard hostname required a Cloudflare Access JWT, which the Worker verifies (signature, issuer, audience, expiry). The agent hostname required an Access service token plus a per-agent token. Set `OWNER_EMAIL` before deploying: every valid Access JWT maps to the admin user, so without it the dashboard returns 503 (`ALLOW_ANY_ACCESS_USER=true` waives this for demos). `GET /api/timesheets` returns at most 250 rows; follow `cursor=<last id>` for more.
- Data contract: [`docs/task-segment.schema.json`](docs/task-segment.schema.json) is a JSON Schema for one task segment with per-agent token provenance; the worker tests validate live API output against it, so other harnesses can report into the same shape.

## Run it locally with demo data

Needs Node 22+ (run here on Node 26) and `npm ci`. Nothing here contacts Cloudflare.

```sh
npm ci
node scripts/demo/serve.mjs          # http://127.0.0.1:8788
```

This applies the migrations to a throwaway local D1 under `.wrangler/demo-state`, loads [`scripts/demo/seed.sql`](scripts/demo/seed.sql) (synthetic: 99 invented entries, three invented agents), and starts `wrangler dev --local`. A small proxy stands in for Cloudflare Access: it signs a short-lived JWT with a key generated on each run and hands the Worker the matching public key. The Worker's auth code is the production code, unchanged. The seed's dates are 2026-10-19 to 2026-11-01, so use the calendar's previous-week arrows or the Reports date range to see them.

To load a different seed: `node scripts/demo/serve.mjs --seed path/to/seed.sql`.

The Timesheet loads 30 days of history initially. Choose **Load older** to
extend the searchable window by 30 days and show all loaded dates. Day, Week
and Month narrow the displayed totals. Live tasks show full elapsed time,
and historical rows use the task’s current lifecycle.

## Tests

```sh
python3 -m pip install pytest pytest-asyncio
npm run test:worker                  # Worker API, local D1 via wrangler
(cd frontend && node --test)         # dashboard logic
python3 -m pytest backend/tests -q   # CLI and token collectors
```

`npm run test:browser` discovers every standalone `scripts/e2e_*.py` scenario,
stops at the first failure, and needs a Chromium headless shell.
Run `npm run test:backup` to check restore verification, retention, and storage failover.
Worker API tests share a temporary D1 directory within each test file and remove it afterward.

Use the [backup verification toolkit](docs/OPERATIONS.md#backup-verification-and-restore-drills)
to restore a SQL export in memory, report table counts, and check backup freshness.

## Inspect a Codex turn locally

Run `python3 backend/scripts/native_usage.py` from a Codex session, or pass
`--thread <id>` to select a local thread. The command reads the latest turn and
its delegation links from the supported native Codex logs. It reports numbered
threads, parent links, completed response counts, and token totals as JSON.
It needs no tracker account or network access. Incomplete or unsupported traces
return a coverage reason. [Native log requirements](backend/README.md)

To inspect the same turn in a browser, export a timeline and open
[`frontend/trace.html`](frontend/trace.html) directly from the checkout.

```sh
python3 backend/scripts/native_usage.py --timeline > trace.json
```

Choose `trace.json` to see thread and parent numbers, relative event times, and
coverage issues such as an incomplete child turn. Search by thread or lifecycle
event. The browser reads the JSON locally. The export omits prompts, responses,
paths, native IDs, and absolute timestamps.

## Use it from any agent harness (MCP)

`backend/mcp_server.py` is a dependency-free stdio MCP server exposing `start_task`, `pause_task`, `resume_task`, `end_task`, `heartbeat` and `status`. Each tool runs the same code as `backend/timetracker_log.py`, so credentials, token auto-detection and identity checks are unchanged. Pass `work_dir` on start/pause/end: without it token detection guesses the server's cwd, and the resulting warning is returned in the tool text. Bad arguments come back as tool errors; the server stays up.

**Heartbeat lease.** `python3 backend/timetracker_log.py heartbeat PROFILE ENTRY_ID` (`POST /api/timesheets/:id/heartbeat`, or the MCP `heartbeat` tool) renews a running entry. Once an entry is silent for `TIMETRACKER_STALE_HOURS`, the sweep closes it at `last_seen` (no unworked time added; `begin + …` only if it never beat). A heartbeat after the lease expired returns `409 Lease expired; resume`, and reopening checks `last_seen`, not `begin`. The MCP server heartbeats entries it started after every tool call. A late `end` on an auto-closed entry still stores its tokens and repo; the response carries a `warning` and the `auto` end is kept (send `end` to correct it). A failed call (for example `409 Entry already closed`) comes back as a tool error.

```bash
claude mcp add timetracker -- python3 /abs/path/to/backend/mcp_server.py
# Codex: add to ~/.codex/config.toml
# [mcp_servers.timetracker]
# command = "python3"
# args = ["/abs/path/to/backend/mcp_server.py"]
```

## Compare delegation strategies

Run the offline benchmark on the bundled synthetic runs or on your own matched
solo and delegated trials.

```sh
python3 backend/scripts/delegation_benchmark.py scripts/demo/delegation-runs.json
```

The report shows pass counts, median wall time and token use, and the median
within-trial changes. Follow the [benchmark protocol](docs/DELEGATION_BENCHMARK.md)
to collect comparable runs.

## Install the offline Agent Trace CLI

Install from this checkout with `pipx install .`. The CLI runs locally with
no runtime dependencies or tracker account.

```sh
agent-trace codex --thread THREAD_ID > codex-trace.json
agent-trace claude /path/to/claude-session.jsonl > claude-trace.json
agent-trace verify claude-trace.json
agent-trace otlp claude-trace.json > trace-otlp.json
agent-trace viewer ./trace-viewer
agent-trace benchmark scripts/demo/delegation-runs.json
```

Open `trace-viewer/trace.html` and select a JSON export. Codex exports the latest
supported native turn. Claude exports recorded assistant responses from the
selected session and its adjacent `subagents` transcripts. Both use relative
times and numeric thread labels. The viewer works offline. Load an optional
second JSON file to compare the last observed event time, thread count, and
event count side by side. Request and token deltas appear when both exports
report complete coverage and use the same counter format. Change is the
comparison value minus the first trace's value.

Successful CLI exports carry `schema_version: 1`. Before sharing an export,
run `agent-trace verify` to check its fields, thread references, fixed event
labels and numeric counters. Timing and token counts remain visible to
recipients. The viewer also opens older unversioned exports.

`otlp` accepts verified Codex and Claude exports and writes one OpenTelemetry
span per thread, linked to its delegation parent. The root span carries the
trace's aggregate GenAI token counts. Relative times are preserved, with the
last event placed at export time. The observed event range sets each child
span's bounds. A Codex child whose last event is `Started` extends to the
trace boundary. A thread without observations gets a zero-duration span at the
trace start. The CLI writes [OTLP/HTTP JSON](https://opentelemetry.io/docs/specs/otlp/)
locally. To send it to a local Collector with its OTLP HTTP receiver enabled:

```sh
curl --fail-with-body -H 'Content-Type: application/json' \
  --data-binary @trace-otlp.json http://localhost:4318/v1/traces
```

## Docs

- [Case study](docs/case-study/README.md): problem, build, data, shutdown
- [Model and agent API](docs/MODEL_API.md), [operations](docs/OPERATIONS.md), [purpose model](docs/PURPOSES.md), [weekly review template](docs/WEEKLY_REVIEW.md)
