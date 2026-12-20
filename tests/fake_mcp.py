"""A minimal stdio MCP server for the tests. Counts its starts in $FAKE_MCP_STARTS."""

import json
import os
import sys

if os.environ.get("FAKE_MCP_STARTS"):
    with open(os.environ["FAKE_MCP_STARTS"], "a") as f:
        f.write("start\n")

TOOLS = [
    {"name": "fetch", "description": "Fetch a URL.", "inputSchema": {
        "type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "git-status", "description": "Status.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "boom", "description": "Fails.", "inputSchema": {"type": "object", "properties": {}}},
]


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    msg = json.loads(line)
    rid, method, params = msg.get("id"), msg.get("method"), msg.get("params", {})
    if rid is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "method": "ping", "id": "srv-1"})       # a server request mid-handshake
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": params["protocolVersion"]}})
    elif method == "tools/list":
        page = 1 if params.get("cursor") else 0
        result = {"tools": TOOLS[:2]} | {"nextCursor": "p2"} if not page else {"tools": TOOLS[2:]}
        send({"jsonrpc": "2.0", "id": rid, "result": result})
    elif method == "tools/call":
        name, args = params["name"], params["arguments"]
        if name == "boom":
            error = {"isError": True, "content": [{"type": "text", "text": "bad"}]}
            send({"jsonrpc": "2.0", "id": rid, "result": error})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                {"type": "text", "text": f"{name} {json.dumps(args)}"}, {"type": "image", "data": "x"}]}})
