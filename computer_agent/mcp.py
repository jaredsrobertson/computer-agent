"""MCP client: stdio servers from [mcp.servers.<name>], offered as tools named
mcp_<server>_<tool>.

A server starts on its first call, not at launch: its tool list is cached
(~/.cache/computer-agent/mcp-<name>.json, keyed by the server's settings), so
`agent` starts fast. Without a cache entry the server is started once to list
its tools. `agent --mcp` lists the servers and refreshes the cache.

Every result is outside content. A server marked `outbound` (default) can send
data off the machine, so after outside content its calls need approval; with
`confirm` every call does.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

from .config import HOME, xpath
from .registry import Tool, Turn

PROTOCOL = "2025-06-18"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or HOME / ".cache") / "computer-agent"


class Server:
    """One stdio server: newline-delimited JSON-RPC on the child's stdin and
    stdout. Calls are synchronous; a reader thread routes replies by id."""

    def __init__(self, name: str, spec: dict, log_dir: Path):
        self.name, self.spec = name, spec
        self.timeout = float(spec.get("timeout", 60))
        argv = [os.path.expanduser(str(x)) for x in [spec["command"], *spec.get("args", [])]]
        env = {**os.environ, **{k: str(v) for k, v in spec.get("env", {}).items()}}
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log = log_dir / f"mcp-{name}.log"
        with open(self.log, "ab") as err:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                         env=env, cwd=HOME, start_new_session=True)
        self.lock, self.next_id, self.waiting = threading.Lock(), 0, {}
        threading.Thread(target=self._read, daemon=True).start()
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "computer-agent", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, msg: dict) -> None:
        with self.lock:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            self.proc.stdin.flush()

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:         # a request from the server (ping, roots, sampling)
                reply = {"result": {}} if msg["method"] == "ping" else \
                    {"error": {"code": -32601, "message": "not supported by this client"}}
                self._send({"jsonrpc": "2.0", "id": msg["id"], **reply})
            elif msg.get("id") in self.waiting:
                self.waiting[msg["id"]].put(msg)
        for q in list(self.waiting.values()):
            q.put({"error": {"message": f"server exited ({self.proc.poll()})"}})

    def request(self, method: str, params: dict) -> dict:
        with self.lock:
            self.next_id += 1
            rid = self.next_id
        q = self.waiting[rid] = queue.Queue()
        try:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited ({self.proc.returncode}); see {self.log}")
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            end = time.monotonic() + self.timeout
            while True:
                try:
                    msg = q.get(timeout=0.5)
                    break
                except queue.Empty:
                    if self.proc.poll() is not None:
                        raise RuntimeError(f"server exited ({self.proc.returncode}); see {self.log}") from None
                    if time.monotonic() > end:
                        self._send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                    "params": {"requestId": rid, "reason": "timeout"}})
                        raise RuntimeError(f"{method} timed out after {self.timeout:.0f} s") from None
        finally:
            self.waiting.pop(rid, None)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", str(msg["error"])))
        return msg.get("result", {})

    def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        while True:
            r = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools += r.get("tools", [])
            cursor = r.get("nextCursor")
            if not cursor:
                return tools

    def call(self, tool: str, args: dict) -> str:
        r = self.request("tools/call", {"name": tool, "arguments": args})
        out = []
        for c in r.get("content", []):
            if c.get("type") == "text":
                out.append(c["text"])
            elif c.get("type") == "resource":
                res = c.get("resource", {})
                out.append(res.get("text") or f"[resource {res.get('uri')}]")
            else:
                out.append(f"[{c.get('type')} content]")
        if not out and r.get("structuredContent") is not None:
            out.append(json.dumps(r["structuredContent"]))
        text = "\n".join(out) or "(no output)"
        return f"ERROR: {text}" if r.get("isError") else text

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _key(spec: dict) -> str:
    return hashlib.sha256(json.dumps({k: spec.get(k) for k in ("command", "args", "env")},
                                     sort_keys=True).encode()).hexdigest()[:16]


class Hub:
    """The enabled servers of a config: a tool provider for Session."""

    def __init__(self, cfg: dict, cache: Path = CACHE):
        self.cfg, self.cache = cfg, cache
        self.log_dir = xpath(cfg["log"]["dir"])
        self.specs = {n: s for n, s in cfg.get("mcp", {}).get("servers", {}).items()
                      if s.get("enabled") and s.get("command")}
        self.running: dict[str, Server] = {}
        self.listed: dict[str, list[dict]] = {}
        self.errors: dict[str, str] = {}
        self._tools: dict[str, Tool] | None = None
        atexit.register(self.close)

    # --- servers and their tool lists ------------------------------------------
    def server(self, name: str) -> Server:
        if name not in self.running:
            self.running[name] = Server(name, self.specs[name], self.log_dir)
        return self.running[name]

    def _cache_file(self, name: str) -> Path:
        return self.cache / f"mcp-{name}.json"

    def tool_list(self, name: str, refresh: bool = False) -> list[dict]:
        spec, f = self.specs[name], self._cache_file(name)
        if not refresh:
            try:
                data = json.loads(f.read_text())
                if data.get("key") == _key(spec):
                    return data["tools"]
            except (OSError, ValueError, KeyError):
                pass
        tools = self.server(name).list_tools()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"key": _key(spec), "tools": tools}))
        return tools

    # --- as tools -----------------------------------------------------------------
    def tools(self) -> dict[str, Tool]:
        if self._tools is None:
            self._tools = {}
            for name, spec in self.specs.items():
                try:
                    listed = self.tool_list(name)
                except Exception as e:          # a broken server must not stop the agent
                    self.errors[name] = str(e)
                    continue
                allow = set(spec.get("tools", []))
                for t in listed:
                    if allow and t["name"] not in allow:
                        continue
                    full = re.sub(r"[^A-Za-z0-9_]", "_", f"mcp_{name}_{t['name']}")[:64]
                    self._tools[full] = self._tool(full, name, spec, t)
        return self._tools

    def _tool(self, full: str, server: str, spec: dict, t: dict) -> Tool:
        schema = t.get("inputSchema") or {"type": "object", "properties": {}}

        def run(turn: Turn, **args) -> str:
            if spec.get("confirm", True):
                turn.guard.require(f"MCP {server}: {t['name']} {json.dumps(args, ensure_ascii=False)[:2000]}")
            return self.server(server).call(t["name"], args)

        return Tool(full, f"[{server}] " + (t.get("description") or "")[:600], run,
                    schema.get("properties", {}), tuple(schema.get("required", [])),
                    outbound=bool(spec.get("outbound", True)))

    def close(self) -> None:
        for s in self.running.values():
            s.close()
        self.running.clear()
