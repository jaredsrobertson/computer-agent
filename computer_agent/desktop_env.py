"""Reaching the graphical session: its environment, Hyprland, and the desktop
shell's IPC. Everything specific to one desktop (IPC command, function names,
script paths) comes from the [desktop] config; with nothing configured these
helpers report that instead of guessing."""

from __future__ import annotations

import functools
import os
import shlex
import shutil
import subprocess

from .config import xpath
from .guard import Refused

SESSION_KEYS = ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


@functools.lru_cache(maxsize=1)
def _session_vars() -> tuple:
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return ()
    return tuple((k, v) for k, _, v in (ln.partition("=") for ln in out.splitlines()) if k in SESSION_KEYS)


def session_env() -> dict:
    """This process's environment plus the graphical session's (from the
    systemd user manager), so desktop commands work when run over SSH."""
    env = dict(os.environ)
    for key, value in _session_vars():
        env.setdefault(key, value)
    return env


def run(argv: list[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          env=session_env())


def result(r: subprocess.CompletedProcess, done: str) -> str:
    """`done` when the command succeeded, else what it said."""
    if not r.returncode:
        return done
    out = (r.stderr + r.stdout).strip()
    return f"ERROR: `{shlex.join(r.args)}` exited {r.returncode}" + (f": {out[:500]}" if out else " (no output)")


def command(cfg: dict, key: str, *args) -> list[str]:
    """argv for a configured [desktop.scripts] entry plus arguments."""
    line = cfg.get("desktop", {}).get("scripts", {}).get(key)
    if not line:
        raise Refused(f"{key} is not set up on this desktop ([desktop.scripts].{key})")
    head, *rest = shlex.split(line)
    return [str(xpath(head)) if head.startswith(("~", "/")) else head, *rest, *map(str, args)]


# --- desktop shell IPC ------------------------------------------------------------
def ipc(cfg: dict, name: str, *args) -> str:
    """Call the desktop shell function configured as [desktop.calls].<name>."""
    desktop = cfg.get("desktop", {})
    fn = desktop.get("calls", {}).get(name)
    if not (desktop.get("ipc") and fn):
        raise Refused(f"{name} is not set up on this desktop ([desktop].ipc, [desktop.calls].{name})")
    return ipc_raw(cfg, fn, *args)


def ipc_raw(cfg: dict, fn: str, *args) -> str:
    r = run([*shlex.split(cfg["desktop"]["ipc"]), fn, *map(str, args)])
    if r.returncode:
        raise RuntimeError(f"desktop shell {fn}: {(r.stderr or r.stdout).strip() or r.returncode}")
    return r.stdout.strip()


_last_state = None


def state(cfg: dict, value: str) -> None:
    """Activity indicator on the bar: idle | listening | recording | thinking |
    speaking. Failures are ignored; without a configured call it does nothing."""
    global _last_state
    desktop = cfg.get("desktop", {})
    fn = desktop.get("calls", {}).get("state")
    if value == _last_state or not (desktop.get("ipc") and fn):
        return
    argv = [*shlex.split(desktop["ipc"]), fn, value]
    if not shutil.which(argv[0]):
        return
    _last_state = value
    try:        # a local IPC call: milliseconds
        subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, env=session_env(), timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


# --- Hyprland ---------------------------------------------------------------------
def dispatch(expression: str, done: str = "ok") -> str:
    """hyprctl dispatch with a Lua dispatcher expression (Hyprland Lua config)."""
    r = run(["hyprctl", "dispatch", expression])
    out = (r.stdout + r.stderr).strip()
    if r.returncode or (out and out.lower() != "ok"):
        return f"ERROR: hyprctl: {out or r.returncode}"
    return done


@functools.lru_cache(maxsize=1)
def _uwsm() -> bool:
    try:
        return run(["uwsm", "check", "is-active"], timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def launch(cmd: str) -> str:
    """Start `cmd` through Hyprland, so it lands on the session's screen even
    when the agent runs over SSH; under uwsm as its own app unit."""
    if "]==]" in cmd:
        raise Refused("unsupported characters in command")
    if _uwsm():
        cmd = f"uwsm app -- {cmd}"
    return dispatch(f"hl.dsp.exec_cmd([==[{cmd}]==])")     # a Lua long string needs no escaping
