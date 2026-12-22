"""File tools, read only: read (text and PDF, in pages), list a folder, find
files by name, search inside files (PDFs too, when ripgrep-all is installed).
Every path goes through the guard: under [files].roots, not on the deny list."""

from __future__ import annotations

import datetime as dt
import fnmatch
import os
import shutil
import subprocess
from pathlib import Path

from ..guard import Refused
from ..registry import STRING, Turn, tool

MAX_READ = 2_000_000    # bytes of a text file
PAGE = 250              # lines per read_file call
MAX_HITS = 80           # search result lines
PER_FILE = 3            # search hits per file, so one long PDF cannot fill the list
MAX_FOUND = 60          # find_files results
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".cache"}


def _roots(cfg: dict) -> str:
    return ", ".join(cfg["files"]["roots"]) or "none configured"


def _text(cfg: dict, p: Path) -> str:
    """A file's text: PDFs through pdftotext, other files as text."""
    if p.suffix.lower() == ".pdf":
        if not shutil.which("pdftotext"):
            raise Refused("pdftotext is not installed (package poppler)")
        pages = int(cfg["documents"]["max_pages"])
        r = subprocess.run(["pdftotext", "-l", str(pages), "-layout", str(p), "-"], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
        if r.returncode:
            raise Refused(f"pdftotext: {r.stderr.strip()[:300]}")
        if not r.stdout.strip():
            raise Refused(f"{p.name} has no text layer (a scan?)")
        return r.stdout
    if p.stat().st_size > MAX_READ:
        raise Refused(f"file over {MAX_READ // 1_000_000} MB")
    data = p.read_bytes()
    if b"\0" in data[:4096]:
        raise Refused(f"{p.name} is not a text file or PDF")
    return data.decode("utf-8", errors="replace")


@tool("read_file", f"Read a text file or PDF, {PAGE} lines at a time. Every line comes with its number. The first "
      "line of the result gives the total line count; for more, pass `offset` (first line to read).",
      {"path": STRING, "offset": {"type": "integer", "description": "first line, default 1"},
       "limit": {"type": "integer", "description": f"lines, default and maximum {PAGE}"}}, ("path",),
      hint=lambda cfg: "Files are read only. A path the user gave is used as given; a file you do not know is "
                       "found with find_files (by name) or search (by content), never guessed. "
                       f"Folders you can read: {_roots(cfg)}.")
def read_file(turn: Turn, path: str, offset: int = 1, limit: int = PAGE) -> str:
    p = turn.guard.path(path)
    if not p.is_file():
        return f"ERROR: {p} is not a file" + (" (a folder: use list_dir)" if p.is_dir() else "")
    lines = _text(turn.cfg, p).splitlines()
    first = max(1, int(offset))
    last = min(len(lines), first - 1 + max(1, min(int(limit), PAGE)))
    if first > len(lines):
        return f"[{p}: {len(lines)} lines in total; offset {first} is past the end]"
    more = f"; continue with offset={last + 1}" if last < len(lines) else ""
    head = f"[{p}: {len(lines)} lines in total; showing {first}-{last}{more}]"
    return head + "\n" + "\n".join(f"{n:>5}\t{line}" for n, line in enumerate(lines[first - 1:last], first))


@tool("list_dir", "List a folder.", {"path": STRING}, ("path",))
def list_dir(turn: Turn, path: str) -> str:
    p = turn.guard.path(path)
    rows = sorted(f"{c.name}/" if c.is_dir() else c.name for c in p.iterdir() if turn.guard.allowed(c))
    return "\n".join(rows) or "(empty)"


def _where(turn: Turn, path: str) -> list[Path]:
    g = turn.guard
    return [g.path(path)] if path.strip() else [r for r in g.roots if r.exists()]


def _name_matches(name: str, query: str) -> bool:
    name = name.lower()
    if any(c in query for c in "*?["):
        return fnmatch.fnmatch(name, query.lower())
    return all(word in name for word in query.lower().split())


@tool("find_files", "Find files by name in the folders you can read: every word of `name` must be in the file "
      "name (case ignored), or a pattern like *.pdf. Newest first, with size and date. Leave `path` out to "
      "look everywhere.", {"name": STRING, "path": STRING}, ("name",))
def find_files(turn: Turn, name: str, path: str = "") -> str:
    if not name.strip():
        return "ERROR: give part of the file name"
    found: dict[Path, os.stat_result] = {}
    for root in _where(turn, path):
        for top, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                p = Path(top, f)
                if _name_matches(f, name.strip()) and turn.guard.allowed(p) and p not in found:
                    try:
                        found[p] = p.stat()
                    except OSError:
                        continue
    if not found:
        return f"no file name matches {name!r}. Try fewer or other words, or search the contents."
    rows = sorted(found.items(), key=lambda kv: kv[1].st_mtime, reverse=True)
    out = [f"{p}  ({st.st_size // 1024 or 1} KB, {dt.date.fromtimestamp(st.st_mtime)})" for p, st in rows[:MAX_FOUND]]
    if len(rows) > MAX_FOUND:
        out.append(f"[{len(rows) - MAX_FOUND} more not shown: use more words]")
    return "\n".join(out)


def _search_argv(words: list[str], where: list[Path]) -> list[str]:
    patterns = [arg for w in words for arg in ("-e", w)]
    for engine, extra in (("rga", ["--rga-adapters=poppler"]), ("rg", [])):
        if shutil.which(engine):
            return [engine, *extra, "--line-number", "--no-heading", "--null", "--color=never", "--smart-case",
                    "--fixed-strings", f"--max-count={PER_FILE}", "--max-columns=240", "--max-columns-preview",
                    *patterns, "--", *map(str, where)]
    return ["grep", "-rnIF", "--null", f"--max-count={PER_FILE}", *patterns, "--", *map(str, where)]


@tool("search", "Find text inside files, PDFs included: lines containing any of the words in `text` (separate "
      "alternatives with |; plain text, case ignored unless it has capitals), as path:line:content, at most "
      f"{PER_FILE} lines per file. Leave `path` out to search every folder at once.",
      {"text": STRING, "path": STRING}, ("text",),
      hint="search looks inside files and PDFs. For a topic, give several likely words joined by | "
           '("the PDF about organic gardening" -> organic|garden|compost).')
def search(turn: Turn, text: str, path: str = "") -> str:
    words = [w.strip() for w in text.split("|") if w.strip()]
    where = _where(turn, path)
    if not words or not where:
        return "ERROR: nothing to search"
    r = subprocess.run(_search_argv(words, where), capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL)
    hits = []
    for line in r.stdout.splitlines():
        name, sep, rest = line.partition("\0")
        if not sep:
            name, _, rest = line.partition(":")
        if turn.guard.allowed(Path(name)):
            hits.append(f"{name}:{rest}")
    if not hits:
        scope = str(where[0]) if path.strip() else "all the folders"
        key = text.lower()
        if key in turn.searched:
            return (f"no match for {text!r} again. It is not in these files: stop searching for it. Tell the "
                    "user, or try other words for the same thing.")
        turn.searched.add(key)
        return (f"no match for {text!r} in {scope}. A search without `path` already covers every folder, so "
                "do not repeat it per folder. Try other words: files often spell things differently from how "
                "people say them.")
    out = "\n".join(hits[:MAX_HITS])
    if len(hits) > MAX_HITS:
        out += f"\n[{len(hits) - MAX_HITS} more lines not shown: narrow the text or the path]"
    return out
