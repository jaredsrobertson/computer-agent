"""Reminders: systemd user timers that end in a desktop notification."""

from __future__ import annotations

import datetime as dt
import time

from .. import desktop_env as de
from ..registry import STRING, Turn, tool

UNIT = "agent-timer-"


def _pending() -> list[tuple[str, str]]:
    r = de.run(["systemctl", "--user", "list-units", "--type=timer", "--plain", "--no-legend", f"{UNIT}*"])
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[2] == "active":
            out.append((parts[0].removeprefix(UNIT).removesuffix(".timer"), parts[4]))
    return out


def _set(minutes, at: str, message: str) -> str:
    now = dt.datetime.now()
    if at:
        hh, mm = (int(x) for x in at.strip().split(":")[:2])
        due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if due <= now:
            due += dt.timedelta(days=1)
    elif minutes is not None:
        due = now + dt.timedelta(minutes=float(minutes))
    else:
        return "ERROR: set needs minutes or at (HH:MM)"
    seconds = max(1, round((due - now).total_seconds()))
    text = " ".join((message or "Timer").split())[:200]
    tid = f"{int(time.time() * 1000) % 10**8:08d}"
    r = de.run(["systemd-run", "--user", "--quiet", f"--unit={UNIT}{tid}", f"--on-active={seconds}s",
                "--timer-property=AccuracySec=1s", f"--description={due:%a %H:%M} {text}",
                "notify-send", "-a", "Agent", "-u", "critical", "-i", "alarm-symbolic", "Reminder", text])
    if r.returncode:
        return f"ERROR: systemd-run: {(r.stderr or r.stdout).strip()}"
    return f"reminder {tid} set for {due:%H:%M}" + (f" ({due:%a})" if due.date() != now.date() else "")


@tool("timer", "Reminders as desktop notifications. set: in `minutes` (may be fractional) or `at` HH:MM (24 h, "
      "next occurrence), with `message`. list: pending ones. cancel: `id` from list, or all.",
      {"action": {"type": "string", "enum": ["set", "list", "cancel"]},
       "minutes": {"type": "number"}, "at": {"type": "string", "description": "HH:MM"},
       "message": STRING, "id": {"type": "string", "description": "for cancel: an id from list, or all"}},
      ("action",), trusted=True, hint='timer for reminders ("remind me in 10 minutes to ...").')
def timer(turn: Turn, action: str, minutes: float | None = None, at: str = "", message: str = "",
          id: str = "") -> str:
    if action == "set":
        return _set(minutes, at, message)
    pending = _pending()
    if action == "list":
        return "\n".join(f"{t}: {d}" for t, d in pending) or "no reminders"
    if action == "cancel":
        ids = [t for t, _ in pending] if id.strip().lower() == "all" else [id.strip()]
        if not ids:
            return "no reminders"
        if not all(i.isdigit() for i in ids):
            return "ERROR: cancel needs an id from list, or all"
        for i in ids:
            de.run(["systemctl", "--user", "stop", f"{UNIT}{i}.timer"])
        return f"cancelled {', '.join(ids)}"
    return f"ERROR: unknown action {action}"
