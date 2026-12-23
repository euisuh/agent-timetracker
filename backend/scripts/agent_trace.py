"""Export local agent traces with only numeric labels, elapsed times and counters."""

import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from delegation_benchmark import summarize
from native_usage import COUNTER_FORMAT, COUNTER_KEYS, MAX_THREADS, MAX_TOTAL_BYTES, observe_turn

CLAUDE_COUNTERS = {
    "input": "input_tokens", "output": "output_tokens",
    "cache_read": "cache_read_input_tokens", "cache_write": "cache_creation_input_tokens",
}


TRACE_VERSION = 1
CLAUDE_FORMAT = "claude_message_v1"
MAX_EXCHANGE_BYTES = 10 * 1024 * 1024


class ClaudeCoverageError(ValueError):
    """Fixed coverage codes that can be printed without transcript content."""


def safe_integer(value, minimum=0):
    return type(value) is int and minimum <= value <= 2**53 - 1


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def verify_exchange(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_EXCHANGE_BYTES + 1)
    if len(raw) > MAX_EXCHANGE_BYTES:
        raise ValueError("trace_limit")
    report = json.loads(raw, object_pairs_hook=unique_object)
    if (not isinstance(report, dict)
            or report.keys() != {"schema_version", "threads", "events", "counters", "counter_format", "request_count", "coverage_reason"}
            or type(report["schema_version"]) is not int or report["schema_version"] != TRACE_VERSION
            or report["coverage_reason"] is not None or not safe_integer(report["request_count"], 1)):
        raise ValueError("invalid trace")
    threads, events, counters = report["threads"], report["events"], report["counters"]
    if not isinstance(threads, list) or not 1 <= len(threads) <= MAX_THREADS or not isinstance(events, list) or not 1 <= len(events) <= 10_000:
        raise ValueError("invalid timeline")
    for label, thread in enumerate(threads, 1):
        if (not isinstance(thread, dict) or thread.keys() != {"thread", "parent"}
                or not safe_integer(thread["thread"], 1) or thread["thread"] != label):
            raise ValueError("invalid thread")
        parent = thread["parent"]
        if (label == 1 and parent is not None) or (label > 1 and (not safe_integer(parent, 1) or parent >= label)):
            raise ValueError("invalid parent")
    counter_format = report["counter_format"]
    labels = ("Recorded response",) if counter_format == CLAUDE_FORMAT else ("Started", "Completed")
    previous = 0
    for event in events:
        if (not isinstance(event, dict) or event.keys() != {"thread", "event", "elapsed_ms"}
                or not safe_integer(event["thread"], 1) or event["thread"] > len(threads)
                or not safe_integer(event["elapsed_ms"], previous) or event["event"] not in labels):
            raise ValueError("invalid event")
        previous = event["elapsed_ms"]
    if counter_format == CLAUDE_FORMAT and report["request_count"] != len(events):
        raise ValueError("response count mismatch")
    if (counter_format not in (CLAUDE_FORMAT, COUNTER_FORMAT) or not isinstance(counters, dict)
            or counters.keys() != set(CLAUDE_COUNTERS if counter_format == CLAUDE_FORMAT else COUNTER_KEYS)
            or not all(safe_integer(value) for value in counters.values())):
        raise ValueError("invalid counters")
    return report


def otlp_trace(report):
    events = report["events"]
    end = time.time_ns()
    origin = end - events[-1]["elapsed_ms"] * 1_000_000
    if origin <= 0:
        raise ValueError("timeline exceeds the export clock")
    trace_id = uuid4().hex
    threads = report["threads"]
    spans = {thread["thread"]: [] for thread in threads}
    for event in events:
        spans[event["thread"]].append({"name": event["event"],
                                       "timeUnixNano": str(origin + event["elapsed_ms"] * 1_000_000)})
    claude = report["counter_format"] == CLAUDE_FORMAT
    counters = report["counters"]
    attributes = [{"key": "gen_ai.provider.name", "value": {"stringValue": "anthropic" if claude else "openai"}}]
    totals = {
        "gen_ai.usage.input_tokens": counters["input"] + counters["cache_read"] + counters["cache_write"],
        "gen_ai.usage.output_tokens": counters["output"] + counters.get("reasoning", 0),
        "agent_trace.request_count": report["request_count"],
    }
    result = []
    for thread in threads:
        label, parent = thread["thread"], thread["parent"]
        observed = spans[label]
        # shortcut: anchor eventless threads at the trace origin until source lifecycle timing is available.
        start = observed[0]["timeUnixNano"] if observed else str(origin)
        span = {"traceId": trace_id, "spanId": f"{label:016x}", "name": f"Agent thread {label}", "kind": 1,
                "startTimeUnixNano": start, "endTimeUnixNano": observed[-1]["timeUnixNano"] if observed else start,
                "attributes": list(attributes), "events": observed}
        if parent is None:
            span.update(startTimeUnixNano=str(origin), endTimeUnixNano=str(end))
            span["attributes"].extend({"key": key, "value": {"intValue": str(value)}} for key, value in totals.items())
        else:
            if not claude and observed and observed[-1]["name"] == "Started":
                span["endTimeUnixNano"] = str(end)
            span["parentSpanId"] = f"{parent:016x}"
        result.append(span)
    return {"resourceSpans": [
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "agent-trace"}}]},
         "scopeSpans": [{"scope": {"name": "agent-trace"}, "spans": result}]},
    ]}


