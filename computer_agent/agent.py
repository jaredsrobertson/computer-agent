"""The agent loop: one request in, model and tool rounds, one reply out."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable

from . import direct, prompt
from .llm import LLM
from .registry import FAILED, Session, Turn, dispatch

CHARS_PER_TOKEN = 3.0       # until the server has reported a real count; low on purpose
REPLY_SHARE = 0.25          # part of the context kept free for the reply
CUT_NOTE = "\n…[cut to save context; run the tool again if this is needed]"

SELF_CHECK = ("(Self-check: compare each part of my request with the tool results above. If a part is not done "
              "or failed without being reported, do it now with tools. Then give the final answer in one or two "
              "sentences.)")
CONTINUE = "(Continue: finish the remaining steps of my request with tools, then answer in one or two sentences.)"
NO_ANSWER = "Sorry, the model gave no answer. Please ask again."
TOO_MANY = "Stopped: too many tool steps for one request."


def note(text: str) -> None:
    print(f"\033[2m[agent] {text}\033[0m", file=sys.stderr)


def size(messages: list, schemas: list) -> int:
    return len(json.dumps(messages, ensure_ascii=False)) + len(json.dumps(schemas))


def fit(messages: list, schemas: list, context_tokens: int, request: dict | None = None,
        chars_per_token: float = CHARS_PER_TOKEN) -> int:
    """Shrink `messages` in place until they fit the model's context: first
    old tool results (cut to their first lines), then whole old exchanges.
    The system prompt and `request` (the user message this request started
    with; default: the last user message) and everything after it up to the
    newest two messages are never dropped. Returns how many messages were cut
    or dropped."""
    limit = int(context_tokens * (1 - REPLY_SHARE) * chars_per_token)
    current = next((i for i, m in enumerate(messages) if m is request), None)
    if current is None:
        current = max(i for i, m in enumerate(messages) if m["role"] == "user")
    changed = 0
    for i, m in enumerate(messages):            # oldest results first, the newest two stay whole
        if size(messages, schemas) <= limit:
            return changed
        if m["role"] == "tool" and i < len(messages) - 2 and len(m["content"]) > 400:
            m["content"] = m["content"][:300] + CUT_NOTE
            changed += 1
    while size(messages, schemas) > limit and current > 1:
        end = next(i for i in range(2, current + 1) if messages[i]["role"] == "user")
        del messages[1:end]                     # one old exchange: user message up to the next one
        current -= end - 1
        changed += end - 1
    return changed


class Agent:
    """session=None: plain chat, no tools."""

    def __init__(self, llm: LLM, session: Session | None):
        self.llm, self.session = llm, session
        self.cancel = threading.Event()     # set from outside: stop after the current chunk or tool
        self.chars_per_token = CHARS_PER_TOKEN
        self.messages: list[dict] = [self._system()]

    def _system(self) -> dict:
        text = prompt.CHAT if self.session is None else prompt.agent(self.session.cfg, self.session.tools())
        return {"role": "system", "content": text}

    def reset(self) -> None:
        """Forget the conversation."""
        self.messages = [self._system()]

    def ask(self, text: str, on_tool: Callable | None = None, on_text: Callable[[str], None] | None = None) -> str:
        """One request. Reply text streams to on_text(piece); returns the reply.
        If it is interrupted or fails, the conversation is as it was before:
        a half-finished exchange would confuse every later request."""
        before = [dict(m) for m in self.messages]       # fit() edits messages in place
        try:
            return self._ask(text, on_tool, on_text)
        except BaseException:
            self.messages = before
            raise

    def _chat(self, schemas: list, request: dict, on_text) -> object:
        context = self.llm.n_ctx()
        dropped = fit(self.messages, schemas, context, request, self.chars_per_token)
        if dropped:
            note(f"context nearly full: shortened {dropped} older message(s)")
        sent = size(self.messages, schemas)
        reply = self.llm.chat(self.messages, schemas or None, on_text=on_text, cancel=self.cancel)
        if reply.prompt_tokens:                 # the server's count: budget with the real ratio from now on
            self.chars_per_token = min(6.0, max(2.0, sent / reply.prompt_tokens))
        return reply

    def _ask(self, text: str, on_tool: Callable | None, on_text: Callable[[str], None] | None) -> str:
        self.cancel.clear()
        self.messages[0] = self._system()       # current tools; the date changes it once a day
        request = {"role": "user", "content": prompt.stamp(text)}
        self.messages.append(request)
        if self.session is None:
            reply = self._chat([], request, on_text)
            self.messages.append(reply.message())
            return reply.content.strip()

        cfg = self.session.cfg
        turn = Turn(self.session, cancel=self.cancel, on_tool=on_tool)
        if cfg.get("agent", {}).get("direct", True) and (done := direct.answer(turn, text)) is not None:
            self.messages.append({"role": "assistant", "content": done})
            if on_text:
                on_text(done)
            return done
        schemas = [t.schema() for t in self.session.tools().values()]
        self_check = cfg.get("agent", {}).get("self_check", True)
        tool_calls = 0
        checked = nudged = False

        for step in range(cfg["llm"]["max_steps"]):
            # A request that has made two or more tool calls gets one self-check
            # round before its answer. That answer is held back (not streamed),
            # so nothing is said twice; every other reply streams.
            hold = self_check and not checked and tool_calls >= 2
            reply = self._chat(schemas, request, None if hold else on_text)
            content, calls = reply.content, reply.calls

            if self.cancel.is_set():
                # Keep what was said, never a tool call without its result:
                # the next request would carry it and the server would refuse.
                if content.strip():
                    self.messages.append({"role": "assistant", "content": content})
                return content.strip()
            if hold and not calls:
                checked = True
                self.messages += [reply.message(), {"role": "user", "content": SELF_CHECK}]
                note("self-check")
                continue
            if not calls and not content.strip() and step > 0 and not nudged:
                # Some models end with an empty turn after a tool result (all of
                # it went into hidden thinking). Ask once instead of going silent.
                nudged = True
                note("empty reply after a tool; asking the model to continue")
                self.messages.append({"role": "user", "content": CONTINUE})
                continue

            self.messages.append(reply.message())
            if not calls:
                if not content.strip():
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
                    if on_tool and out.startswith(FAILED):
                        on_tool(call.name, args or {}, result=out)
                self.messages.append({"role": "tool", "tool_call_id": call.id, "content": out})
            tool_calls += len(calls)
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
