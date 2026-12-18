"""Action log: every tool call as one JSON line, and backups of files before
they are overwritten."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from .config import xpath


class ActionLog:
    def __init__(self, cfg: dict):
        self.dir = xpath(cfg["log"]["dir"])
        (self.dir / "backups").mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "actions.jsonl"

    def write(self, **record) -> None:
        record = {"ts": dt.datetime.now().isoformat(timespec="seconds"), **record}
        if isinstance(record.get("output"), str):
            record["output"] = record["output"][:2000]
        with open(self.path, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def backup(self, path: Path) -> Path | None:
        if not path.exists():
            return None
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = self.dir / "backups" / stamp / path.relative_to(path.anchor)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        return dst
