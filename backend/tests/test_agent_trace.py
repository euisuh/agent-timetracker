import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_claude_export_redacts_and_deduplicates_subagent_responses(tmp_path):
    transcript = tmp_path / "private-session.jsonl"
    children = transcript.with_suffix("") / "subagents"
    children.mkdir(parents=True)

    def response(timestamp, tokens):
        return {"type": "assistant", "timestamp": timestamp, "cwd": "/private/project",
                "message": {"id": "private-id", "content": "private-answer",
                            "usage": {"input_tokens": tokens, "output_tokens": 0}}}

    def write(path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    write(transcript, [response("2026-12-01T10:00:00Z", 3), response("2026-12-01T10:00:01Z", 5)])
    write(children / "private-worker.jsonl", [response("2026-12-01T10:00:02Z", 7)])
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    command = [sys.executable, "-c", "from agent_trace import main; raise SystemExit(main())", "claude", str(transcript)]
    result = subprocess.run(command, env={**os.environ, "PYTHONPATH": str(scripts)}, text=True, capture_output=True, check=True)
    trace = json.loads(result.stdout)
    assert trace["threads"] == [{"thread": 1, "parent": None}, {"thread": 2, "parent": 1}]
    assert [(event["thread"], event["elapsed_ms"]) for event in trace["events"]] == [(1, 0), (2, 2000)]
    assert trace["request_count"] == 2 and trace["counters"]["input"] == 12
    assert "private" not in result.stdout and "2026-12-01" not in result.stdout


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def run_trace(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "agent_trace.py"), *map(str, args)],
                          text=True, capture_output=True)


def test_verified_exchange_rejects_nested_fields_and_duplicate_keys(tmp_path):
    transcript = tmp_path / "source.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "timestamp": "2026-12-01T10:00:00Z",
                                      "message": {"id": "private", "usage": {"input_tokens": 0, "output_tokens": 0}}}))
    result = run_trace("claude", transcript)
    assert result.returncode == 0
    exchange = tmp_path / "exchange.json"
    exchange.write_text(result.stdout)
    assert run_trace("verify", exchange).returncode == 0
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1 and report["counters"]["input"] == 0
    report["threads"][0]["path"] = "private"
    exchange.write_text(json.dumps(report))
    rejected = run_trace("verify", exchange)
    assert rejected.returncode == 1 and "private" not in rejected.stderr
    exchange.write_text(result.stdout.replace('"schema_version":', '"schema_version":"private","schema_version":'))
    assert run_trace("verify", exchange).returncode == 1


def test_viewer_from_source(tmp_path):
    viewer = tmp_path / "viewer"
    assert run_trace("viewer", viewer).returncode == 0
    assert (viewer / "trace.html").is_file()
    assert (viewer / "trace.js").is_file()

@pytest.mark.parametrize(("usage", "reason"), [
    (None, "no_usage"),
    ({}, "invalid_response"),
    ({"private_counter": 5}, "invalid_response"),
    ({"output_tokens": -1}, "invalid_response"),
    ({"output_tokens": 1}, "incomplete_usage"),
])
def test_claude_reports_missing_or_invalid_usage(tmp_path, usage, reason):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "timestamp": "2026-12-01T10:00:00Z",
                                      "message": {"id": "private-id", "usage": usage}}))
    result = run_trace("claude", transcript)
    assert result.returncode == 1
    assert json.loads(result.stdout) == {"coverage_reason": reason}


@pytest.mark.parametrize("reason", ["thread_limit", "trace_limit"])
def test_claude_observation_limits(tmp_path, monkeypatch, capsys, reason):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import agent_trace

    transcript = tmp_path / "session.jsonl"
    transcript.write_text("{}")
    if reason == "thread_limit":
        child = transcript.with_suffix("") / "subagents" / "child.jsonl"
        child.parent.mkdir(parents=True)
        child.touch()
        monkeypatch.setattr(agent_trace, "MAX_THREADS", 1)
    else:
        monkeypatch.setattr(agent_trace, "MAX_TOTAL_BYTES", 1)
    assert agent_trace.main(["claude", str(transcript)]) == 1
    assert json.loads(capsys.readouterr().out) == {"coverage_reason": reason}


def test_claude_merges_partial_streaming_updates(tmp_path):
    transcript = tmp_path / "session.jsonl"
    updates = [{"input_tokens": 20, "cache_read_input_tokens": 8}, {"output_tokens": 2}, {"output_tokens": 4}]
    transcript.write_text("\n".join(json.dumps({"type": "assistant", "timestamp": f"2026-12-01T10:00:0{i}Z",
                                                "message": {"id": "response", "usage": usage}})
                                    for i, usage in enumerate(updates)))
    result = run_trace("claude", transcript)
    assert result.returncode == 0
    trace = json.loads(result.stdout)
    assert trace["request_count"] == 1
    assert trace["counters"] == {"input": 20, "output": 4, "cache_read": 8, "cache_write": 0}


