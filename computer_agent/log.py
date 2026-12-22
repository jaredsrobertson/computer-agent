"""Action log: every tool call as one JSON line, and backups of files before
they are overwritten. Both hold text from the user's files, so the directory
is private (700) and neither grows without limit."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from .config import xpath

MAX_LOG = 5_000_000     # bytes; then actions.jsonl moves to actions.jsonl.1 (one old file kept)
KEEP_BACKUPS = 30       # write sessions (one per second at most) whose backups are kept


class ActionLog:
    def __init__(self, cfg: dict):
        self.dir = xpath(cfg["log"]["dir"])
        (self.dir / "backups").mkdir(parents=True, exist_ok=True)
        self.dir.chmod(0o700)
        self.path = self.dir / "actions.jsonl"

    def write(self, **record) -> None:
        record = {"ts": dt.datetime.now().isoformat(timespec="seconds"), **record}
        if isinstance(record.get("output"), str):
            record["output"] = record["output"][:2000]
        if self.path.exists() and self.path.stat().st_size > MAX_LOG:
            self.path.replace(self.path.with_name(self.path.name + ".1"))
        with open(self.path, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def backup(self, path: Path) -> Path | None:
        if not path.exists():
            return None
        root = self.dir / "backups"
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = root / stamp / path.relative_to(path.anchor)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        for old in sorted(d for d in root.iterdir() if d.is_dir())[:-KEEP_BACKUPS]:
            shutil.rmtree(old, ignore_errors=True)
        return dst
