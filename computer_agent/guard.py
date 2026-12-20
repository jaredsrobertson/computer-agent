"""Guard: which paths may be read or written, which commands may run, and who
approves the rest. Enforced here, in code; the model cannot talk its way past.

  paths     resolved (symlinks followed), then checked against the roots and
            the deny lists
  commands  must match a whitelist entry, arguments included; no shell
  confirm   a function supplied by the front end (keyboard or voice)
"""

from __future__ import annotations

import fnmatch
import os
import shlex
from collections.abc import Callable
from pathlib import Path

from .config import CODE_DIR, CONFIG_DIR, HOME, xpath
from .whitelist import Entry, NoMatch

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
        own = [CONFIG_DIR, CODE_DIR, HOME / ".local/bin/agent"]
        self.protected = [p.resolve() for p in (protected if protected is not None else own)]

        commands = cfg["commands"]
        self.safe = [Entry.parse(c) for c in commands.get("safe", [])]
        self.confirm_list = [Entry.parse(c) for c in commands.get("confirm", [])]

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
            raise Refused(f"the agent is not allowed to change {rp}: protected by design, "
                          "the user edits this file by hand")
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
        """'safe' or 'confirm'; raises Refused for everything else. The whole
        command must fit an entry: its first words and every argument after."""
        if not argv:
            raise Refused("empty command")
        near: list[tuple[str, str]] = []      # (entry, why not) for entries that start like argv
        for tier, entries in (("confirm", self.confirm_list), ("safe", self.safe)):     # confirm wins
            for entry in entries:
                if not entry.starts(argv):
                    continue
                try:
                    entry.check(argv, lambda p: self.path(p, read=True))
                    return tier
                except NoMatch as e:
                    near.append((entry.text, str(e)))
        if near:
            forms = "; ".join(f"`{text}`" for text, _ in near)
            raise Refused(f"`{shlex.join(argv)}`: {near[0][1]}. Allowed forms: {forms}")
        raise Refused(f"`{shlex.join(argv)}` is not whitelisted ([commands] in the config)")

    # --- approval -------------------------------------------------------------
    def ask(self, summary: str, keyboard: bool = False) -> bool:
        """keyboard=True: only a typed yes counts (never a spoken one)."""
        return self._confirm(summary, keyboard=keyboard)

    def require(self, summary: str, keyboard: bool = False) -> None:
        if not self.ask(summary, keyboard=keyboard):
            raise Refused("user declined")
