"""File tools: read (in pages), list, search, edit, write. Paths go through
the guard; every write shows a diff, needs an approval and backs up the old
version first."""

from __future__ import annotations

import difflib
import re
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


@tool("read_file", f"Read a text file under the allowed roots, {PAGE} lines at a time. Every line comes with its "
      "number (the numbers are not part of the file: never put them in edit_file). The first line of the result "
      "gives the file's total line count; for more, pass `offset` (first line to read).",
      {"path": STRING, "offset": {"type": "integer", "description": "first line, default 1"},
       "limit": {"type": "integer", "description": f"lines, default and maximum {PAGE}"}}, ("path",),
      hint=lambda cfg: "Files: a path the user gave is used as given; a file name you do not know is found with "
                       "search or list_dir, never guessed. read_file before editing (long files come in parts). "
                       f"Roots: {_roots(cfg)}.")
def read_file(turn: Turn, path: str, offset: int = 1, limit: int = PAGE) -> str:
    p = turn.guard.path(path, read=True)
    if p.stat().st_size > MAX_READ:
        raise Refused(f"file over {MAX_READ // 1_000_000} MB")
    lines = p.read_text(errors="replace").splitlines()
    first = max(1, int(offset))
    last = min(len(lines), first - 1 + max(1, min(int(limit), PAGE)))
    if first > len(lines):
        return _mine(turn, p, f"[{p}: {len(lines)} lines in total; offset {first} is past the end]")
    more = f"; continue with offset={last + 1}" if last < len(lines) else ""
    head = f"[{p}: {len(lines)} lines in total; showing {first}-{last}{more}]"
    body = "\n".join(f"{n:>5}\t{line}" for n, line in enumerate(lines[first - 1:last], first))
    return _mine(turn, p, f"{head}\n{body}")


@tool("list_dir", "List a directory under the allowed roots.", {"path": STRING}, ("path",))
def list_dir(turn: Turn, path: str) -> str:
    p = turn.guard.path(path, read=True)
    return _mine(turn, p, "\n".join(sorted(f"{c.name}/" if c.is_dir() else c.name for c in p.iterdir())))


@tool("search", "Find text in files: every line that contains `text` (plain text, case ignored unless it has "
      "capitals), as path:line:content. Leave `path` out to search every root at once; give it only to narrow "
      "down to one file or directory.",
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
        scope = str(where[0]) if path.strip() else "all the roots"
        if text.lower() in turn.searched:
            return Own(f"no match for {text!r} again. It is not in these files: stop searching for it. Tell the "
                       "user, or try other words for the same thing.")
        turn.searched.add(text.lower())
        return Own(f"no match for {text!r} in {scope}. A search without `path` already covers every root, so "
                   "do not repeat it per directory. Try other words: config files often spell things "
                   "differently from how people say them.")
    out = "\n".join(hits[:MAX_HITS])
    if len(hits) > MAX_HITS:
        out += f"\n[{len(hits) - MAX_HITS} more lines not shown: narrow the text or the path]"
    return out if any(g.outside(w) for w in where) else Own(out)


_NUMBERED = re.compile(r"^ *\d+\t", re.M)


def _unnumber(snippet: str) -> str:
    return _NUMBERED.sub("", snippet)


def _not_by_voice(turn: Turn) -> None:
    if turn.session.voice:
        raise Refused("files are not changed by voice: the change cannot be shown. The user can ask again in "
                      "a terminal (`agent`)")


def _write(turn: Turn, p: Path, new: str, verb: str) -> str:
    _not_by_voice(turn)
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
    _not_by_voice(turn)
    p = turn.guard.path(path)
    changes = [(e.get("old", ""), e.get("new", "")) for e in edits] if edits else [(old, new)]
    if not all(o for o, _ in changes):
        return "ERROR: edit_file needs old and new, or edits"
    text = p.read_text()
    for i, (o, n) in enumerate(changes):
        if text.count(o) == 0 and _NUMBERED.match(o):       # copied from read_file with its line numbers
            o, n = _unnumber(o), _unnumber(n)
            changes[i] = (o, n)
        count = text.count(o)
        if count != 1:
            return (f"ERROR: this text was found {count} times, it must be there exactly once: {o[:80]!r}. "
                    "Nothing was changed. Read the file and use a longer snippet.")
        text = text.replace(o, n, 1)
    return _write(turn, p, text, "Edit")


@tool("write_file", "Create or overwrite a whole file. The user confirms after seeing the diff.",
      {"path": STRING, "content": STRING}, ("path", "content"))
def write_file(turn: Turn, path: str, content: str) -> str:
    _not_by_voice(turn)
    p = turn.guard.path(path)
    return _write(turn, p, content, "Write" if p.exists() else "Create")
