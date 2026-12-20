"""Saved notes: short facts the agent keeps at the user's request, one
"- fact" line each in a plain file the user can edit by hand."""

from __future__ import annotations

from pathlib import Path

from .config import xpath


def path(cfg: dict) -> Path:
    return xpath(cfg["memory"]["file"])


def read(cfg: dict) -> list[str]:
    p = path(cfg)
    if not p.exists():
        return []
    return [ln[2:].strip() for ln in p.read_text().splitlines() if ln.startswith("- ") and ln[2:].strip()]


def write(cfg: dict, notes: list[str]) -> None:
    p = path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"- {n}\n" for n in notes))


def for_prompt(cfg: dict) -> list[str]:
    """Newest notes within [memory].max_chars, in file order."""
    notes, budget, keep = read(cfg), int(cfg["memory"]["max_chars"]), set()
    for i in range(len(notes) - 1, -1, -1):
        budget -= len(notes[i]) + 3
        if budget < 0:
            break
        keep.add(i)
    return [n for i, n in enumerate(notes) if i in keep]
