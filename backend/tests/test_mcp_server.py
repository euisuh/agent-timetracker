import io
import json

import mcp_server
import timetracker_log


def rpc(*messages):
    out = io.StringIO()
    mcp_server.serve(io.StringIO("".join(json.dumps(m) + "\n" for m in messages)), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_lists_tools_and_ignores_notifications():
    replies = rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert len(replies) == 1
    assert [t["name"] for t in replies[0]["result"]["tools"]] == ["start_task", "pause_task", "resume_task", "end_task", "heartbeat", "status"]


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


def test_bad_arguments_never_kill_the_server():
    def tool(ident, args, name="status"):
        return {"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {"name": name, "arguments": args}}

    replies = rpc(tool(1, None), tool(2, {"profile": 5}), tool(3, {"profile": "claude", "bogus": 1}), tool(4, [], "end_task"),
                  {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": None},
                  {"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5, 6]
    assert all(r["result"]["isError"] for r in replies[:4])
    assert "tools" in replies[5]["result"]


def test_internal_error_keeps_request_id(monkeypatch):
    monkeypatch.setattr(mcp_server, "call", lambda *a: (_ for _ in ()).throw(AttributeError("x")))
    (reply,) = rpc({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "status", "arguments": {"profile": "c"}}})
    assert reply["id"] == 7 and reply["error"]["code"] == -32603


def test_work_dir_is_forwarded_and_stderr_warning_is_kept(monkeypatch):
    seen = []

    def main(argv):
        seen.append(argv)
        print("warning: no --work-dir", file=__import__("sys").stderr)
        print("ok")
        return 0

    monkeypatch.setattr(timetracker_log, "main", main)
    text, error = mcp_server.call("end_task", {"profile": "c", "entry_id": 3, "work_dir": "/w", "tokens_json": "{}"})
    assert seen == [["end", "c", "3", "--tokens-json", "{}", "--work-dir", "/w"]]
    assert not error and text == "ok\nwarning: no --work-dir"


def test_server_heartbeats_started_entries_after_each_call(monkeypatch):
    beats = []
    monkeypatch.setattr(timetracker_log, "start_task", lambda *a, **k: 9)
    monkeypatch.setattr(timetracker_log, "_auto_detect_tokens", lambda *a: None)
    monkeypatch.setattr(timetracker_log, "_request", lambda method, path, agent, *a: beats.append((method, path, agent)))
    monkeypatch.setattr(timetracker_log, "status_report", lambda *a, **k: {})
    monkeypatch.setattr(timetracker_log, "_close_native", lambda *a: False)
    mcp_server.RUNNING.clear()
    rpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "start_task", "arguments": {"profile": "claude", "project": "etc", "description": "x"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status", "arguments": {"profile": "claude"}}},
    )
    assert ("POST", "/api/timesheets/9/heartbeat", "claude") in beats
    mcp_server.RUNNING.clear()
