"""Model client for an OpenAI-compatible server (llama-swap in front of
llama.cpp's llama-server). Standard library only.

    chat      streamed chat completion, with tools
    look      one question about an image
    load      have the server load the model
    n_ctx     the model's context size, as its server reports it
    models    names the server offers
    running   names loaded right now (llama-swap)
"""

from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import quote


class LLMError(Exception):
    pass


@dataclass
class Call:
    id: str
    name: str
    raw: str = ""                   # arguments as the model wrote them

    @property
    def args(self) -> dict | None:
        """Parsed arguments; None when the model's JSON is broken."""
        if not self.raw.strip():
            return {}
        try:
            value = json.loads(self.raw)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    def message(self) -> dict:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.raw or "{}"}}


@dataclass
class Reply:
    content: str = ""
    calls: list[Call] = field(default_factory=list)
    thought: int = 0                # characters of hidden thinking the server sent
    prompt_tokens: int = 0          # the request's size in tokens, as the server counted it (0: not sent)

    def message(self) -> dict:
        msg: dict = {"role": "assistant", "content": self.content}
        if self.calls:
            msg["tool_calls"] = [c.message() for c in self.calls]
        return msg


class LLM:
    def __init__(self, cfg: dict):
        llm = cfg["llm"]
        self.url = llm["url"].rstrip("/")
        self.model = llm["model"]
        self.think = bool(llm.get("think", False))
        self.timeout = float(llm.get("timeout", 600))
        self.params = dict(llm.get("params", {}))
        self.context = int(llm.get("context", 16384))      # when the server does not say
        self._n_ctx: dict[str, int] = {}

    # --- transport ------------------------------------------------------------
    def _open(self, path: str, body: dict | None = None, timeout: float | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace").strip()[:400]
            raise LLMError(f"{self.url}{path}: HTTP {e.code} {detail}") from e
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise LLMError(f"cannot reach the model server at {self.url}: {reason}") from e

    def _json(self, path: str, body: dict | None = None, timeout: float | None = None):
        with self._open(path, body, timeout) as r:
            return json.load(r)

    @staticmethod
    def _events(response) -> Iterator[dict]:
        """Stream events up to [DONE]. A broken line or a stream that stops
        short (model unloaded mid-reply) is an error, not a finished reply."""
        try:
            for line in response:
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    return
                yield json.loads(payload)
        except (ValueError, OSError, http.client.HTTPException) as e:
            raise LLMError(f"the model's reply broke off ({type(e).__name__}: {e})") from e
        raise LLMError("the model's reply ended early (model unloaded or server restarted?)")

    # --- chat -----------------------------------------------------------------
    def _body(self, messages: list, tools: list | None, model: str | None, think: bool | None) -> dict:
        body: dict = {**self.params, "model": model or self.model, "messages": messages}
        if tools:
            body["tools"] = tools
        if not (self.think if think is None else think):
            # llama-server passes this to the chat template (Qwen3 and others).
            body["chat_template_kwargs"] = {"enable_thinking": False}
        return body

    def chat(self, messages: list, tools: list | None = None, *, model: str | None = None,
             think: bool | None = None, on_text: Callable[[str], None] | None = None, cancel=None) -> Reply:
        """Streamed completion. Text goes to on_text as it arrives; thinking
        text is counted, never shown and never kept."""
        body = self._body(messages, tools, model, think) | {"stream": True,
                                                            "stream_options": {"include_usage": True}}
        reply = Reply()
        calls: dict[int, Call] = {}
        with self._open("/v1/chat/completions", body) as response:
            for event in self._events(response):
                if "error" in event:
                    raise LLMError(str(event["error"])[:400])
                if usage := event.get("usage"):
                    reply.prompt_tokens = int(usage.get("prompt_tokens") or 0)
                choices = event.get("choices") or [{}]
                delta = choices[0].get("delta") or {}
                reply.thought += len(delta.get("reasoning_content") or "")
                if text := delta.get("content"):
                    reply.content += text
                    if on_text:
                        on_text(text)
                for part in delta.get("tool_calls") or []:
                    fn = part.get("function") or {}
                    call = calls.setdefault(part.get("index", 0), Call(id="", name=""))
                    call.id = part.get("id") or call.id
                    call.name = fn.get("name") or call.name
                    call.raw += fn.get("arguments") or ""
                if cancel is not None and cancel.is_set():
                    break
        reply.calls = [c for _, c in sorted(calls.items()) if c.name]
        for n, call in enumerate(reply.calls):
            call.id = call.id or f"call_{n}"
        return reply

    def look(self, image, question: str, model: str | None = None) -> str:
        """Ask a vision model about an image file. Fails with LLMError when the
        model cannot take images."""
        kind = mimetypes.guess_type(str(image))[0] or "image/png"
        url = f"data:{kind};base64,{base64.b64encode(open(image, 'rb').read()).decode()}"
        content = [{"type": "text", "text": question}, {"type": "image_url", "image_url": {"url": url}}]
        body = self._body([{"role": "user", "content": content}], None, model, False)
        data = self._json("/v1/chat/completions", body)
        return (data["choices"][0]["message"].get("content") or "").strip()

    # --- the rest -------------------------------------------------------------
    def n_ctx(self, model: str | None = None) -> int:
        """Context size of `model`, asked once from its llama-server (through
        llama-swap's /upstream/<model>/, which loads it if needed, or the
        server itself); [llm].context when neither answers."""
        model = model or self.model
        if model not in self._n_ctx:
            found = None
            for path in (f"/upstream/{quote(model, safe='')}/props", "/props"):
                try:
                    props = self._json(path)
                except (LLMError, ValueError):
                    continue
                found = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
                if found:
                    break
            self._n_ctx[model] = int(found or self.context)
        return self._n_ctx[model]

    def load(self) -> None:
        """Have llama-swap load the model, unless it is loaded: called at the
        wake word, so it loads while the user still speaks. A failure shows up
        with the request itself."""
        try:
            if self.model not in self.running():
                self._open(f"/upstream/{quote(self.model, safe='')}/health").close()
        except LLMError:
            pass

    def models(self) -> list[str]:
        return sorted(m["id"] for m in self._json("/v1/models", timeout=10).get("data", []))

    def running(self) -> list[str]:
        """Models loaded right now. Empty when the server has no such list."""
        try:
            items = self._json("/running", timeout=10).get("running", [])
        except (LLMError, ValueError):
            return []
        return [i.get("model", "") if isinstance(i, dict) else str(i) for i in items]