def claude_trace(transcript):
    children = sorted(transcript.with_suffix("").joinpath("subagents").glob("*.jsonl"))
    threads, responses = [], {}
    unresolved = set()
    remaining = MAX_TOTAL_BYTES
    if len(children) >= MAX_THREADS:
        raise ClaudeCoverageError("thread_limit")
    for label, path in enumerate([transcript, *children], 1):
        threads.append({"thread": label, "parent": None if label == 1 else 1})
        with path.open("rb") as stream:
            for line in iter(lambda: stream.readline(remaining + 1), b""):
                remaining -= len(line)
                if remaining < 0:
                    raise ClaudeCoverageError("trace_limit")
                row = json.loads(line)
                if row.get("type") != "assistant":
                    continue
                message = row["message"]
                message_id = message["id"]
                if not isinstance(message_id, str) or not message_id:
                    raise ClaudeCoverageError("invalid_response")
                key = (label, message_id)
                usage = message.get("usage")
                if usage is None:
                    if key not in responses:
                        unresolved.add(key)
                        if len(unresolved) + len(responses) > 10_000:
                            raise ClaudeCoverageError("trace_limit")
                    continue
                if not isinstance(usage, dict) or not any(field in usage for field in CLAUDE_COUNTERS.values()):
                    raise ClaudeCoverageError("invalid_response")
                stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                counts = {key: usage[field] for key, field in CLAUDE_COUNTERS.items() if field in usage}
                if stamp.utcoffset() is None or any(
                    not safe_integer(value) for value in counts.values()
                ):
                    raise ClaudeCoverageError("invalid_response")
                # Streaming snapshots may omit counters supplied by earlier updates.
                unresolved.discard(key)
                first, previous_counts = responses.get(key, (stamp, {}))
                previous_counts.update(counts)
                responses[key] = (min(first, stamp), previous_counts)
                if len(unresolved) + len(responses) > 10_000:
                    raise ClaudeCoverageError("trace_limit")
    if not responses:
        return {"coverage_reason": "no_usage"}
    if unresolved or any(not {"input", "output"} <= counts.keys() for _, counts in responses.values()):
        raise ClaudeCoverageError("incomplete_usage")
    start = min(stamp for stamp, _ in responses.values())
    events = [
        {"thread": label, "event": "Recorded response", "elapsed_ms": (stamp - start) // (timedelta(milliseconds=1))}
        for (label, _), (stamp, _) in responses.items()
    ]
    events.sort(key=lambda event: (event["elapsed_ms"], event["thread"]))
    totals = {key: sum(counts.get(key, 0) for _, counts in responses.values()) for key in CLAUDE_COUNTERS}
    if max(totals.values()) > 2**53 - 1:
        raise ClaudeCoverageError("invalid_response")
    return {"threads": threads, "events": events, "counters": totals, "counter_format": CLAUDE_FORMAT,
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
    verify = commands.add_parser("verify", help="check a versioned redacted trace before sharing")
    verify.add_argument("trace", type=Path)
    otlp = commands.add_parser("otlp", help="convert a verified redacted trace to OTLP/HTTP JSON")
    otlp.add_argument("trace", type=Path)
    args = parser.parse_args(argv)

    if args.command == "codex":
        report = observe_turn(args.thread, datetime.now(timezone.utc), codex_home=os.environ.get("CODEX_HOME"), timeline=True)
    elif args.command == "claude":
        try:
            report = claude_trace(args.transcript)
        except ClaudeCoverageError as error:
            report = {"coverage_reason": str(error)}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            report = {"coverage_reason": "transcript_unavailable"}
    elif args.command == "benchmark":
        try:
            report = summarize(json.loads(args.runs.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            parser.error(str(error))
    elif args.command in ("verify", "otlp"):
        try:
            exchange = verify_exchange(args.trace)
            if args.command == "otlp":
                print(json.dumps(otlp_trace(exchange), indent=2))
                return 0
        except (OSError, ValueError, RecursionError):
            parser.exit(1, "Trace failed verification.\n")
        print("Trace verified.")
        return 0
    else:
        try:
            try:
                assets = files("agent_trace_viewer")
            except ModuleNotFoundError:
                assets = Path(__file__).resolve().parents[2] / "frontend"
            args.directory.mkdir()
            for name in ("trace.html", "trace.js"):
                (args.directory / name).write_bytes(assets.joinpath(name).read_bytes())
        except OSError as error:
            parser.error(str(error))
        return 0
    if args.command in ("codex", "claude") and not report.get("coverage_reason"):
        report["schema_version"] = TRACE_VERSION
    print(json.dumps(report, indent=2))
    return 1 if report.get("coverage_reason") else 0



if __name__ == "__main__":
    raise SystemExit(main())
