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
                            "usage": {"input_tokens": tokens}}}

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
                                      "message": {"id": "private", "usage": {"input_tokens": 0}}}))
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
