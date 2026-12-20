"""coding: hand a programming task to Claude Code, run headless in an allowed
directory. Always approved at the keyboard first: the job edits files on its own."""

from __future__ import annotations

import json
import shutil
import subprocess

from ..guard import Refused
from ..registry import STRING, Turn, tool


def _available(cfg: dict) -> bool:
    c = cfg["coding"]
    return bool(c.get("workdirs")) and bool(shutil.which(c["bin"]))


@tool("coding", "Hand a programming task (write or change code, a script, a small project) to Claude Code, which "
      "works on its own in `workdir` and reports back. Give it the full task. The user approves the job first.",
      {"task": STRING, "workdir": {"type": "string", "description": "a directory under the allowed coding dirs"}},
      ("task", "workdir"), when=_available,
      hint=lambda cfg: "coding for real programming work (Claude Code, in: "
                       f"{', '.join(cfg['coding']['workdirs'])}); small config edits stay with edit_file.")
def coding(turn: Turn, task: str, workdir: str) -> str:
    c = turn.cfg["coding"]
    wd = turn.guard.workdir(workdir)
    new = "" if wd.exists() else " (new directory)"
    if turn.session.voice:
        raise Refused("coding jobs need a typed approval and are off in voice mode")
    turn.guard.require(f"Claude Code job in {wd}{new}:\n{task}", keyboard=True)
    wd.mkdir(parents=True, exist_ok=True)
    argv = [c["bin"], "-p", task, "--output-format", "json", "--permission-mode", c["permission_mode"],
            "--allowedTools", c["allowed_tools"], "--max-turns", str(c["max_turns"])]
    try:
        r = subprocess.run(argv, cwd=wd, capture_output=True, text=True, timeout=c["timeout"],
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return f"ERROR: the job did not finish within {c['timeout']} s"
    try:
        j = json.loads(r.stdout)
    except json.JSONDecodeError:
        return f"ERROR: {c['bin']} exited {r.returncode}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}".strip()
    head = "ERROR: " if r.returncode or j.get("is_error") else ""
    return f"{head}job finished: exit {r.returncode}, {j.get('num_turns')} turns\n{j.get('result', '')}"
