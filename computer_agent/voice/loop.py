"""The voice loop.

    wake word or push-to-talk -> beep -> record until quiet -> Whisper
    -> agent (reply spoken sentence by sentence) -> short follow-up window
    -> back to waiting; the conversation ends there (history and the
       outside-content mark are cleared)

While the agent thinks or speaks, the wake word or push-to-talk interrupts it.
Approvals are a spoken two-digit code. Anything that needs a typed approval
(file writes, shell, coding jobs) is refused by voice.
"""

from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .. import desktop_env as de
from ..config import xpath
from . import confirm as code
from .audio import FRAME, RATE

STOP_WORDS = {"stop", "cancel", "never mind", "nevermind", "nothing", "forget it", "stop it", "quiet", "be quiet"}
PIDFILE = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "computer-agent-voice.pid"


def status(msg: str) -> None:
    print(f"\033[2m[voice] {msg}\033[0m", file=sys.stderr, flush=True)


@dataclass
class Parts:
    """What the loop needs from the audio side; tests pass stand-ins."""
    feed: object                                # .get(timeout) -> frame | None, .flush()
    wake: Callable                              # frame -> score
    wake_reset: Callable[[], None]
    speech: Callable                            # frame -> speech probability
    speech_reset: Callable[[], None]
    transcribe: Callable                        # float32 audio -> text
    speaker: object                             # .feed .flush .say .busy .wait .stop
    beep: Callable[..., None]
    concat: Callable                            # list of int16 frames -> float32 audio


class Voice:
    def __init__(self, cfg: dict, parts: Parts, phrase: str):
        self.cfg, self.v, self.p, self.phrase = cfg, cfg["voice"], parts, phrase
        self.ptt = threading.Event()                # SIGUSR1 from `agent --ptt`
        self.confirming = threading.Event()         # the barge-in watcher leaves the mic alone
        flag = cfg.get("desktop", {}).get("gaming_flag", "")
        self.gaming_flag = xpath(flag) if flag else None

    # --- gaming mode -----------------------------------------------------------
    def gaming(self) -> bool:
        return bool(self.gaming_flag and self.gaming_flag.exists())

    # --- listening ----------------------------------------------------------------
    def wait_wake(self) -> str:
        """Block until the wake word or push-to-talk; ignore both in gaming mode."""
        self.p.wake_reset()
        self.p.feed.flush()
        self.ptt.clear()
        while True:
            frame = self.p.feed.get()
            if self.gaming():
                self.ptt.clear()
                continue
            if self.ptt.is_set():
                self.ptt.clear()
                return "push-to-talk"
            if frame is not None and (score := self.p.wake(frame)) >= self.v["threshold"]:
                return f"{score:.2f}"

    def listen(self, start_timeout: float = 6.0, quiet: bool = False) -> str:
        """Record one request: starts on speech (VAD, not loudness), ends after
        [voice].silence_ms without it, or at max_record_s."""
        step = FRAME / RATE
        on, off = self.v["vad_on"], self.v["vad_off"]
        need_quiet = self.v["silence_ms"] / 1000
        pre: list = []                  # ~0.3 s before speech, so the first word is not clipped
        frames: list = []
        started, silent, t = False, 0.0, 0.0
        self.p.speech_reset()
        self.p.feed.flush()
        while True:
            frame = self.p.feed.get(timeout=1.0)
            if frame is None:
                continue
            t += step
            if t <= 0.25:               # the beep's tail
                continue
            prob = self.p.speech(frame)
            if not started:
                pre = (pre + [frame])[-4:]
                if prob >= on:
                    started, frames = True, pre[:]
                    de.state(self.cfg, "recording")
                elif t > start_timeout:
                    if not quiet:
                        status(f"no speech within {start_timeout:g} s")
                    return ""
                continue
            frames.append(frame)
            silent = 0.0 if prob >= off else silent + step
            if silent >= need_quiet or t >= self.v["max_record_s"]:
                break
        status(f"recorded {len(frames) * step:.1f} s, transcribing")
        return self.p.transcribe(self.p.concat(frames)).strip()

    def watch(self, busy: Callable[[], bool]) -> bool:
        """While busy(): the wake word or push-to-talk interrupts. True if it did.
        The wake word competes with the agent's own voice from the speakers, so
        it has its own, usually lower, threshold; the best score is reported."""
        barge = self.v.get("barge_in", True)
        limit = float(self.v.get("barge_threshold") or self.v["threshold"])
        self.p.wake_reset()
        self.ptt.clear()
        peak = 0.0
        try:
            while busy():
                if self.confirming.is_set():
                    time.sleep(0.05)
                    continue
                frame = self.p.feed.get(timeout=0.05)
                if self.ptt.is_set():
                    self.ptt.clear()
                    return True
                if barge and frame is not None:
                    score = self.p.wake(frame)
                    peak = max(peak, score)
                    if score >= limit:
                        return True
            return False
        finally:
            if barge and peak > 0.05:
                status(f"best wake-word score while busy: {peak:.2f} (barge_threshold {limit:g})")

    # --- talking with the agent -------------------------------------------------------
    def respond(self, agent, text: str, on_tool=None) -> bool:
        """Ask the agent and speak the reply as it streams. True if interrupted."""
        sp, out = self.p.speaker, {}

        def on_text(piece: str) -> None:
            if not agent.cancel.is_set():
                print(piece, end="", flush=True)
                sp.feed(piece)

        def run() -> None:
            try:
                out["reply"] = agent.ask(text, on_tool=on_tool, on_text=on_text)
            except Exception as e:
                out["error"] = e
            finally:
                if not agent.cancel.is_set():
                    sp.flush()

        worker = threading.Thread(target=run, daemon=True)
        worker.start()

        def busy() -> bool:
            de.state(self.cfg, "speaking" if sp.busy() else "thinking")
            return worker.is_alive() or sp.busy()

        if self.watch(busy):
            agent.cancel.set()
            sp.stop()
            print("\n[interrupted]", file=sys.stderr)
            worker.join()
            return True
        print()
        if "error" in out:
            status(f"error: {out['error']}")
            sp.say(f"Error: {str(out['error'])[:200]}")
        return False

    def confirm(self, summary: str, keyboard: bool = False) -> bool:
        """The approval function for the guard while in voice mode."""
        self.confirming.set()
        try:
            self.p.speaker.wait()
            print(f"\n── approval (voice) ──\n{summary}", file=sys.stderr)
            if keyboard:
                self.p.speaker.say("That needs a typed approval at the keyboard, so not by voice.")
                return False
            c = code.new_code()
            self.p.speaker.say(f"To allow: {summary.splitlines()[0][:160]}. Say {code.spoken(c)}.")
            self.p.beep(660)
            heard = self.listen()
            ok = code.matches(c, heard)
            print(f"[voice approval] code {c}, heard {heard!r} -> {'yes' if ok else 'no'}", file=sys.stderr)
            self.p.speaker.say("Done." if ok else "Not allowed.")
            return ok
        finally:
            self.confirming.clear()


