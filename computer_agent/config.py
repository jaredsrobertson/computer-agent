"""Configuration: three TOML layers merged into one dict."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("COMPUTER_AGENT_CONFIG_DIR") or HOME / ".config/computer-agent")
CODE_DIR = Path(__file__).resolve().parent.parent
DEFAULTS = Path(__file__).with_name("defaults.toml")

OUT_LIMIT = 12_000  # chars of tool output handed back to the model


def merge(base: dict, over: dict) -> dict:
    """Tables merge key by key; everything else is replaced."""
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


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
    """Expand ~ and resolve symlinks, so a link cannot lead out of the roots.
    Relative paths are taken from `base` (default: the home directory)."""
    path = Path(os.path.expanduser(str(p)))
    if not path.is_absolute():
        path = (base or HOME) / path
    return path.resolve()


def clip(text: str, limit: int = OUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n…[{len(text) - limit} chars cut]…\n" + text[-limit // 2:]
