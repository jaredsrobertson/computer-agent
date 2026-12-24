"""Music tool: starts music in the desktop shell's music panel over IPC."""

from __future__ import annotations

import time

from .. import desktop_env as de
from ..registry import Turn, tool


@tool("music", "Play music on this machine. play: search and play the best match for `query` (song, artist, album "
      "or playlist). open/close: show/hide the music panel.",
      {"action": {"type": "string", "enum": ["play", "open", "close"]},
       "query": {"type": "string", "description": "for play"}}, ("action",),
      when=lambda cfg: bool(cfg.get("desktop", {}).get("calls", {}).get("music_play")),
      hint='music for songs, artists and playlists by name ("play X" means music(action=play, query=X), not a '
           "browser).")
def music(turn: Turn, action: str, query: str = "") -> str:
    cfg = turn.cfg
    if action in ("open", "close"):
        de.ipc(cfg, f"music_{action}")
        return f"{action}: ok"
    if action != "play":
        return f"ERROR: unknown action {action}"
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
