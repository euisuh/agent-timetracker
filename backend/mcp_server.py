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
WORK_DIR = {"type": "string", "description": "Directory the work happened in (token auto-detect matches sessions by it; omit and the server cwd is guessed)"}
TOOLS = {
    "start_task": ("Start a task; returns the entry id.", {"profile": PROFILE, "project": {"type": "string"}, "description": {"type": "string"}, "work_dir": WORK_DIR, "purpose": {"type": "string", "enum": ["research", "career", "business", "support"]}}, ["profile", "project", "description"]),
    "pause_task": ("Pause a running entry.", {"profile": PROFILE, "entry_id": ENTRY, "work_dir": WORK_DIR}, ["profile", "entry_id"]),
    "resume_task": ("Resume a paused entry; returns the new entry id.", {"profile": PROFILE, "entry_id": ENTRY}, ["profile", "entry_id"]),
    "end_task": ("Finish a task for good.", {"profile": PROFILE, "entry_id": ENTRY, "work_dir": WORK_DIR, "tokens_json": {"type": "string", "description": "JSON object of manual token counts"}}, ["profile", "entry_id"]),
    "heartbeat": ("Renew a running entry's lease so the stale sweep does not close it; call periodically on long tasks.", {"profile": PROFILE, "entry_id": ENTRY}, ["profile", "entry_id"]),
    "status": ("Coverage report for the last N days.", {"profile": PROFILE, "days": {"type": "integer"}}, ["profile"]),
}
PY_TYPES = {"string": str, "integer": int}


def validate(name, args):
    """Return an error string, or None when args match the tool's schema."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    _, props, required = TOOLS[name]
    for key in required:
        if key not in args:
            return f"missing argument: {key}"
    for key, value in args.items():
        if key not in props:
            return f"unknown argument: {key}"
        kind = PY_TYPES[props[key]["type"]]
        if not isinstance(value, kind) or isinstance(value, bool) or ("enum" in props[key] and value not in props[key]["enum"]):
            return f"invalid argument: {key}"
    return None


def argv_for(name, args):
    if name == "start_task":
        argv = ["start", args["profile"], args["project"], args["description"]]
        if "purpose" in args:
            argv += ["--purpose", args["purpose"]]
    elif name == "status":
        return ["status", args["profile"], "--days", str(args.get("days", 7))]
    else:
        argv = [name.removesuffix("_task"), args["profile"], str(args["entry_id"])]
        if "tokens_json" in args:
            argv += ["--tokens-json", args["tokens_json"]]
    if "work_dir" in args:
        argv += ["--work-dir", args["work_dir"]]
    return argv


def call(name, args):
    """Return (text, is_error) from running the CLI in-process."""
    if (problem := validate(name, args)) is not None:
        return f"invalid arguments: {problem}", True
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = timetracker_log.main(argv_for(name, args))
    except SystemExit as error:  # argparse exit
        return f"invalid arguments: {error!r} {err.getvalue()}".strip(), True
    except Exception as error:  # a tool bug must not kill the server
        return f"{error!r} {err.getvalue()}".strip(), True
    # Keep stderr: it carries warnings such as the cwd token-detection fallback.
    return "\n".join(part for part in (out.getvalue().strip(), err.getvalue().strip()) if part), code != 0


RUNNING = {}  # entry_id -> profile, for entries this server started; beaten after every tool call


def _track_and_beat(name, args, text, is_error):
    """Heartbeat entries this server started so a model that forgets the tool is not auto-closed."""
    if not is_error and isinstance(args, dict):
        if name in ("pause_task", "end_task"):
            RUNNING.pop(args.get("entry_id"), None)
        elif name in ("start_task", "resume_task") and text.split("\n")[0].strip().isdigit():
            if name == "resume_task":
                RUNNING.pop(args.get("entry_id"), None)
            RUNNING[int(text.split("\n")[0])] = args["profile"]
    for entry_id, profile in list(RUNNING.items()):
        if name == "heartbeat" and args.get("entry_id") == entry_id:
            continue
        if call("heartbeat", {"profile": profile, "entry_id": entry_id})[1]:
            RUNNING.pop(entry_id, None)  # closed or lease expired: stop beating


def handle(message):
    method, ident = message.get("method"), message.get("id")
    if ident is None:  # notification
        return None
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "timetracker", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, "required": r}} for n, (d, p, r) in TOOLS.items()]}
    elif method == "tools/call":
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if params.get("name") not in TOOLS:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Unknown tool"}}
        text, is_error = call(params["name"], params.get("arguments", {}))
        _track_and_beat(params["name"], params.get("arguments", {}), text, is_error)
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                reply = handle(message)
            except Exception as error:
                reply = {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32603, "message": repr(error)}}
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
