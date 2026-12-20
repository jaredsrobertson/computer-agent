"""Command tools.

    run_command     whitelisted argv on this machine, no shell
    remote_command  the same whitelist on the other machine, over SSH
    shell           any bash line; a typed yes every time, never in voice mode
"""

from __future__ import annotations

import os
import shlex
import subprocess

from ..config import HOME
from ..guard import Refused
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
    are refused. One list: which entries ask the user first is the guard's
    business, and telling a small model about it makes it talk instead of act."""
    c = cfg["commands"]
    allowed = "; ".join([*c.get("safe", []), *c.get("confirm", [])])
    return ("Commands: run_command runs only the forms below. UPPERCASE words are yours to fill in (NAME: a "
            "unit, package or theme; PATH; NUMBER; TEXT), [..] is optional, nothing else may be added. No "
            "shell: no pipes, globs, && or $VARS. Call it right away when one fits.\n"
            f"  Allowed: {allowed}")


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


@tool("remote_command", "Run a whitelisted command on the other machine (desktop <-> laptop) over SSH. Same "
      "whitelist as run_command.", {"command": STRING}, ("command",),
      when=lambda cfg: bool(cfg.get("peer", {}).get("host")),
      hint=lambda cfg: f"remote_command reaches the other machine ({cfg['peer']['host']}).")
def remote_command(turn: Turn, command: str) -> str:
    peer = turn.cfg["peer"]
    argv = shlex.split(command)
    tier = turn.guard.classify(argv)
    target = f"{peer['user']}@{peer['host']}" if peer.get("user") else peer["host"]
    if tier == "confirm":
        turn.guard.require(f"Run on {target}: {command}")
    # ssh starts in the remote home directory, where relative alias paths resolve too
    remote = 'PATH="$HOME/.local/bin:$PATH" ' + shlex.join(expand(turn.cfg, argv))
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={peer.get('connect_timeout', 8)}", target, remote]
    return run(ssh, turn.cfg["commands"]["timeout"])


@tool("shell", "Run any bash command line (pipes, &&, globs ok) on this machine. The user sees the exact command "
      "and must approve it at the keyboard every time; refused in voice mode. Use run_command instead when the "
      "command is allowed there.", {"command": STRING}, ("command",),
      when=lambda cfg: bool(cfg.get("shell", {}).get("enabled")),
      hint="shell for anything run_command does not allow (the user approves each command at the keyboard).")
def shell(turn: Turn, command: str) -> str:
    if turn.session.voice:
        raise Refused("shell needs a typed approval and is off in voice mode; the user can run the request "
                      "from `agent` in a terminal")
    turn.guard.require(f"Run with bash on this machine (not whitelisted, full shell):\n  {command}", keyboard=True)
    return run(["bash", "-c", command], turn.cfg["shell"].get("timeout", 120))
