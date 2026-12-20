"""Documents and the screen: text from PDFs and text files, a vision model for
images and screenshots (OCR with tesseract when the model cannot see)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import desktop_env as de
from ..guard import Refused
from ..llm import LLMError
from ..registry import STRING, Own, Turn, tool

IMAGES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
MAX_TEXT = 2_000_000


def _see(turn: Turn, path: Path, question: str, what: str) -> str:
    llm = turn.session.llm
    model = turn.cfg["llm"].get("vision_model") or llm.model
    try:
        return f"[{what}, {model}] {llm.look(path, question, model)}"
    except LLMError as e:
        why = f"{model} could not look at it ({str(e)[:160]})"
    if not shutil.which("tesseract"):
        return f"ERROR: {why}; no tesseract for an OCR fallback"
    r = subprocess.run(["tesseract", str(path), "-"], capture_output=True, text=True, timeout=60)
    return f"({why}) Text in the {what}, OCR:\n{r.stdout.strip() or '(none)'}"


def _pdf(cfg: dict, p: Path) -> str:
    if not shutil.which("pdftotext"):
        return "ERROR: pdftotext is not installed (package poppler)"
    pages = int(cfg["documents"]["max_pages"])
    r = subprocess.run(["pdftotext", "-l", str(pages), "-layout", str(p), "-"], capture_output=True, text=True,
                       timeout=60)
    if r.returncode:
        return f"ERROR: pdftotext: {r.stderr.strip()[:300]}"
    text = r.stdout.strip()
    if not text:
        return f"{p.name}: no text layer (a scan?). Ask for an image of the page instead."
    return f"{p.name} (first {pages} pages at most):\n{text}"


@tool("read_document", "Read a PDF, an image (described by a vision model, text included) or a text file under "
      "the readable roots. `question`: what to look for in an image.",
      {"path": STRING, "question": STRING}, ("path",),
      hint="read_document for PDFs and images (downloads, documents); look_at_screen for what is on screen.")
def read_document(turn: Turn, path: str, question: str = "") -> str:
    p = turn.guard.path(path, read=True)
    if not p.is_file():
        return f"ERROR: {p} is not a file"
    ext = p.suffix.lower()
    if ext in IMAGES:
        out = _see(turn, p, question or "Describe this image in detail, including any text in it.", "image")
    elif ext == ".pdf":
        out = _pdf(turn.cfg, p)
    elif p.stat().st_size > MAX_TEXT:
        raise Refused(f"file over {MAX_TEXT // 1_000_000} MB")
    else:
        data = p.read_bytes()
        if b"\0" in data[:4096]:
            return f"ERROR: {p.name} looks binary; supported: PDF, images, text"
        out = data.decode("utf-8", errors="replace")
    return out if turn.guard.outside(p) else Own(out)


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
        return _see(turn, Path(name), question, "screen")
    finally:
        os.unlink(name)
