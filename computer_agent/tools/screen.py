"""look_at_screen: a screenshot of the focused monitor goes to the model
itself, which must take images (llama-server with its mmproj file)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from .. import desktop_env as de
from ..llm import LLMError
from ..registry import STRING, Turn, tool


def _focused_output() -> str | None:
    r = de.run(["hyprctl", "monitors", "-j"])
    try:
        return next((m["name"] for m in json.loads(r.stdout or "[]") if m.get("focused")), None)
    except json.JSONDecodeError:
        return None


@tool("look_at_screen", "Take a screenshot of the focused monitor and answer `question` about it (what is open, "
      "an error message, text on screen).", {"question": STRING}, ("question",),
      when=lambda cfg: bool(shutil.which("grim")))
def look_at_screen(turn: Turn, question: str) -> str:
    fd, name = tempfile.mkstemp(prefix="agent-screen-", suffix=".png")
    os.close(fd)
    try:
        output = _focused_output()
        r = de.run(["grim", *(["-o", output] if output else []), name], timeout=20)
        if r.returncode:
            return f"ERROR: grim: {(r.stderr or r.stdout).strip()}"
        llm = turn.session.llm
        try:
            return f"[screen] {llm.look(Path(name), question)}"
        except LLMError as e:
            return f"ERROR: {llm.model} could not look at the screen (does it take images?): {str(e)[:200]}"
    finally:
        os.unlink(name)
