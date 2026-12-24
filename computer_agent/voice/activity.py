"""Is the computer playing sound, or is another program using the microphone?
The wake word is ignored meanwhile. Asked through pactl (PipeWire or
PulseAudio) when a stream changes, so nothing is polled."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable

SETTLE = 0.1        # one action sends several events: look once
RESUME = 1.0        # quiet this long before listening again (gaps between tracks, the room's echo)
RETRY = 5.0
EVENTS = ("sink-input", "source-output")


def reason(playing: list, recording: list, clients: list, pid: int, ignore: list[str]) -> tuple[str, str]:
    """(kind, program): kind is "call" (microphone in use), "audio" (sound is
    playing) or "" (neither). Not counted: this process, streams that are
    paused or muted, loopbacks and filters (always running, the programs
    feeding them are listed themselves), recordings of the output
    (visualizers), and names containing an `ignore` entry."""
    # pactl writes a client's number as a number here and as text in a stream.
    own = {str(c.get("index")) for c in clients
           if str(c.get("properties", {}).get("application.process.id")) == str(pid)}

    def first(streams: list) -> str:
        for s in streams:
            p = s.get("properties", {})
            names = [p[k] for k in ("application.name", "node.name") if p.get(k)]
            if (s.get("corked") or s.get("mute") or str(s.get("client")) in own or p.get("node.link-group")
                    or "true" in (p.get("stream.capture.sink"), p.get("stream.monitor"))
                    or any(i.lower() in n.lower() for i in ignore for n in names)):
                continue
            return names[0] if names else "unknown program"
        return ""

    if name := first(recording):
        return "call", name
    if name := first(playing):
        return "audio", name
    return "", ""


def _env() -> dict:
    return {**os.environ, "LC_ALL": "C"}        # event names and numbers are translated otherwise


def _list(what: str) -> list:
    r = subprocess.run(["pactl", "-f", "json", "list", what], capture_output=True, text=True, errors="replace",
                       timeout=5, stdin=subprocess.DEVNULL, env=_env(), check=True)
    return json.loads(r.stdout or "[]")


class Activity:
    """`now` is the current (kind, program), kept up to date by a thread.
    When pactl fails, it is empty: the wake word keeps working."""

    def __init__(self, ignore: list[str], on_error: Callable[[str], None] = lambda m: None):
        self.now = ("", "")
        self.ignore, self.on_error = ignore, on_error
        self.events: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def look(self) -> tuple[str, str]:
        return reason(_list("sink-inputs"), _list("source-outputs"), _list("clients"), os.getpid(), self.ignore)

    def _read(self, proc) -> None:
        for line in proc.stdout:
            if any(e in line for e in EVENTS):
                self.events.put(True)
        self.events.put(False)                  # the sound server went away

    def _next(self, timeout: float | None) -> bool:
        """Wait for a change. False: none within `timeout`."""
        try:
            alive = self.events.get(timeout=timeout)
        except queue.Empty:
            return False
        time.sleep(SETTLE)
        while not self.events.empty():
            alive = self.events.get() and alive
        if not alive:
            raise RuntimeError("the sound server went away")
        return True

    def _follow(self) -> None:
        proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, text=True, errors="replace", env=_env())
        self.events = queue.Queue()
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()
        try:
            while True:
                found = self.look()
                if found[0] or not self.now[0]:
                    self.now = found
                    self._next(None)
                elif not self._next(RESUME):
                    self.now = found
        finally:
            proc.kill()
            proc.wait()

    def _run(self) -> None:
        said = ""
        while True:
            try:
                self._follow()
            except Exception as e:
                self.now = ("", "")
                if str(e) != said:              # once per problem, not every few seconds
                    said = str(e)
                    self.on_error(f"cannot tell whether audio is playing: {type(e).__name__}: {e}")
            time.sleep(RETRY)
