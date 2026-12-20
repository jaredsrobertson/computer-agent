"""File tools: read (in pages), list, search, edit, write. Paths go through
the guard; every write shows a diff, needs an approval and backs up the old
version first."""

from __future__ import annotations

import difflib
import shutil
import subprocess
from pathlib import Path

from ..guard import Refused, _matches
from ..registry import STRING, Own, Turn, tool

MAX_READ = 2_000_000    # bytes
PAGE = 250              # lines per read_file call
MAX_HITS = 80           # search result lines


def _roots(cfg: dict) -> str:
    return ", ".join(cfg["files"]["roots"]) or "none configured"


def _mine(turn: Turn, p: Path, text: str) -> str:
    """Mark text read from `p`: the user's own files are trusted, a download
    or document is outside content."""
    return text if turn.guard.outside(p) else Own(text)


@tool("read_file", f"Read a text file under the allowed roots, {PAGE} lines at a time. For a longer file the "
      "result says how many lines there are; pass `offset` (first line to read) for the next part.",
      {"path": STRING, "offset": {"type": "integer", "description": "first line, default 1"},
       "limit": {"type": "integer", "description": f"lines, default and maximum {PAGE}"}}, ("path",),
      hint=lambda cfg: "Files: search to find where something is, read_file before editing (long files come "
                       f"in parts). Roots: {_roots(cfg)}.")
def read_file(turn: Turn, path: str, offset: int = 1, limit: int = PAGE) -> str:
    p = turn.guard.path(path, read=True)
    if p.stat().st_size > MAX_READ:
        raise Refused(f"file over {MAX_READ // 1_000_000} MB")
    lines = p.read_text(errors="replace").splitlines(keepends=True)
    first = max(1, int(offset))
    last = min(len(lines), first - 1 + max(1, min(int(limit), PAGE)))
    body = "".join(lines[first - 1:last])
    if first > 1 or last < len(lines):
        more = f"; continue with offset={last + 1}" if last < len(lines) else "; end of file"
        body = f"[{p}: lines {first}-{last} of {len(lines)}{more}]\n{body}"
    return _mine(turn, p, body)


@tool("list_dir", "List a directory under the allowed roots.", {"path": STRING}, ("path",))
def list_dir(turn: Turn, path: str) -> str:
    p = turn.guard.path(path, read=True)
    return _mine(turn, p, "\n".join(sorted(f"{c.name}/" if c.is_dir() else c.name for c in p.iterdir())))


@tool("search", "Find text in files: every line that contains `text` (plain text, case ignored unless it has "
      "capitals), as path:line:content. `path`: a file or directory under the allowed roots; default: all of them.",
      {"text": STRING, "path": STRING}, ("text",))
def search(turn: Turn, text: str, path: str = "") -> str:
    g = turn.guard
    where = [g.path(path, read=True)] if path.strip() else [r for r in g.roots if r.exists()]
    if not text.strip() or not where:
        return "ERROR: nothing to search"
    if shutil.which("rg"):
        argv = ["rg", "--line-number", "--no-heading", "--color=never", "--smart-case", "--fixed-strings",
                "--max-columns=240", "--max-columns-preview", "-e", text, "--", *map(str, where)]
    else:
        argv = ["grep", "-rnIF", "-e", text, "--", *map(str, where)]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    hits = [ln for ln in r.stdout.splitlines() if not _matches(Path(ln.split(":", 1)[0]), g.deny)]
    if not hits:
        return "no match"
    out = "\n".join(hits[:MAX_HITS])
    if len(hits) > MAX_HITS:
        out += f"\n[{len(hits) - MAX_HITS} more lines not shown: narrow the text or the path]"
    return out if any(g.outside(w) for w in where) else Own(out)


def _write(turn: Turn, p: Path, new: str, verb: str) -> str:
    old = p.read_text() if p.exists() else ""
    if old == new:
        return Own("no change")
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
    return Own(f"written {p}" + (f" (backup {backup})" if backup else " (new file)"))


EDIT = {"type": "object", "properties": {"old": STRING, "new": STRING}, "required": ["old", "new"]}


@tool("edit_file", "Change an existing file by replacing exact snippets. One change: `old` (exact text, must "
      "occur once) and `new`. Several changes to the same file: `edits`, a list of {old, new}; they are shown "
      "to the user as one diff. Prefer this over write_file for existing files.",
      {"path": STRING, "old": {"type": "string", "description": "exact text, must occur once"}, "new": STRING,
       "edits": {"type": "array", "items": EDIT, "description": "instead of old/new: several replacements"}},
      ("path",))
def edit_file(turn: Turn, path: str, old: str = "", new: str = "", edits: list | None = None) -> str:
    p = turn.guard.path(path)
    changes = [(e.get("old", ""), e.get("new", "")) for e in edits] if edits else [(old, new)]
    if not all(o for o, _ in changes):
        return "ERROR: edit_file needs old and new, or edits"
    text = p.read_text()
    for o, n in changes:
        count = text.count(o)
        if count != 1:
            return (f"ERROR: this text was found {count} times, it must be there exactly once: {o[:80]!r}. "
                    "Nothing was changed. Read the file and use a longer snippet.")
        text = text.replace(o, n, 1)
    return _write(turn, p, text, "Edit")


@tool("write_file", "Create or overwrite a whole file. The user confirms after seeing the diff.",
      {"path": STRING, "content": STRING}, ("path", "content"))
def write_file(turn: Turn, path: str, content: str) -> str:
    p = turn.guard.path(path)
    return _write(turn, p, content, "Write" if p.exists() else "Create")
