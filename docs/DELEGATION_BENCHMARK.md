# Delegation benchmark

Use the same task, starting commit, model and settings for both strategies in a
trial. Give each run a fresh worktree and conversation. Run the strategies
sequentially, alternate which goes first, and repeat each task at least three
times. Keep the prompts, tool permissions, time limit, hardware and acceptance
checks fixed across the pair. Record the revision, model and harness versions,
budget and task instructions alongside the dataset.

- **Solo** uses one agent for the entire task.
- **Delegated** lets the lead agent assign independent work to child agents and
  integrate their results. Set and record a fixed delegation policy for the study.

Measure elapsed wall time from the first request through the final response,
including waiting for delegates. Count input and output tokens once per model
response across the lead and all children, using the same accounting for both
strategies. Include cached input and reasoning tokens where they are already
part of the provider's input and output totals. Score each run against the same
acceptance checks. Timeouts and failed checks count as failures. Record their
observed time and tokens. Report gaps in telemetry separately and include only
complete pairs in the input.

Supply a JSON array with one record per run. Each record has a nonblank `task`
label, a nonnegative integer `trial`, a `strategy` of `solo` or `delegated`,
a Boolean `passed`, and nonnegative integers `elapsed_ms` and `tokens`.
Use public task labels or pseudonyms. Each task and trial requires exactly one
run of each strategy.

```sh
python3 backend/scripts/delegation_benchmark.py scripts/demo/delegation-runs.json
```

Compare pass counts alongside efficiency. The medians include unsuccessful
runs. A negative paired delta means delegation used less time or fewer tokens
in the median pair. The bundled sample is synthetic. The command summarizes
recorded measurements and performs no model calls.
