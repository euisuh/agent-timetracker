import io
import json

import mcp_server
import timetracker_log


def rpc(*messages):
    out = io.StringIO()
    mcp_server.serve(io.StringIO("".join(json.dumps(m) + "\n" for m in messages)), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_lists_five_tools_and_ignores_notifications():
    replies = rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert len(replies) == 1
    assert [t["name"] for t in replies[0]["result"]["tools"]] == ["start_task", "pause_task", "resume_task", "end_task", "status"]


def test_tool_calls_run_the_cli(monkeypatch):
    seen = []
    monkeypatch.setattr(timetracker_log, "start_task", lambda *a, **k: seen.append(a) or 9)
    monkeypatch.setattr(timetracker_log, "_close_native", lambda *a: False)
    monkeypatch.setattr(timetracker_log, "_auto_detect_tokens", lambda *a: None)
    monkeypatch.setattr(timetracker_log, "end_task", lambda *a, **k: seen.append(("end", a)))
    started, ended = rpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "start_task", "arguments": {"profile": "claude", "project": "etc", "description": "do thing"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "end_task", "arguments": {"profile": "claude", "entry_id": 9}}},
    )
    assert started["result"] == {"content": [{"type": "text", "text": "9"}], "isError": False}
    assert seen[0][:3] == ("claude", "etc", "do thing")
    assert ended["result"]["isError"] is False and seen[1][0] == "end"


def test_cli_failure_and_bad_input_are_tool_errors(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("HTTP 409 Entry already closed")

    monkeypatch.setattr(timetracker_log, "_close_native", lambda *a: False)
    monkeypatch.setattr(timetracker_log, "_auto_detect_tokens", lambda *a: None)
    monkeypatch.setattr(timetracker_log, "end_task", boom)
    failed, missing, unknown = rpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "end_task", "arguments": {"profile": "claude", "entry_id": 9}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "end_task", "arguments": {"profile": "claude"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}},
    )
    assert failed["result"]["isError"] and "already closed" in failed["result"]["content"][0]["text"]
    assert missing["result"]["isError"]
    assert unknown["error"]["code"] == -32602
