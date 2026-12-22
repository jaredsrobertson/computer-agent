"""Replay check: does the model pick the right tool for a request?

Each case is one request and the tool call expected first. The request goes
to the real model with the real prompt and tools; nothing is executed. Run it
after changing the prompt, a tool description or the model.

    [[case]]
    ask  = "is quickshell running?"
    tool = "run_command"                       # or a list of accepted tools
    args = { command = ["systemctl --user is-active quickshell",
                        "systemctl --user status quickshell"] }

An expected argument is one value or a list of accepted values; arguments
not listed are not compared; "" in the list accepts an absent argument. Text
compares without case and outer spaces.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from . import prompt
from .llm import LLM, LLMError
from .registry import Session


def _norm(value) -> str:
    return " ".join(str(value).lower().split())


def judge(case: dict, name: str | None, args: dict | None) -> str:
    """'' when the call is the expected one, else what differs."""
    tools = case["tool"] if isinstance(case["tool"], list) else [case["tool"]]
    if name is None:
        return "no tool call"
    if name not in tools:
        return f"called {name}"
    for key, want in case.get("args", {}).items():
        accepted = want if isinstance(want, list) else [want]
        got = (args or {}).get(key, "")             # an absent argument compares as ""
        if _norm(got) not in map(_norm, accepted):
            return f"{key}={got!r}"
    return ""


def run(path: Path, llm: LLM, session: Session) -> int:
    with open(path, "rb") as f:
        cases = tomllib.load(f).get("case", [])
    tools = session.tools()
    system = {"role": "system", "content": prompt.agent(session.cfg, tools)}
    schemas = [t.schema() for t in tools.values()]
    failed = skipped = 0
    for case in cases:
        wanted = case["tool"] if isinstance(case["tool"], list) else [case["tool"]]
        if not any(t in tools for t in wanted):
            print(f"  skip {case['ask']}  (not offered here: {', '.join(wanted)})")
            skipped += 1
            continue
        try:
            reply = llm.chat([system, {"role": "user", "content": prompt.stamp(case["ask"])}], schemas)
        except LLMError as e:
            print(f"  FAIL {case['ask']}  ({e})")
            failed += 1
            continue
        call = reply.calls[0] if reply.calls else None
        problem = judge(case, call and call.name, call and call.args)
        if problem and not call:
            problem += f": {reply.content.strip()[:70]!r}"
        failed += bool(problem)
        print(f"  {'FAIL' if problem else 'ok  '} {case['ask']}" + (f"  ({problem})" if problem else ""))
    ran = len(cases) - skipped
    print(f"{ran - failed}/{ran} ok · {llm.model}" + (f" · {skipped} skipped" if skipped else ""))
    return 1 if failed else 0
