"""Test helpers: a scripted model server and a config in a temporary home."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from computer_agent import config
from computer_agent.guard import Guard
from computer_agent.log import ActionLog
from computer_agent.registry import Session


def text(content: str) -> list[dict]:
    """Stream events for a plain text reply, in two pieces."""
    half = len(content) // 2
    return [{"content": content[:half]}, {"content": content[half:]}]


def call(name: str, args: dict, index: int = 0) -> list[dict]:
    """Stream events for one tool call, arguments split across two events."""
    raw = json.dumps(args)
    return [{"tool_calls": [{"index": index, "id": f"c{index}", "function": {"name": name, "arguments": raw[:3]}}]},
            {"tool_calls": [{"index": index, "function": {"arguments": raw[3:]}}]}]


class FakeServer:
    """Answers /v1/chat/completions with the next scripted reply (a list of
    stream deltas) and records every request body and GET path. Model m-a
    reports an 8192-token context; prompt_tokens, when set, is sent as the
    stream's usage."""

    def __init__(self, replies: list[list[dict]] | None = None):
        self.replies = list(replies or [])
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.prompt_tokens: int | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body: bytes, kind: str = "application/json"):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.paths.append(self.path)
                if self.path == "/upstream/m-a/props":
                    self._send(json.dumps({"default_generation_settings": {"n_ctx": 8192}}).encode())
                elif self.path == "/v1/models":
                    self._send(json.dumps({"data": [{"id": "m-b"}, {"id": "m-a"}]}).encode())
                elif self.path == "/running":
                    self._send(json.dumps({"running": [{"model": "m-a", "state": "ready"}]}).encode())
                else:
                    self.send_error(404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                if not outer.replies:
                    return self.send_error(500, "no scripted reply left")
                deltas = outer.replies.pop(0)
                if not body.get("stream"):
                    content = "".join(d.get("content", "") for d in deltas)
                    return self._send(json.dumps({"choices": [{"message": {"content": content}}]}).encode())
                lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
                if outer.prompt_tokens:
                    usage = {"choices": [], "usage": {"prompt_tokens": outer.prompt_tokens}}
                    lines.append(f"data: {json.dumps(usage)}\n\n")
                self._send("".join(lines + ["data: [DONE]\n\n"]).encode(), "text/event-stream")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def make_cfg(home: Path, **over) -> dict:
    """Defaults plus two readable folders inside `home`: cfgdir and docs."""
    cfg = config.load(home / "no-such-config-dir")
    for d in ("cfgdir", "docs", "state"):
        (home / d).mkdir(exist_ok=True)
    config.merge(cfg, {
        "llm": {"model": "m-a"},
        "files": {"roots": [str(home / "cfgdir"), str(home / "docs")]},
        "log": {"dir": str(home / "state")},
    })
    return config.merge(cfg, over)


def make_session(cfg: dict) -> Session:
    return Session(cfg, Guard(cfg), ActionLog(cfg))


def pdf(text: str) -> bytes:
    """A one-page PDF with `text` on it (enough for pdftotext)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out
