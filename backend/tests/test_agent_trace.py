import json
import os
from pathlib import Path
import subprocess
import sys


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
