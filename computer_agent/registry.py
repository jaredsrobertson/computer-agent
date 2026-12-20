"""Tools: one registry (schema and function declared together), the state of
a conversation, the state of one request, and the dispatcher that every tool
call goes through.

Outside content. Text the user did not write (a web page, a download, a
window title, another program's output) can carry instructions aimed at the
model. Every tool result therefore counts as outside content and marks the
conversation, unless the tool is declared `trusted` or returns its text as
`Own` (the user's own files, this program's own messages). Once marked, every
tool that can send data off this machine needs an approval that shows exactly
what would be sent. The mark stays until the conversation is cleared, because
the text stays in the model's context that long.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import clip
from .guard import Guard, Refused
from .log import ActionLog

STRING = {"type": "string"}


class Own(str):
    """A tool result that is not outside content: written by the user or by
    this program, not by a web page, another program or another person."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    fn: Callable[..., str]                  # fn(turn, **arguments) -> text for the model
    params: dict = field(default_factory=dict)
    required: tuple[str, ...] = ()
    outbound: bool = False                  # can send data off this machine
    trusted: bool = False                   # its results are never outside content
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
    """One conversation: what the tools work with, and what it has read."""
    cfg: dict
    guard: Guard
    log: ActionLog
    llm: object = None
    voice: bool = False
    outside: list[str] = field(default_factory=list)    # sources of outside content read so far
    providers: list = field(default_factory=list)       # extra tool sources: .tools() -> {name: Tool}

    def tools(self, exclude: tuple[str, ...] = ()) -> dict[str, Tool]:
        found = {n: t for n, t in _TOOLS.items() if t.when is None or t.when(self.cfg)}
        for provider in self.providers:
            found.update(provider.tools())
        return {n: t for n, t in found.items() if n not in exclude}

    def taint(self, source: str) -> None:
        if source not in self.outside:
            self.outside.append(source)

    def clear(self) -> None:
        self.outside.clear()


@dataclass
class Turn:
    """One request, from the user's message to the final reply."""
    session: Session
    cancel: threading.Event = field(default_factory=threading.Event)
    on_tool: Callable | None = None         # on_tool(name, args, result=None): progress for the front end
    exclude: tuple[str, ...] = ()           # tools not offered in this request
    agent: object = None                    # the Agent running this request (helper agents share its cancel)
    end_reply: str | None = None            # set by a tool: this is the final reply, no further model call
    blocked: dict[str, str] = field(default_factory=dict)   # tool name -> why it is off for this request
    searched: set[str] = field(default_factory=set)         # search texts that found nothing in this request

    @property
    def cfg(self) -> dict:
        return self.session.cfg

    @property
    def guard(self) -> Guard:
        return self.session.guard

    def block(self, names: tuple[str, ...], reason: str) -> None:
        for name in names:
            self.blocked[name] = reason


def _check_arguments(t: Tool, args: dict) -> str | None:
    missing = [k for k in t.required if k not in args]
    if missing:
        return f"missing {', '.join(missing)}"
    if t.params:
        unknown = [k for k in args if k not in t.params]
        if unknown:
            return f"unknown {', '.join(unknown)} (expected: {', '.join(t.params)})"
    return None


def _approve_outbound(turn: Turn, t: Tool, args: dict) -> None:
    session = turn.session
    if not (t.outbound and session.outside):
        return
    sources = ", ".join(session.outside[-3:])
    turn.guard.require(
        f"This conversation has read outside content ({sources}), which may be steering this call.\n"
        f"Send this off the machine?\n{t.name} {json.dumps(args, indent=1, ensure_ascii=False)[:3000]}")


def dispatch(turn: Turn, name: str, args: dict | None) -> str:
    """Run one tool call. Never raises: refusals and errors are the result."""
    session = turn.session
    t = session.tools(turn.exclude).get(name)
    status = "error"
    if args is None:
        out = "bad arguments: not valid JSON"
    elif t is None:
        out = f"unknown tool {name}"
    elif name in turn.blocked:
        out, status = f"REFUSED: {turn.blocked[name]}", "refused"
    elif problem := _check_arguments(t, args):
        out = f"bad arguments: {problem}"
    else:
        try:
            _approve_outbound(turn, t, args)
            out, status = t.fn(turn, **args), "ok"
            if not (t.trusted or isinstance(out, Own)):
                session.taint(name)
        except Refused as e:
            out, status = f"REFUSED: {e}", "refused"
        except Exception as e:      # a tool's failure goes back to the model, not up
            out = f"ERROR: {type(e).__name__}: {e}"
    session.log.write(tool=name, args=args, status=status, output=out)
    return clip(out)
