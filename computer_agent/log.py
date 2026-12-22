"""Action log: every tool call as one JSON line: the tool, its arguments, and
the error if it failed. Results are not kept (they can be file or PDF text).
The directory is private (700) and the file is rotated."""

from __future__ import annotations

import datetime as dt
import json

from .config import xpath

MAX_LOG = 5_000_000     # bytes; then actions.jsonl moves to actions.jsonl.1 (one old file kept)


class ActionLog:
    def __init__(self, cfg: dict):
        self.dir = xpath(cfg["log"]["dir"])
        self.dir.mkdir(parents=True, exist_ok=True)
        self.dir.chmod(0o700)
        self.path = self.dir / "actions.jsonl"

    def write(self, **record) -> None:
        record = {"ts": dt.datetime.now().isoformat(timespec="seconds"), **record}
        if self.path.exists() and self.path.stat().st_size > MAX_LOG:
            self.path.replace(self.path.with_name(self.path.name + ".1"))
        with open(self.path, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
