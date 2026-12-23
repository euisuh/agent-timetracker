"""Export local agent traces with only numeric labels, elapsed times and counters."""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path

from delegation_benchmark import summarize
from native_usage import MAX_THREADS, MAX_TOTAL_BYTES, observe_turn

CLAUDE_COUNTERS = {
    "input": "input_tokens", "output": "output_tokens",
    "cache_read": "cache_read_input_tokens", "cache_write": "cache_creation_input_tokens",
}


def claude_trace(transcript):
    children = sorted(transcript.with_suffix("").joinpath("subagents").glob("*.jsonl"))
    threads, responses = [], {}
    remaining = MAX_TOTAL_BYTES
    if len(children) >= MAX_THREADS:
        raise ValueError("thread_limit")
    for label, path in enumerate([transcript, *children], 1):
        threads.append({"thread": label, "parent": None if label == 1 else 1})
        with path.open("rb") as stream:
            for line in iter(lambda: stream.readline(remaining + 1), b""):
                remaining -= len(line)
                if remaining < 0:
                    raise ValueError("trace_limit")
                row = json.loads(line)
                if row.get("type") != "assistant":
                    continue
                message = row["message"]
                usage = message.get("usage")
                if usage is None:
                    continue
                stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                counts = {key: usage.get(field, 0) for key, field in CLAUDE_COUNTERS.items()}
                if stamp.utcoffset() is None or not message["id"] or any(
                    type(value) is not int or value < 0 or value > 2**53 - 1 for value in counts.values()
                ):
                    raise ValueError("invalid_response")
                # Streaming assistant messages can appear repeatedly. Keep first observation and final counters.
                key = (label, message["id"])
                first = responses[key][0] if key in responses else stamp
                responses[key] = (min(first, stamp), counts)
                if len(responses) > 10_000:
                    raise ValueError("trace_limit")
    if not responses:
        return {"coverage_reason": "no_usage"}
    start = min(stamp for stamp, _ in responses.values())
    events = [
        {"thread": label, "event": "Recorded response", "elapsed_ms": (stamp - start) // (timedelta(milliseconds=1))}
        for (label, _), (stamp, _) in responses.items()
    ]
    events.sort(key=lambda event: (event["elapsed_ms"], event["thread"]))
    totals = {key: sum(counts[key] for _, counts in responses.values()) for key in CLAUDE_COUNTERS}
    if max(totals.values()) > 2**53 - 1:
        raise ValueError("invalid_response")
    return {"threads": threads, "events": events, "counters": totals, "counter_format": "claude_message_v1",
            "request_count": len(events), "coverage_reason": None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    codex = commands.add_parser("codex", help="export the latest turn in a native Codex thread")
    codex.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
    claude = commands.add_parser("claude", help="export a Claude Code session and its subagent responses")
    claude.add_argument("transcript", type=Path)
    viewer = commands.add_parser("viewer", help="copy the offline explorer into a new directory")
    viewer.add_argument("directory", type=Path)
    benchmark = commands.add_parser("benchmark", help="compare matched solo and delegated runs")
    benchmark.add_argument("runs", type=Path)
    args = parser.parse_args(argv)

    if args.command == "codex":
        report = observe_turn(args.thread, datetime.now(timezone.utc), codex_home=os.environ.get("CODEX_HOME"), timeline=True)
    elif args.command == "claude":
        try:
            report = claude_trace(args.transcript)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            report = {"coverage_reason": "transcript_unavailable"}
    elif args.command == "benchmark":
        try:
            report = summarize(json.loads(args.runs.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            parser.error(str(error))
    else:
        try:
            assets = files("agent_trace_viewer")
            args.directory.mkdir()
            for name in ("trace.html", "trace.js"):
                (args.directory / name).write_bytes(assets.joinpath(name).read_bytes())
        except OSError as error:
            parser.error(str(error))
        return 0
    print(json.dumps(report, indent=2))
    return 1 if report.get("coverage_reason") else 0