@pytest.fixture(params=["claude", "codex"])
def exchange_report(request):
    claude = request.param == "claude"
    counters = {"input": 20, "output": 4, "cache_read": 8, "cache_write": 2}
    if not claude:
        counters["reasoning"] = 3
    return {
        "schema_version": 1, "coverage_reason": None, "request_count": 2, "counters": counters,
        "counter_format": "claude_message_v1" if claude else "codex_response_exclusive_v1",
        "threads": [{"thread": 1, "parent": None}, {"thread": 2, "parent": 1}],
        "events": [{"thread": 1, "elapsed_ms": 0, "event": "Recorded response" if claude else "Started"},
                   {"thread": 2, "elapsed_ms": 20, "event": "Recorded response" if claude else "Completed"}],
    }


def test_otlp_export_preserves_parentage_elapsed_time_and_trace_totals(tmp_path, exchange_report):
    exchange = tmp_path / "private-path.json"
    exchange.write_text(json.dumps(exchange_report))
    result = run_trace("otlp", exchange)
    assert result.returncode == 0 and "private-path" not in result.stdout
    root, child = json.loads(result.stdout)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert child["traceId"] == root["traceId"] and len(root["traceId"]) == 32
    assert child["parentSpanId"] == root["spanId"] and child["spanId"] != root["spanId"]
    assert int(child["startTimeUnixNano"]) - int(root["startTimeUnixNano"]) == 20_000_000
    claude = exchange_report["counter_format"] == "claude_message_v1"
    attributes = {item["key"]: item["value"] for item in root["attributes"]}
    assert attributes["gen_ai.provider.name"] == {"stringValue": "anthropic" if claude else "openai"}
    assert attributes["gen_ai.usage.input_tokens"] == {"intValue": "30"}
    assert attributes["gen_ai.usage.output_tokens"] == {"intValue": "4" if claude else "7"}
    assert all(not item["key"].startswith("gen_ai.usage.") for item in child["attributes"])


def test_verification_rejects_invalid_timelines(tmp_path, exchange_report):
    path = tmp_path / "exchange.json"
    path.write_text(json.dumps(exchange_report))
    assert run_trace("verify", path).returncode == 0
    first, last = exchange_report["events"]
    wrong_label = "Started" if first["event"] == "Recorded response" else "Recorded response"
    invalid = [{"events": []}, {"events": [last, first]}, {"events": [{**first, "event": wrong_label}, last]}]
    if first["event"] == "Recorded response":
        invalid.append({"request_count": 3})
    for override in invalid:
        path.write_text(json.dumps({**exchange_report, **override}))
        assert run_trace("verify", path).returncode == 1
        exported = run_trace("otlp", path)
        assert exported.returncode == 1 and exported.stdout == ""


def test_claude_rejects_missing_usage_for_a_distinct_response(tmp_path):
    transcript = tmp_path / "session.jsonl"

    def response(message):
        return json.dumps({"type": "assistant", "timestamp": "2026-12-01T10:00:00Z", "message": message})

    missing = response({"id": "streamed"})
    complete = response({"id": "streamed", "usage": {"input_tokens": 1, "output_tokens": 2}})
    unresolved = response({"id": "other"})
    transcript.write_text("\n".join([missing, complete, missing, unresolved]))
    rejected = run_trace("claude", transcript)
    assert rejected.returncode == 1
    assert json.loads(rejected.stdout) == {"coverage_reason": "incomplete_usage"}
    transcript.write_text("\n".join([missing, complete, missing]))
    accepted = run_trace("claude", transcript)
    assert accepted.returncode == 0
    assert json.loads(accepted.stdout)["request_count"] == 1


def test_otlp_running_child_ends_at_trace_boundary(tmp_path):
    exchange = tmp_path / "trace.json"
    exchange.write_text(json.dumps({
        "schema_version": 1, "coverage_reason": None, "request_count": 1,
        "counter_format": "codex_response_exclusive_v1",
        "counters": {"input": 1, "output": 2, "reasoning": 0, "cache_read": 0, "cache_write": 0},
        "threads": [{"thread": 1, "parent": None}, {"thread": 2, "parent": 1}],
        "events": [{"thread": 2, "event": "Started", "elapsed_ms": 20},
                   {"thread": 1, "event": "Completed", "elapsed_ms": 100}],
    }))
    result = run_trace("otlp", exchange)
    assert result.returncode == 0
    root, child = json.loads(result.stdout)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert child["endTimeUnixNano"] == root["endTimeUnixNano"]
    assert int(child["endTimeUnixNano"]) - int(child["startTimeUnixNano"]) == 80_000_000
