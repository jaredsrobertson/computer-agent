"""Tools: one registry (schema and function declared together), the state of
a conversation, the state of one request, and the dispatcher that every tool
call goes through."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import clip
from .guard import Guard, Refused
from .log import ActionLog

STRING = {"type": "string"}
FAILED = ("REFUSED", "ERROR", "bad arguments", "unknown tool")       # how a failed call's result starts


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    fn: Callable[..., str]                  # fn(turn, **arguments) -> text for the model
    params: dict = field(default_factory=dict)
    required: tuple[str, ...] = ()
    when: Callable[[dict], bool] | None = None      # offered only if when(cfg)
    hint: str | Callable[[dict], str] = ""          # a line for the system prompt

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": list(self.required)}}}


_TOOLS: dict[str, Tool] = {}


def tool(name: str, description: str, params: dict | None = None, required: tuple[str, ...] = (), **flags):
    """Register the decorated function as a tool."""
    def register(fn):
        _TOOLS[name] = Tool(name, description, fn, params or {}, tuple(required), **flags)
        return fn
    return register


@dataclass
class Session:
    """One conversation: what the tools work with."""
    cfg: dict
    guard: Guard
    log: ActionLog
    llm: object = None
    providers: list = field(default_factory=list)       # extra tool sources: .tools() -> {name: Tool}

    def tools(self) -> dict[str, Tool]:
        found = {n: t for n, t in _TOOLS.items() if t.when is None or t.when(self.cfg)}
        for provider in self.providers:
            found.update(provider.tools())
        return found


@dataclass
class Turn:
    """One request, from the user's message to the final reply."""
    session: Session
    cancel: threading.Event = field(default_factory=threading.Event)
    on_tool: Callable | None = None         # on_tool(name, args, result=None): progress for the front end
    end_reply: str | None = None            # set by a tool: this is the final reply, no further model call
    searched: set[str] = field(default_factory=set)         # search texts that found nothing in this request

    @property
    def cfg(self) -> dict:
        return self.session.cfg

    @property
    def guard(self) -> Guard:
        return self.session.guard


def _check_arguments(t: Tool, args: dict) -> str | None:
    missing = [k for k in t.required if k not in args]
    if missing:
        return f"missing {', '.join(missing)}"
    if t.params:
        unknown = [k for k in args if k not in t.params]
        if unknown:
            return f"unknown {', '.join(unknown)} (expected: {', '.join(t.params)})"
    return None


def dispatch(turn: Turn, name: str, args: dict | None) -> str:
    """Run one tool call. Never raises: refusals and errors are the result."""
    session = turn.session
    t = session.tools().get(name)
    status = "error"
    if args is None:
        out = "bad arguments: not valid JSON"
    elif t is None:
        out = f"unknown tool {name}"
    elif problem := _check_arguments(t, args):
        out = f"bad arguments: {problem}"
    else:
        try:
            out, status = t.fn(turn, **args), "ok"
        except Refused as e:
            out, status = f"REFUSED: {e}", "refused"
        except Exception as e:      # a tool's failure goes back to the model, not up
            out = f"ERROR: {type(e).__name__}: {e}"
    # The log keeps what was asked, not what came back: results can be file or PDF text.
    session.log.write(tool=name, args=args, status=status, **({} if status == "ok" else {"error": out[:300]}))
    return clip(out)
