"""Command tools. run_command: whitelisted argv, no shell."""

from __future__ import annotations

import os
import shlex
import subprocess

from ..config import HOME
from ..registry import STRING, Turn, tool


def run(argv: list[str], timeout: float, **kw) -> str:
    """Run argv in the home directory; exit code, stdout and stderr as text."""
    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:{env.get('PATH', '/usr/bin')}"
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=HOME, env=env,
                       stdin=subprocess.DEVNULL, **kw)
    out = (r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")).strip()
    return f"exit {r.returncode}\n{out}"


def expand(cfg: dict, argv: list[str]) -> list[str]:
    """Replace a configured alias in first position by its command."""
    alias = cfg["commands"].get("aliases", {}).get(argv[0])
    return shlex.split(alias) + argv[1:] if alias else argv


def _hint(cfg: dict) -> str:
    """The whitelist itself: a model that cannot see it guesses, and guesses
    are refused."""
    c = cfg["commands"]
    lines = ["Commands: run_command runs only commands that start with one of the entries below; further "
             "arguments may follow. No shell: no pipes, globs, && or $VARS. Anything else is refused, so pick "
             "from these."]
    if c.get("safe"):
        lines.append("  Run directly: " + "; ".join(c["safe"]))
    if c.get("confirm"):
        lines.append("  The user is asked first: " + "; ".join(c["confirm"]))
    return "\n".join(lines)


@tool("run_command", "Run a whitelisted command on this machine (no shell: no pipes, globs, &&, $VARS).",
      {"command": STRING}, ("command",), hint=_hint)
def run_command(turn: Turn, command: str) -> str:
    argv = shlex.split(command)
    if turn.guard.classify(argv) == "confirm":
        turn.guard.require(f"Run: {command}")
    try:
        return run(expand(turn.cfg, argv), turn.cfg["commands"]["timeout"])
    except FileNotFoundError:
        return f"ERROR: {argv[0]}: command not found"
