"""The agent loop: one request in, model and tool rounds, one reply out."""

from __future__ import annotations

import re
import sys
import threading
from collections.abc import Callable

from . import prompt
from .llm import LLM
from .registry import Session, Turn, dispatch

KEEP_MESSAGES = 60

PLAN = "\n\n(This request has several parts. Plan them, then do every part with tools before you answer.)"
SELF_CHECK = ("(Self-check: compare each part of my request with the tool results above. If a part is not done "
              "or failed without being reported, do it now with tools. Then give the final answer in one or two "
              "sentences.)")
CONTINUE = "(Continue: finish the remaining steps of my request with tools, then answer in one or two sentences.)"
NO_ANSWER = "Sorry, the model gave no answer. Please ask again."
TOO_MANY = "Stopped: too many tool steps for one request."

_STEP_SPLIT = re.compile(r"\b(?:and then|then|after that|afterwards|also|plus)\b|[,;]|\band\b", re.I)


def multi_step(text: str) -> bool:
    """Two or more actions in one request ("switch to nord and open the
    battery panel"). A cheap guess; a wrong yes costs one self-check round."""
    return len([p for p in _STEP_SPLIT.split(text) if len(p.split()) >= 2]) >= 2


def note(text: str) -> None:
    print(f"\033[2m[agent] {text}\033[0m", file=sys.stderr)


class Agent:
    """session=None: plain chat, no tools.
    system: a fixed system prompt (helper agents); exclude: tools not offered."""

    def __init__(self, llm: LLM, session: Session | None, *, system: str | None = None,
                 exclude: tuple[str, ...] = (), max_steps: int | None = None):
        self.llm, self.session = llm, session
        self.system, self.exclude = system, tuple(exclude)
        self.max_steps = max_steps
        self.cancel = threading.Event()     # set from outside: stop after the current chunk or tool
        self.messages: list[dict] = [self._system()]

    def _system(self) -> dict:
        if self.system:
            text = self.system
        elif self.session is None:
            text = prompt.CHAT
        else:
            text = prompt.agent(self.session.cfg, self.session.tools(self.exclude))
        return {"role": "system", "content": text}

    def reset(self) -> None:
        """Forget the conversation, and with it what it has read."""
        self.messages = [self._system()]
        if self.session is not None:
            self.session.clear()

    def _trim(self) -> None:
        if len(self.messages) <= KEEP_MESSAGES:
            return
        rest = self.messages[-KEEP_MESSAGES:]
        while rest and rest[0]["role"] != "user":
            rest.pop(0)
        self.messages = [self.messages[0], *rest]

    def ask(self, text: str, on_tool: Callable | None = None, on_text: Callable[[str], None] | None = None) -> str:
        """One request. Reply text streams to on_text(piece); returns the reply.
        If it is interrupted or fails, the conversation is as it was before:
        a half-finished exchange would confuse every later request."""
        self._trim()
        mark = len(self.messages)
        try:
            return self._ask(text, on_tool, on_text)
        except BaseException:
            del self.messages[mark:]
            raise

    def _ask(self, text: str, on_tool: Callable | None = None, on_text: Callable[[str], None] | None = None) -> str:
        """The request itself; ask() guards the history around it."""
        self.cancel.clear()
        self.messages[0] = self._system()       # current time, current tools
        self.messages.append({"role": "user", "content": text})
        if self.session is None:
            reply = self.llm.chat(self.messages, on_text=on_text, cancel=self.cancel)
            self.messages.append(reply.message())
            return reply.content.strip()

        cfg = self.session.cfg
        turn = Turn(self.session, cancel=self.cancel, on_tool=on_tool, exclude=self.exclude, agent=self)
        schemas = [t.schema() for t in self.session.tools(self.exclude).values()]
        # Plan and self-check, only for multi-step requests and not in helper
        # agents. The first answer is held back then, so nothing is said twice.
        check = self.system is None and cfg.get("agent", {}).get("self_check", True) and multi_step(text)
        if check:
            self.messages[-1] = {"role": "user", "content": text + PLAN}
        used_tools = nudged = False

        for step in range(self.max_steps or cfg["llm"]["max_steps"]):
            reply = self.llm.chat(self.messages, schemas, on_text=None if check else on_text, cancel=self.cancel)
            content, calls, cancelled = reply.content, reply.calls, self.cancel.is_set()

            if check and not calls and not cancelled:
                check = False
                if used_tools:
                    self.messages += [reply.message(), {"role": "user", "content": SELF_CHECK}]
                    note("self-check")
                    continue
                if on_text and content:         # answered without tools: nothing to check, say it now
                    on_text(content)
            if not calls and not content.strip() and not cancelled and step > 0 and not nudged:
                # Some models end with an empty turn after a tool result (all of
                # it went into hidden thinking). Ask once instead of going silent.
                nudged = True
                note("empty reply after a tool; asking the model to continue")
                self.messages.append({"role": "user", "content": CONTINUE})
                continue

            self.messages.append(reply.message())
            if not calls or cancelled:
                if not content.strip() and not cancelled:
                    content = NO_ANSWER
                    if on_text:
                        on_text(content)
                return content.strip()

            for call in calls:
                if self.cancel.is_set():
                    out = "cancelled by the user"
                else:
                    args = call.args
                    if on_tool:
                        on_tool(call.name, args or {})
                    out = dispatch(turn, call.name, args)
                    if on_tool and out.startswith(("REFUSED", "ERROR", "bad arguments", "unknown tool")):
                        on_tool(call.name, args or {}, result=out)
                self.messages.append({"role": "tool", "tool_call_id": call.id, "content": out})
            used_tools = True
            if self.cancel.is_set():
                return ""
            if turn.end_reply:
                self.messages.append({"role": "assistant", "content": turn.end_reply})
                if on_text:
                    on_text(turn.end_reply)
                return turn.end_reply
        if on_text:
            on_text(TOO_MANY)
        return TOO_MANY
