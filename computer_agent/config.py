"""Configuration: three TOML layers merged into one dict."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("COMPUTER_AGENT_CONFIG_DIR") or HOME / ".config/computer-agent")
CODE_DIR = Path(__file__).resolve().parent.parent
DEFAULTS = Path(__file__).with_name("defaults.toml")

OUT_LIMIT = 8_000   # chars of one tool result handed back to the model


# Safety lists: every layer adds, none removes.
UNION = {("files", "deny"), ("files", "deny_write")}
# Tables whose keys are the user's own names.
OPEN = {("apps",), ("llm", "params"), ("commands", "aliases"), ("desktop", "calls"), ("desktop", "panels"),
        ("desktop", "panel_aliases"), ("desktop", "scripts"), ("mcp", "servers")}


def merge(base: dict, over: dict, path: tuple = ()) -> dict:
    """Tables merge key by key; everything else is replaced, except UNION."""
    for key, value in over.items():
        here = (*path, key)
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value, here)
        elif here in UNION and isinstance(base.get(key), list):
            base[key] = base[key] + [v for v in value if v not in base[key]]
        else:
            base[key] = value
    return base


def _unknown(known: dict, given: dict, path: tuple = ()) -> list[str]:
    out = []
    for key, value in given.items():
        here = (*path, key)
        if key not in known:
            out.append(".".join(here))
        elif isinstance(value, dict) and isinstance(known[key], dict) and here not in OPEN:
            out += _unknown(known[key], value, here)
    return out


def unknown_keys(config_dir: Path = CONFIG_DIR) -> dict[str, list[str]]:
    """Per user layer: keys that defaults.toml does not have (a typo, or a
    setting for a part that is not built)."""
    with open(DEFAULTS, "rb") as f:
        known = tomllib.load(f)
    found = {}
    for path in layers(config_dir)[1:]:
        if path.exists():
            with open(path, "rb") as f:
                extra = _unknown(known, tomllib.load(f))
            if extra:
                found[str(path)] = extra
    return found


def layers(config_dir: Path = CONFIG_DIR) -> list[Path]:
    return [DEFAULTS, config_dir / "config.toml", config_dir / "local.toml"]


def load(config_dir: Path = CONFIG_DIR) -> dict:
    """Merged config. `_layers` lists the files that were read."""
    cfg: dict = {}
    read = []
    for path in layers(config_dir):
        if not path.exists():
            continue
        with open(path, "rb") as f:
            try:
                merge(cfg, tomllib.load(f))
            except tomllib.TOMLDecodeError as e:
                raise SystemExit(f"agent: {path}: {e}") from e
        read.append(str(path))
    cfg["_layers"] = read
    return cfg


def xpath(p: str | Path, base: Path | None = None) -> Path:
    """Expand ~ and $VARS and resolve symlinks, so a link cannot lead out of
    the roots. Relative paths are taken from `base` (default: the home directory)."""
    path = Path(os.path.expandvars(os.path.expanduser(str(p))))
    if not path.is_absolute():
        path = (base or HOME) / path
    return path.resolve()


def clip(text: str, limit: int = OUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n…[{len(text) - limit} chars cut]…\n" + text[-limit // 2:]
