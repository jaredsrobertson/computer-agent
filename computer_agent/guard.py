"""Guard: which paths may be read or written, which commands may run, and who
approves the rest. Enforced here, in code; the model cannot talk its way past.

  paths     resolved (symlinks followed), then checked against the roots and
            the deny lists
  commands  argv prefix must be whitelisted as safe or confirm; no shell
  confirm   a function supplied by the front end (keyboard or voice)
"""

from __future__ import annotations

import fnmatch
import os
import shlex
from collections.abc import Callable
from pathlib import Path

from .config import CODE_DIR, CONFIG_DIR, xpath

Confirm = Callable[..., bool]     # confirm(summary, keyboard=False) -> bool


class Refused(Exception):
    """The guard or the user said no. The reason goes back to the model."""


def _under(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _matches(path: Path, patterns: list[str]) -> bool:
    s = str(path)
    # "dir/*" also covers dir itself.
    return any(fnmatch.fnmatch(s, pat) or fnmatch.fnmatch(s, pat.removesuffix("/*")) for pat in patterns)


class Guard:
    def __init__(self, cfg: dict, confirm: Confirm, protected: list[Path] | None = None):
        files = cfg["files"]
        self.roots = [xpath(r) for r in files["roots"]]
        self.read_roots = [xpath(r) for r in files.get("read_roots", [])]
        self.deny = [os.path.expanduser(d) for d in files.get("deny", [])]
        self.deny_write = [os.path.expanduser(d) for d in files.get("deny_write", [])]
        # The agent's own settings and code: writing them would let one
        # approved edit widen every later permission.
        self.protected = [p.resolve() for p in (protected if protected is not None else [CONFIG_DIR, CODE_DIR])]

        commands = cfg["commands"]
        self.safe = [shlex.split(c) for c in commands.get("safe", [])]
        self.confirm_list = [shlex.split(c) for c in commands.get("confirm", [])]
        self.deny_args = commands.get("deny_args", [])
        self.path_args = set(commands.get("path_args", []))

        self.workdirs = [xpath(d) for d in cfg.get("coding", {}).get("workdirs", [])]
        self._confirm = confirm

    # --- paths ----------------------------------------------------------------
    def path(self, p: str, read: bool = False) -> Path:
        """The resolved path, if it may be read (read=True) or written."""
        rp = xpath(p)
        if not _under(rp, self.roots + (self.read_roots if read else [])):
            raise Refused(f"{rp} is outside the allowed roots" + ("" if read else " for writing"))
        if _matches(rp, self.deny):
            raise Refused(f"{rp} is on the deny list")
        if not read and (_under(rp, self.protected) or _matches(rp, self.deny_write)):
            raise Refused(f"the agent may not write {rp} (a rule of its guard, not a file permission; "
                          "only the user can change this file)")
        return rp

    def outside(self, rp: Path) -> bool:
        """True for a readable path that is not under a writable root: a
        download, a document. Its content is not the user's own config."""
        return not _under(rp, self.roots)

    def workdir(self, p: str) -> Path:
        """An allowed working directory for a coding job. May not exist yet."""
        rp = xpath(p)
        if not _under(rp, self.workdirs):
            allowed = ", ".join(map(str, self.workdirs)) or "none configured"
            raise Refused(f"{rp} is not under [coding].workdirs ({allowed})")
        if rp.exists() and not rp.is_dir():
            raise Refused(f"{rp} exists and is not a directory")
        return rp

    # --- commands -------------------------------------------------------------
    def classify(self, argv: list[str]) -> str:
        """'safe' or 'confirm'; raises Refused for everything else."""
        if not argv:
            raise Refused("empty command")
        for arg in argv:
            if any(fnmatch.fnmatch(arg, pat) for pat in self.deny_args):
                raise Refused(f"argument {arg!r} is denied")

        def listed(prefixes: list[list[str]]) -> bool:
            return any(argv[: len(p)] == p for p in prefixes)

        # confirm wins when both match: it is the longer, riskier prefix
        if listed(self.confirm_list):
            tier = "confirm"
        elif listed(self.safe):
            tier = "safe"
        else:
            raise Refused(f"`{shlex.join(argv)}` is not whitelisted ([commands] in the config)")
        if argv[0] in self.path_args:
            paths = [a for a in argv[1:] if not a.startswith("-")]
            if not paths:
                raise Refused(f"{argv[0]} needs a path under the allowed roots")
            for a in paths:
                self.path(a, read=True)
        return tier

    # --- approval -------------------------------------------------------------
    def ask(self, summary: str, keyboard: bool = False) -> bool:
        """keyboard=True: only a typed yes counts (never a spoken one)."""
        return self._confirm(summary, keyboard=keyboard)

    def require(self, summary: str, keyboard: bool = False) -> None:
        if not self.ask(summary, keyboard=keyboard):
            raise Refused("user declined")
