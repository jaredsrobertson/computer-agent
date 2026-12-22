"""Guard: which paths the agent may read. Enforced here, in code; the model
cannot talk its way past. The agent writes nothing and runs no commands of
the model's choosing, so reading is all there is to guard.

A path is resolved (symlinks followed), then must be under one of
[files].roots and match none of [files].deny.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

from .config import xpath


class Refused(Exception):
    """The guard said no. The reason goes back to the model."""


def _under(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def matches(path: Path, patterns: list[str]) -> bool:
    s = str(path)
    # "dir/*" also covers dir itself.
    return any(fnmatch.fnmatch(s, pat) or fnmatch.fnmatch(s, pat.removesuffix("/*")) for pat in patterns)


class Guard:
    def __init__(self, cfg: dict):
        files = cfg["files"]
        self.roots = [xpath(r) for r in files["roots"]]
        self.deny = [os.path.expanduser(d) for d in files.get("deny", [])]

    def path(self, p: str) -> Path:
        """The resolved path, if it may be read."""
        rp = xpath(p)
        if not _under(rp, self.roots):
            raise Refused(f"{rp} is outside the folders the agent may read")
        if matches(rp, self.deny):
            raise Refused(f"{rp} is on the deny list")
        return rp

    def allowed(self, p: Path) -> bool:
        """For results found by walking a root: True unless denied."""
        return not matches(p, self.deny)
