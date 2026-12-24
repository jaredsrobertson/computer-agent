"""Exact phrases that need no model: they act at once, also while the model is
not loaded. Only whole requests of a known shape with a known name match;
everything else goes to the model. Text and voice both come through here."""

from __future__ import annotations

import datetime as dt
import re

from .registry import FAILED, Turn, dispatch
from .tools.desktop import norm, theme_ids

# "play it again", "play something calm": the model has to work out what is meant.
VAGUE = re.compile(r"(it|that|this|them|these|those|again|something|anything|some|any|my|the (next|last|previous|same)|"
                   r"next|previous|music|a (song|playlist|game|video))\b", re.I)
# "play X and open Y": two requests.
TWO = re.compile(r"\b(and|then) (also )?(open|launch|start|close|switch|change|set|lock|remind|tell|show|turn|play|"
                 r"search)\b", re.I)


def match(cfg: dict, tools: dict, text: str, phrase: str = "computer") -> tuple[str, dict] | None:
    """The tool call a request stands for, or None. ("", {}) is the time."""
    said = " ".join(text.split()).strip(" .!?,")
    said = re.sub(rf"^(hey |ok |okay )?{re.escape(phrase)}\b[ ,.!]*", "", said, flags=re.I)
    said = re.sub(r"^please,? |,? please$", "", said, flags=re.I)
    low = said.lower()
    desktop = cfg.get("desktop", {})

    if re.fullmatch(r"what time is it|what'?s the time", low):
        return "", {}
    if "music" in tools and (m := re.fullmatch(r"play (.+)", said, re.I)):
        query = m[1]
        return None if VAGUE.match(query) or TWO.search(query) else ("music", {"action": "play", "query": query})
    if "desktop" in tools and re.fullmatch(r"lock (the |my )?(screen|computer|laptop|session)", low):
        return "desktop", {"action": "lock"}
    if "ui" in tools and desktop.get("close_panels") and re.fullmatch(r"close (all |the )?(panels?|menus?)", low):
        return "ui", {"panel": "close"}
    if m := re.fullmatch(r"(open|launch|start|show)( me)?( the| my)? (.+?)( app| panel| menu)?", low):
        verb, name, kind = m[1], m[4], (m[5] or "").strip()
        key = name.replace(" ", "_").replace("-", "_")
        key = desktop.get("panel_aliases", {}).get(key, key)
        if "launch_app" in tools and verb != "show" and kind in ("", "app") and name in map(str.lower, cfg["apps"]):
            return "launch_app", {"name": name}
        if "ui" in tools and verb in ("open", "show") and kind != "app" and key in desktop["panels"]:
            return "ui", {"panel": key}
        return None
    if "theme" in tools:
        if low in ("next theme", "switch theme", "change theme", "change the theme"):
            return "theme", {"name": "next"}
        m = re.fullmatch(r"(?:(?:switch|change|set)(?: the)?(?: theme)? to )?(?:the )?(.+?)( theme)?", low)
        if m and (m[2] or low.startswith(("switch", "change", "set"))):
            hit = [i for i in theme_ids(cfg) if norm(i) == norm(m[1])]
            if hit:
                return "theme", {"name": hit[0]}
    return None


REPLIES = {"lock": "Locked.", "close": "Closed."}


def answer(turn: Turn, text: str) -> str | None:
    """Do a direct request and return the reply; None: it is not one."""
    found = match(turn.cfg, turn.session.tools(), text)
    if found is None:
        return None
    name, args = found
    if not name:
        return f"It's {dt.datetime.now():%-I:%M %p}."
    if turn.on_tool:
        turn.on_tool(name, args)
    out = dispatch(turn, name, args)
    if out.startswith(FAILED):
        if turn.on_tool:
            turn.on_tool(name, args, result=out)
        return "That did not work: " + out.split(": ", 1)[-1]
    if name == "music":
        return re.sub(r"^playing( \w+:)? ", "Playing ", out) + "."
    if name == "launch_app":
        return f"Opening {args['name']}."
    if name == "theme":
        return "Theme changed."
    return REPLIES.get(args.get("action") or args.get("panel"), "Done.")