def run(cfg: dict, voice: Voice, agent, log, on_tool=None, once: bool = False) -> int:
    """The loop. `once`: one request, then return (tests)."""
    v = cfg["voice"]
    follow = float(v.get("follow_up_s", 0))
    p = voice.p
    mode = "wake"           # wake: wait for the wake word | request: listen now | follow: short window
    while True:
        if mode == "wake":
            de.state(cfg, "listening")
            how = voice.wait_wake()
            p.beep()
            status(f"wake ({how}): speak; the request ends after {v['silence_ms'] / 1000:g} s of quiet")
        elif mode == "request":
            p.beep()
            status("interrupted: speak")
        else:
            p.beep(1320, 60, 0.08)
        de.state(cfg, "listening")
        try:
            heard = voice.listen(start_timeout=follow if mode == "follow" else 6.0, quiet=mode == "follow")
        except Exception as e:           # a speech-to-text failure: report, keep the loop alive
            status(f"error: {type(e).__name__}: {e}")
            log.write(tool="voice", args={}, status="error", output=str(e))
            p.beep(440)
            heard = None
        if not heard:
            if heard == "" and mode != "follow":
                p.beep(440)
            if mode == "follow" or heard is None:
                agent.reset()           # the conversation is over: forget it and what it read
                status(f"conversation ended; listening for '{voice.phrase}'")
            mode = "wake"
            if once:
                return 0
            continue
        print(f"\033[36m> {heard}\033[0m", file=sys.stderr)
        if _only(heard, voice.phrase):          # just the wake word again: listen for the request
            mode = "request"
            continue
        log.write(tool="heard", args={"text": heard})
        if " ".join(re.sub(r"[^a-z ]", "", heard.lower()).split()) in STOP_WORDS:
            status("ok, cancelled")
            mode = "wake"
            continue
        status("thinking")
        interrupted = voice.respond(agent, heard, on_tool)
        if once:
            return 0
        mode = "request" if interrupted else ("follow" if follow > 0 and not voice.gaming() else "wake")
        if mode == "wake":
            agent.reset()


def _only(heard: str, phrase: str) -> bool:
    words = re.sub(r"[^a-z ]", "", heard.lower()).split()
    return bool(words) and words == phrase.lower().split()


