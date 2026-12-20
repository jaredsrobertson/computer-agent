"""Music tool: drives the desktop shell's music panel over IPC."""

from __future__ import annotations

import time

from .. import desktop_env as de
from ..registry import Own, Turn, tool

SIMPLE = ("toggle", "next", "previous", "open", "close")


@tool("music", "Control music (the desktop's music panel). play: search and play the best match for `query` "
      "(song, artist, album or playlist). toggle: pause/resume. next, previous. open/close: show/hide the "
      "panel. volume: set 0-100.",
      {"action": {"type": "string", "enum": ["play", *SIMPLE, "volume"]},
       "query": {"type": "string", "description": "for play"},
       "level": {"type": "integer", "description": "for volume, 0-100"}}, ("action",),
      when=lambda cfg: bool(cfg.get("desktop", {}).get("calls", {}).get("music_play")),
      hint='music for songs and artists by name and for play/pause/next ("play X" means music(action=play, '
           "query=X), not a browser).")
def music(turn: Turn, action: str, query: str = "", level: int | None = None) -> str:
    cfg = turn.cfg
    if action == "play":
        if not query.strip():
            return "ERROR: play needs a query"
        de.ipc(cfg, "music_play", query.strip())
        status = ""
        for _ in range(30):            # search and start, usually 1-3 s
            time.sleep(0.5)
            status = de.ipc(cfg, "music_status")
            if not status.startswith("searching"):
                break
        if status.startswith("error"):
            return f"ERROR: {status[7:]}"
        return status or "requested (no status from the music panel)"
    if action == "volume":
        if level is None:
            return "ERROR: volume needs level 0-100"
        level = max(0, min(100, int(level)))
        de.ipc(cfg, "music_volume", level)
        return Own(f"volume {level}")
    if action not in SIMPLE:
        return f"ERROR: unknown action {action}"
    de.ipc(cfg, f"music_{action}")
    return Own(f"{action}: ok")
