"""Meaning search over the [knowledge] folders: an embedding model on the
model server and one SQLite file of unit vectors. Brute-force cosine in pure
Python: fine for a few thousand chunks, and no dependency."""

from __future__ import annotations

import fnmatch
import math
import os
import re
import sqlite3
import subprocess
from array import array
from collections.abc import Callable
from pathlib import Path

from .config import xpath
from .llm import LLM

BATCH = 32
CHUNK = 1200            # characters per chunk, on paragraph boundaries
MAX_FILE = 5_000_000


def _unit(v: list[float]) -> array:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array("f", (x / n for x in v))


def files(cfg: dict, deny: list[str]) -> list[Path]:
    k = cfg["knowledge"]
    exts = tuple(e.lower() for e in k["extensions"])
    out = []
    for folder in k["folders"]:
        root = xpath(folder)
        for dirpath, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
            for n in names:
                p = Path(dirpath) / n
                if n.startswith(".") or p.suffix.lower() not in exts or any(fnmatch.fnmatch(str(p), d) for d in deny):
                    continue
                try:
                    if p.is_file() and p.stat().st_size <= MAX_FILE:
                        out.append(p)
                except OSError:
                    continue
    return sorted(out)


def _text(p: Path) -> str:
    if p.suffix.lower() == ".pdf":
        r = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True, timeout=120)
        return r.stdout if r.returncode == 0 else ""
    return p.read_text(errors="replace")


def chunks(p: Path) -> list[tuple[int, str]]:
    """(first line, text) pieces of about CHUNK characters."""
    out, cur, cur_line, line = [], [], 1, 1
    for para in re.split(r"(\n\s*\n)", _text(p)):
        if not para.strip():
            line += para.count("\n")
            continue
        if cur and sum(len(c) for c in cur) + len(para) > CHUNK:
            out.append((cur_line, "\n\n".join(cur)))
            cur, cur_line = [], line
        cur.append(para.strip()[: CHUNK * 2])
        line += para.count("\n")
    if cur:
        out.append((cur_line, "\n\n".join(cur)))
    return [(ln, f"{p.name}: {t}") for ln, t in out]


class Index:
    def __init__(self, cfg: dict, llm: LLM):
        e = cfg["embeddings"]
        self.llm, self.model, self.prefix = llm, e["model"], e.get("query_prefix", "")
        path = xpath(e["index"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chunks (src TEXT, line INTEGER, text TEXT, vec BLOB);
            CREATE INDEX IF NOT EXISTS chunks_src ON chunks(src);
            CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, model TEXT);""")

    def _embed(self, texts: list[str]) -> list[array]:
        out = []
        for i in range(0, len(texts), BATCH):
            out += [_unit(v) for v in self.llm.embed(texts[i:i + BATCH], self.model)]
        return out

    def stale(self, current: list[Path]) -> list[Path]:
        known = {p: (mt, m) for p, mt, m in self.db.execute("SELECT path, mtime, model FROM files")}
        for gone in set(known) - {str(f) for f in current}:
            self.db.execute("DELETE FROM chunks WHERE src=?", (gone,))
            self.db.execute("DELETE FROM files WHERE path=?", (gone,))
        self.db.commit()
        return [f for f in current if known.get(str(f)) != (f.stat().st_mtime, self.model)]

    def update(self, todo: list[Path], note: Callable[[str], None] = lambda m: None) -> int:
        added = 0
        for i, f in enumerate(todo, 1):
            note(f"[{i}/{len(todo)}] {f}")
            pieces = chunks(f)
            vecs = self._embed([t for _, t in pieces]) if pieces else []
            self.db.execute("DELETE FROM chunks WHERE src=?", (str(f),))
            self.db.executemany("INSERT INTO chunks VALUES (?,?,?,?)",
                                [(str(f), ln, t, v.tobytes()) for (ln, t), v in zip(pieces, vecs, strict=True)])
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (str(f), f.stat().st_mtime, self.model))
            self.db.commit()
            added += len(pieces)
        return added

    def search(self, query: str, k: int) -> list[tuple[float, str, int, str]]:
        q = self._embed([self.prefix + query])[0]
        scored = []
        for src, line, text, blob in self.db.execute("SELECT src, line, text, vec FROM chunks"):
            v = array("f")
            v.frombytes(blob)
            if len(v) == len(q):
                scored.append((sum(a * b for a, b in zip(q, v, strict=True)), src, line, text))
        return sorted(scored, reverse=True)[:k]
