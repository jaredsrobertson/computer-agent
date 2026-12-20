"""Text -> sentences -> Kokoro -> speakers, on its own thread: the first
sentence plays while the model is still writing the next. stop() cuts it off."""

from __future__ import annotations

import queue
import re
import threading
import time
from collections.abc import Callable

SPLIT = re.compile(r"(?<=[.!?;:])\s+|\n+")
MARKUP = re.compile(r"[*_#`>|]+|-{2,}|\[(.*?)\]\(.*?\)|^\[\d{1,2}:\d\d\]")      # last: an echoed time prefix


def kokoro(v: dict, directory) -> Callable[[str], tuple]:
    """A synthesize(text) -> (samples, rate) function for [voice].kokoro_voice."""
    from kokoro_onnx import Kokoro
    k = Kokoro(str(directory / v["kokoro_model"]), str(directory / "voices-v1.0.bin"))
    voice, speed = v["kokoro_voice"], float(v.get("tts_speed", 1.0))
    lang = "en-gb" if voice[:1] == "b" else "en-us"
    return lambda text: k.create(text, voice=voice, speed=speed, lang=lang)


class Speaker:
    def __init__(self, synthesize: Callable[[str], tuple], play: Callable, stop_audio: Callable,
                 on_error: Callable[[str], None] = lambda m: None):
        self.synthesize, self._play_audio, self._stop_audio = synthesize, play, stop_audio
        self.on_error = on_error
        self.q: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.idle = threading.Event()
        self.idle.set()
        self.pending, self.gen, self.buf = 0, 0, ""
        threading.Thread(target=self._run, daemon=True).start()

    # --- the agent's text comes in --------------------------------------------
    def feed(self, piece: str) -> None:
        self.buf += piece
        parts = SPLIT.split(self.buf)
        self.buf = parts.pop()
        if len(self.buf) > 220:                 # a long clause without punctuation: cut at a comma or space
            cut = max(self.buf.rfind(", ", 0, 200), self.buf.rfind(" ", 0, 200))
            if cut > 40:
                parts.append(self.buf[:cut + 1])
                self.buf = self.buf[cut + 1:]
        for p in parts:
            self._put(p)

    def flush(self) -> None:
        buf, self.buf = self.buf, ""
        self._put(buf)

    def say(self, text: str) -> None:
        self.feed(text)
        self.flush()
        self.idle.wait()

    def _put(self, text: str) -> None:
        text = " ".join(MARKUP.sub(r"\1", text).split())
        if not any(c.isalnum() for c in text):
            return
        with self.lock:
            self.pending += 1
            self.idle.clear()
            self.q.put((self.gen, text))

    def busy(self) -> bool:
        return not self.idle.is_set()

    def wait(self) -> None:
        self.idle.wait()

    def stop(self) -> None:
        with self.lock:
            self.gen += 1
            self.buf = ""
        self._stop_audio()

    # --- worker -----------------------------------------------------------------
    def _run(self) -> None:
        while True:
            gen, text = self.q.get()
            try:
                if gen == self.gen:
                    samples, rate = self.synthesize(text)
                    if gen == self.gen:
                        self._play_audio(samples, rate, lambda g=gen: g != self.gen)
            except Exception as e:
                self.on_error(f"speech output failed: {e}")
            finally:
                with self.lock:
                    self.pending -= 1
                    if self.pending == 0:
                        self.idle.set()


def sounddevice_player(sd, device):
    """play(samples, rate, cancelled) and stop() on sounddevice."""
    def play(samples, rate, cancelled):
        sd.play(samples, rate, device=device)
        stream = sd.get_stream()
        while stream.active:
            if cancelled():
                sd.stop()
                return
            time.sleep(0.02)
    return play, sd.stop
