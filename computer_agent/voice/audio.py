"""Microphone frames and short tones."""

from __future__ import annotations

import queue
import threading
from math import gcd

RATE = 16000
FRAME = 1280            # 80 ms: what openWakeWord takes


class Mic:
    """16 kHz mono int16 frames from [voice].input_device (empty: the system
    default). A device that cannot open at 16 kHz is resampled."""

    def __init__(self, v: dict, device=None):
        import numpy as np
        import sounddevice as sd
        self.np, self.sd = np, sd
        dev = device if device not in (None, "") else (v.get("input_device") or None)
        self.dev = int(dev) if isinstance(dev, str) and dev.isdigit() else dev
        self.gain = float(v.get("input_gain", 1.0))
        info = sd.query_devices(self.dev, "input")
        self.name, self.index = info["name"], info["index"]
        try:
            sd.check_input_settings(device=self.dev, samplerate=RATE, channels=1, dtype="int16")
            self.rate = RATE
        except Exception:
            self.rate = int(info["default_samplerate"])

    def describe(self) -> str:
        resampled = "" if self.rate == RATE else f", {self.rate} Hz resampled"
        return f"[{self.index}] {self.name}{resampled}, gain {self.gain:g}"

    def frames(self):
        np = self.np
        block = FRAME if self.rate == RATE else round(FRAME * self.rate / RATE)
        g = gcd(RATE, self.rate)
        # int16: what openWakeWord and Whisper are fed, and what PortAudio's
        # path into PipeWire handles reliably (float32 came back saturated).
        with self.sd.InputStream(samplerate=self.rate, channels=1, dtype="int16", blocksize=block,
                                 device=self.dev) as stream:
            while True:
                x, _ = stream.read(block)
                x = x[:, 0].copy()
                if self.rate == RATE and self.gain == 1.0:
                    yield x
                    continue
                f = x.astype(np.float32)
                if self.rate != RATE:
                    from scipy.signal import resample_poly
                    f = resample_poly(f, RATE // g, self.rate // g)
                yield np.clip(f * self.gain, -32768, 32767).astype(np.int16)


class Feed:
    """One reader thread for the mic; everything else takes frames from its
    queue. When nobody reads, the oldest frames are dropped."""

    def __init__(self, frames):
        self.q: queue.Queue = queue.Queue(maxsize=64)
        self.error: Exception | None = None
        threading.Thread(target=self._run, args=(frames,), daemon=True).start()

    def _run(self, frames) -> None:
        try:
            for frame in frames:
                while True:
                    try:
                        self.q.put_nowait(frame)
                        break
                    except queue.Full:
                        try:
                            self.q.get_nowait()
                        except queue.Empty:
                            pass
        except Exception as e:
            self.error = e

    def flush(self) -> None:
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    def get(self, timeout: float = 0.2):
        """The next frame, or None after `timeout` (callers check flags meanwhile)."""
        if self.error:
            raise RuntimeError(f"mic stopped: {self.error}")
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


def inputs() -> str:
    import sounddevice as sd
    default = sd.default.device[0]
    return "\n".join(f" {'*' if d['index'] == default else ' '}[{d['index']:2}] {d['name']}  "
                     f"({int(d['default_samplerate'])} Hz)" for d in sd.query_devices() if d["max_input_channels"] > 0)
