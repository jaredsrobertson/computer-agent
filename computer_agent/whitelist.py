"""Command whitelist entries. An entry names the fixed first words of a
command and, word by word, what may follow. Nothing else is accepted: an
argument the entry does not provide for is a refusal, not a pass.

    uptime                               exactly this
    systemctl --user status NAME         one name (unit, package, theme ...)
    pacman -Q NAME?                      at most one name
    dotfiles diff [--stat] PATH...       optional flag, any number of paths
    journalctl -u NAME [-n NUMBER]       flag that takes a value
    dotfiles commit -m TEXT              one free-text argument
    dotfiles restore WPATH WPATH...      paths the command writes

    NAME     letters, digits and @ . : + ~ ^ _ -
    NUMBER   digits
    PATH     a path the file guard allows for reading
    WPATH    a path the file guard allows for writing (deny_write and the
             agent's own files are refused, as for edit_file)
    TEXT     anything that does not start with a dash
    X?       optional          X...     zero or more
    [-f] [-n NUMBER]           optional flag, anywhere after the fixed words
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field

KINDS = ("NAME", "NUMBER", "PATH", "WPATH", "TEXT")
_NAME = re.compile(r"[\w@.:+~^-]+")
_SLOT = re.compile(rf"({'|'.join(KINDS)})(\?|\.\.\.)?")


class NoMatch(Exception):
    """argv starts like the entry but its arguments are not what it allows."""


@dataclass(frozen=True)
class Entry:
    text: str
    fixed: tuple[str, ...]                              # leading literal words
    slots: tuple[tuple[str, str], ...] = ()             # (kind, "" | "?" | "...") in order
    flags: dict[str, tuple[str, ...]] = field(default_factory=dict)     # flag -> kinds of its values

    @classmethod
    def parse(cls, text: str) -> Entry:
        words = shlex.split(text.replace("[", " [ ").replace("]", " ] "))
        fixed: list[str] = []
        slots: list[tuple[str, str]] = []
        flags: dict[str, tuple[str, ...]] = {}
        i = 0
        while i < len(words):
            word = words[i]
            if word == "[":
                end = words.index("]", i) if "]" in words[i:] else -1
                group = words[i + 1:end]
                if end < 0 or not group or not group[0].startswith("-") or any(v not in KINDS for v in group[1:]):
                    raise ValueError(f"whitelist entry {text!r}: bad [flag] group")
                flags[group[0]] = tuple(group[1:])
                i = end
            elif m := _SLOT.fullmatch(word):
                slots.append((m[1], m[2] or ""))
            elif slots or flags:
                raise ValueError(f"whitelist entry {text!r}: fixed word {word!r} after a placeholder")
            else:
                fixed.append(word)
            i += 1
        if not fixed:
            raise ValueError(f"whitelist entry {text!r}: no command")
        return cls(text, tuple(fixed), tuple(slots), flags)

    def starts(self, argv: list[str]) -> bool:
        return tuple(argv[: len(self.fixed)]) == self.fixed

    def check(self, argv: list[str], check_path: Callable[[str, bool], object]) -> None:
        """Raise NoMatch unless the words after the fixed part are allowed.
        check_path(arg, write) raises the guard's own refusal."""
        def value(kind: str, arg: str) -> None:
            ok = (not arg.startswith("-")) and (
                kind in ("TEXT", "PATH", "WPATH") or (kind == "NAME" and _NAME.fullmatch(arg)) or
                (kind == "NUMBER" and arg.isdigit()))
            if not ok:
                raise NoMatch(f"{arg!r} is not a {kind.lower()}")
            if kind in ("PATH", "WPATH"):
                check_path(arg, kind == "WPATH")

        rest = list(argv[len(self.fixed):])
        slots = list(self.slots)
        seen: set[str] = set()
        while rest:
            arg = rest.pop(0)
            if arg in self.flags and arg not in seen:
                seen.add(arg)
                for kind in self.flags[arg]:
                    if not rest:
                        raise NoMatch(f"{arg} needs a {kind.lower()}")
                    value(kind, rest.pop(0))
            elif arg.startswith("-") or not slots:
                raise NoMatch(f"{arg!r} is not allowed here")
            else:
                kind, count = slots[0]
                value(kind, arg)
                if count != "...":
                    slots.pop(0)
        missing = [kind for kind, count in slots if not count]
        if missing:
            raise NoMatch(f"missing {missing[0].lower()}")