# --- process side -------------------------------------------------------------------
def build(cfg: dict, device=None) -> Voice:
    """The real audio parts. Imports the voice packages."""
    import numpy as np
    import sounddevice as sd
    from faster_whisper import WhisperModel
    from openwakeword.vad import VAD

    from . import models, speaker
    from .audio import Feed, Mic

    v = cfg["voice"]
    left = models.missing(v)
    if left:
        raise RuntimeError(f"voice models missing ({', '.join(left)}): run `agent --fetch-voice`")
    mic = Mic(v, device)
    wake = models.WakeWord(v)
    ww, vad = wake.load(), VAD()
    stt = WhisperModel(v["stt_model"], device=v["stt_device"],
                       compute_type="int8" if v["stt_device"] == "cpu" else "int8_float16",
                       download_root=str(models.data_dir(v) / "whisper"), local_files_only=True)
    words = hotwords(cfg) or None

    def transcribe(audio) -> str:
        segs, _ = stt.transcribe(audio, language="en", beam_size=int(v["beam_size"]), hotwords=words,
                                 condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs)

    out_dev = v.get("output_device") or None
    play, stop = speaker.sounddevice_player(sd, out_dev)
    sp = speaker.Speaker(speaker.kokoro(v, models.data_dir(v) / "kokoro"), play, stop, on_error=status)

    def beep(hz: int = 880, ms: int = 120, vol: float = 0.2) -> None:
        t = np.linspace(0, ms / 1000, int(RATE * ms / 1000), endpoint=False)
        sd.play((vol * np.sin(2 * np.pi * hz * t)).astype(np.float32), RATE, device=out_dev)
        sd.wait()

    parts = Parts(
        feed=Feed(mic.frames()), wake=lambda f: max(ww.predict(f).values()), wake_reset=ww.reset,
        speech=lambda f: float(vad.predict(f, frame_size=640)), speech_reset=vad.reset_states,
        transcribe=transcribe, speaker=sp, beep=beep,
        concat=lambda frames: np.concatenate(frames).astype(np.float32) / 32768.0)
    voice = Voice(cfg, parts, wake.phrase)
    status(f"mic {mic.describe()}; wake word '{wake.phrase}' (threshold {v['threshold']}); "
           f"speech to text {v['stt_model']} on {v['stt_device']}")
    return voice


def hotwords(cfg: dict) -> str:
    """Words Whisper should expect: [voice].hotwords, app names, theme names."""
    from ..tools.desktop import theme_ids
    words = [w.strip() for w in cfg["voice"].get("hotwords", "").split(",")]
    words += list(cfg.get("apps", {})) + [t.replace("-", " ") for t in theme_ids(cfg)]
    return ", ".join(dict.fromkeys(w for w in words if w))


def start(voice: Voice) -> None:
    import atexit
    signal.signal(signal.SIGUSR1, lambda *_: voice.ptt.set())
    PIDFILE.write_text(str(os.getpid()))
    atexit.register(lambda: PIDFILE.exists() and PIDFILE.read_text() == str(os.getpid()) and PIDFILE.unlink())


def push_to_talk() -> int:
    """`agent --ptt` (keybind): wake the running voice loop."""
    try:
        pid = int(PIDFILE.read_text())
        if b"--voice" not in Path(f"/proc/{pid}/cmdline").read_bytes():
            raise ProcessLookupError
        os.kill(pid, signal.SIGUSR1)
        return 0
    except (OSError, ValueError, ProcessLookupError):
        print("agent: the voice loop is not running (start it: agent --voice)", file=sys.stderr)
        try:
            de.run(["notify-send", "-a", "Agent", "Voice agent is not running", "Start it: agent --voice"])
        except OSError:
            pass
        return 1


def debug(cfg: dict, device=None) -> int:
    """Live mic level, wake-word score and speech probability. No models but the
    wake word and VAD."""
    import numpy as np
    from openwakeword.vad import VAD

    from . import models
    from .audio import Mic, inputs

    v = cfg["voice"]
    print("input devices ([voice].input_device or --device):\n" + inputs())
    mic = Mic(v, device)
    wake = models.WakeWord(v)
    ww, vad = wake.load(), VAD()
    print(f"\nusing {mic.describe()}; say '{wake.phrase}' a few times, then talk "
          f"(speech should pass {v['vad_on']}). Ctrl-C to stop.\n")
    peak = 0.0
    for frame in mic.frames():
        score = max(ww.predict(frame).values())
        rms = float(np.sqrt(np.mean((frame.astype(np.float32) / 32768) ** 2))) or 1e-9
        db = 20 * np.log10(rms)
        peak = max(peak, score)
        bar = "#" * max(0, min(30, int((db + 60) / 2)))
        sys.stderr.write(f"\r level {db:6.1f} dBFS |{bar:<30}| score {score:4.2f} max {peak:4.2f} "
                         f"speech {float(vad.predict(frame, frame_size=640)):4.2f} ")
        if score >= v["threshold"]:
            sys.stderr.write(f"\n  TRIGGER ({score:.2f})\n")
        sys.stderr.flush()
    return 0
