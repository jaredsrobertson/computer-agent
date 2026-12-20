"""search_notes: the user's notes and documents in [knowledge].folders, by meaning."""

from __future__ import annotations

from .. import embeddings
from ..guard import Refused
from ..registry import STRING, Turn, tool


def _available(cfg: dict) -> bool:
    return bool(cfg["embeddings"].get("model")) and bool(cfg["knowledge"].get("folders"))


@tool("search_notes", "Search the user's own notes and documents by meaning (not exact words). Returns the best "
      "matching passages with file and line.", {"query": STRING}, ("query",), when=_available,
      hint="search_notes for what the user's notes or documents say about something.")
def search_notes(turn: Turn, query: str) -> str:
    cfg = turn.cfg
    index = embeddings.Index(cfg, turn.session.llm)
    todo = index.stale(embeddings.files(cfg, turn.guard.deny))
    if len(todo) > int(cfg["knowledge"]["auto_index_files"]):
        raise Refused(f"{len(todo)} files are new or changed since the last index: the user should run "
                      "`agent --index` first")
    index.update(todo)
    hits = index.search(query, int(cfg["knowledge"]["top_k"]))
    return "\n\n".join(f"{src}:{line} (match {score:.2f})\n{text}" for score, src, line, text in hits) \
        or "nothing indexed yet"
