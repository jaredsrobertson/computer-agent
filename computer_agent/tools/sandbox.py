"""python: run code in a bubblewrap sandbox. Read-only system, empty home and
/tmp, no network, limits on memory and CPU time. For calculations and data
work on what is already in the conversation, not for touching this machine."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ..guard import Refused
from ..registry import STRING, Own, Turn, tool

HIDDEN = ("/tmp", "/run", "/home", "/root", "/mnt", "/media", "/srv", "/var")


def argv(bwrap: str, interpreter: str) -> list[str]:
    """The system's Python by default: it lives under /usr, which the sandbox
    sees read-only, so nothing of the user's home has to be mapped back in.
    (A venv's python is a symlink into the home directory, which is hidden.)"""
    exe = Path(interpreter).resolve()
    out = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    # Empty over each directory that exists. A missing one cannot be mounted
    # over: bwrap would have to create it in the read-only root, and fail.
    for d in HIDDEN:
        if Path(d).is_dir() and not Path(d).is_symlink():
            out += ["--tmpfs", d]
    if any(Path(d) in exe.parents for d in HIDDEN):     # an interpreter in a hidden place: map its install back
        prefix = str(exe.parent.parent)
        out += ["--ro-bind", prefix, prefix]
    return out + ["--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                  "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin", "--setenv", "LANG", "C.UTF-8",
                  "--chdir", "/tmp", str(exe), "-I", "-"]


def prelude(cfg: dict) -> str:
    memory = int(cfg["memory_mb"]) * 2**20
    cpu = int(cfg["timeout"])
    return (f"import resource as _r\n_r.setrlimit(_r.RLIMIT_AS, ({memory}, {memory}))\n"
            f"_r.setrlimit(_r.RLIMIT_CPU, ({cpu}, {cpu}))\ndel _r\n")


@tool("python", "Run Python code in a sandbox and get its printed output. By design it has no network and no "
      "access to the user's files (errors about those are expected, not faults). For calculations, conversions, "
      "parsing text already in the conversation. Standard library only (no pip packages: zoneinfo for time "
      "zones, datetime, math, json). print() what you need.",
      {"code": STRING}, ("code",), trusted=True,
      when=lambda cfg: bool(cfg["python"].get("enabled")) and bool(shutil.which("bwrap"))
      and Path(cfg["python"]["interpreter"]).exists(),
      hint="python for exact calculations (dates, units, math).")
def python(turn: Turn, code: str) -> str:
    cfg = turn.cfg["python"]
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise Refused("bubblewrap (bwrap) is not installed: no sandbox, so no python tool")
    try:
        r = subprocess.run(argv(bwrap, cfg["interpreter"]), input=prelude(cfg) + code, capture_output=True, text=True,
                           timeout=int(cfg["timeout"]) + 5)
    except subprocess.TimeoutExpired:
        return f"ERROR: stopped after {cfg['timeout']} s"
    if r.stderr.startswith("bwrap:"):           # the sandbox itself failed, the code never ran
        return f"ERROR: sandbox could not start: {r.stderr.strip()[:500]}"
    out = (r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")).strip()
    return Own(f"exit {r.returncode}\n{out or '(no output: print() what you need)'}")
