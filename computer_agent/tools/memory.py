"""memory tool: notes that go into every later system prompt."""

from __future__ import annotations

from .. import notes
from ..guard import Refused
from ..registry import STRING, Own, Turn, tool

MAX_NOTE = 300


@tool("memory", "Saved notes that stay across conversations (they are shown to you at the start of every "
      "conversation). add: save one short fact the user wants kept (`text`). remove: delete the note that contains "
      "`text`. list: show all notes.",
      {"action": {"type": "string", "enum": ["add", "remove", "list"]}, "text": STRING}, ("action",),
      trusted=True, hint='memory to keep a fact for later conversations ("remember that ...").')
def memory(turn: Turn, action: str, text: str = "") -> str:
    cfg = turn.cfg
    saved = notes.read(cfg)
    text = " ".join(text.split())
    if action == "list":
        return Own("\n".join(f"- {n}" for n in saved) or "no notes")
    if action == "add":
        if not text:
            return "ERROR: add needs text"
        if len(text) > MAX_NOTE:
            raise Refused(f"one short fact per note (at most {MAX_NOTE} characters)")
        if turn.session.outside:
            # A note reaches every later conversation: one planted by a web page
            # or a file would outlive this one. Ask, showing the note.
            turn.guard.require(f"Save this note? It will be shown to the agent in every later conversation.\n"
                               f"  {text}")
        saved.append(text)
    elif action == "remove":
        hits = [n for n in saved if text and text.lower() in n.lower()]
        if len(hits) != 1:
            return f"ERROR: {len(hits)} notes contain {text!r}; be more specific"
        saved.remove(hits[0])
    else:
        return f"ERROR: unknown action {action}"
    notes.write(cfg, saved)
    return Own(f"{action}: ok ({len(saved)} notes)")
