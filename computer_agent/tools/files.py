"""File tools: read, list, edit, write. Paths go through the guard; every
write shows a diff, needs an approval and backs up the old version first."""

from __future__ import annotations

import difflib
import shutil
from pathlib import Path

from ..guard import Refused
from ..registry import STRING, Turn, tool

MAX_READ = 400_000  # bytes


def _roots(cfg: dict) -> str:
    return ", ".join(cfg["files"]["roots"]) or "none configured"


@tool("read_file", "Read a text file under the allowed roots.", {"path": STRING}, ("path",),
      hint=lambda cfg: f"Files: read a file before editing it. Writable roots: {_roots(cfg)}.")
def read_file(turn: Turn, path: str) -> str:
    p = turn.guard.path(path, read=True)
    if p.stat().st_size > MAX_READ:
        raise Refused(f"file over {MAX_READ // 1000} KB")
    if turn.guard.outside(p):
        turn.session.taint(f"file {p}")
    return p.read_text(errors="replace")


@tool("list_dir", "List a directory under the allowed roots.", {"path": STRING}, ("path",))
def list_dir(turn: Turn, path: str) -> str:
    p = turn.guard.path(path, read=True)
    return "\n".join(sorted(f"{c.name}/" if c.is_dir() else c.name for c in p.iterdir()))


def _write(turn: Turn, p: Path, new: str, verb: str) -> str:
    old = p.read_text() if p.exists() else ""
    if old == new:
        return "no change"
    diff = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                                    f"a{p}", f"b{p}", n=2))
    turn.guard.require(f"{verb} {p}\n{diff}")
    backup = turn.session.log.backup(p)
    tmp = p.with_name(f".{p.name}.agent-tmp")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(new)
    if p.exists():
        shutil.copymode(p, tmp)
    tmp.replace(p)
    return f"written {p}" + (f" (backup {backup})" if backup else " (new file)")


@tool("edit_file", "Replace one exact, unique snippet in a file. Prefer this over write_file for existing files. "
      "The user confirms after seeing the diff.",
      {"path": STRING, "old": {"type": "string", "description": "exact text, must occur once"}, "new": STRING},
      ("path", "old", "new"))
def edit_file(turn: Turn, path: str, old: str, new: str) -> str:
    p = turn.guard.path(path)
    text = p.read_text()
    count = text.count(old)
    if count != 1:
        return f"old text found {count} times; must be exactly once. Read the file and use a longer snippet."
    return _write(turn, p, text.replace(old, new, 1), "Edit")


@tool("write_file", "Create or overwrite a whole file. The user confirms after seeing the diff.",
      {"path": STRING, "content": STRING}, ("path", "content"))
def write_file(turn: Turn, path: str, content: str) -> str:
    p = turn.guard.path(path)
    return _write(turn, p, content, "Write" if p.exists() else "Create")
