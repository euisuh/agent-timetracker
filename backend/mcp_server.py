"""Minimal stdio MCP server exposing the time-tracker CLI as tools.

Zero dependencies: newline-delimited JSON-RPC 2.0 on stdin/stdout. Every tool
runs the same code path as `python3 backend/timetracker_log.py <command>`, so
token auto-detection, identity checks and credentials behave identically.
"""
import contextlib
import io
import json
import sys

import timetracker_log

PROFILE = {"type": "string", "description": "Agent profile name (API username)"}
ENTRY = {"type": "integer", "description": "Timesheet entry id returned by start/resume"}
TOOLS = {
    "start_task": ("Start a task; returns the entry id.", {"profile": PROFILE, "project": {"type": "string"}, "description": {"type": "string"}}, ["profile", "project", "description"]),
    "pause_task": ("Pause a running entry.", {"profile": PROFILE, "entry_id": ENTRY}, ["profile", "entry_id"]),
    "resume_task": ("Resume a paused entry; returns the new entry id.", {"profile": PROFILE, "entry_id": ENTRY}, ["profile", "entry_id"]),
    "end_task": ("Finish a task for good.", {"profile": PROFILE, "entry_id": ENTRY}, ["profile", "entry_id"]),
    "status": ("Coverage report for the last N days.", {"profile": PROFILE, "days": {"type": "integer"}}, ["profile"]),
}


def argv_for(name, args):
    if name == "start_task":
        return ["start", args["profile"], args["project"], args["description"]]
    if name == "status":
        return ["status", args["profile"], "--days", str(args.get("days", 7))]
    return [name.removesuffix("_task"), args["profile"], str(args["entry_id"])]


def call(name, args):
    """Return (text, is_error) from running the CLI in-process."""
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = timetracker_log.main(argv_for(name, args))
    except (SystemExit, KeyError) as error:  # argparse exit or missing argument
        return f"invalid arguments: {error!r} {err.getvalue()}".strip(), True
    return (out.getvalue() or err.getvalue()).strip(), code != 0


def handle(message):
    method, ident = message.get("method"), message.get("id")
    if ident is None:  # notification
        return None
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "timetracker", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, "required": r}} for n, (d, p, r) in TOOLS.items()]}
    elif method == "tools/call":
        params = message.get("params", {})
        if params.get("name") not in TOOLS:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Unknown tool"}}
        text, is_error = call(params["name"], params.get("arguments", {}))
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except (ValueError, AttributeError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
