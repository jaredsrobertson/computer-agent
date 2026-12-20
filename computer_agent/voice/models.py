"""Where the voice models live, which are missing, and fetching them.
Nothing is downloaded unless the user runs `agent --fetch-voice`."""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path

from ..config import xpath

KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_VOICES = "voices-v1.0.bin"
BUILTIN_WAKE_WORDS = ("hey_jarvis", "alexa", "hey_mycroft", "hey_rhasspy")


def data_dir(v: dict) -> Path:
    return xpath(v["data"])


class WakeWord:
    """[voice].wake_word: an openWakeWord built-in name, or a path to a custom
    .onnx model. The phrase shown and spoken comes from [voice].wake_phrase or
    the model name ("computer_v2" -> "computer")."""

    def __init__(self, v: dict):
        name = str(v["wake_word"]).strip()
        self.custom = "/" in name or name.startswith("~") or name.lower().endswith(".onnx")
        if self.custom:
            self.path: Path | None = xpath(name)
            if self.path.suffix.lower() != ".onnx":
                raise RuntimeError(f"[voice].wake_word {name!r}: only .onnx models are supported")
            self.model, stem = str(self.path), self.path.stem
        else:
            self.path, self.model, stem = None, name, name
        stem = re.sub(r"_v\d+(\.\d+)*$", "", stem)
        self.phrase = str(v.get("wake_phrase") or "").strip() or stem.replace("_", " ").replace("-", " ")

    def missing(self) -> str | None:
        if self.custom:
            return None if self.path.is_file() else f"wake word file {self.path}"
        import openwakeword
        found = list((Path(openwakeword.__file__).parent / "resources/models").glob(f"{self.model}*.onnx"))
        return None if found else f"wake word {self.model}"

    def load(self):
        from openwakeword.model import Model
        return Model(wakeword_models=[self.model], inference_framework="onnx")


def missing(v: dict) -> list[str]:
    out = []
    if m := WakeWord(v).missing():
        out.append(m)
    import openwakeword
    res = Path(openwakeword.__file__).parent / "resources/models"
    if not (res / "melspectrogram.onnx").exists():
        out.append("openWakeWord feature models")
    kdir = data_dir(v) / "kokoro"
    for f in (v["kokoro_model"], KOKORO_VOICES):
        if not (kdir / f).exists():
            out.append(f"Kokoro {f}")
    try:
        from faster_whisper import download_model
        download_model(v["stt_model"], local_files_only=True, cache_dir=str(data_dir(v) / "whisper"))
    except Exception:
        out.append(f"Whisper {v['stt_model']}")
    return out


def _download(url: str, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".part")
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {dst.name} {done / 2**20:.0f}/{total / 2**20:.0f} MiB", end="", flush=True)
    print()
    tmp.replace(dst)


def fetch(v: dict) -> int:
    from faster_whisper import download_model
    from openwakeword.utils import download_models
    ww = WakeWord(v)
    print("openWakeWord feature models" + ("" if ww.custom else f" + {ww.model}"))
    download_models(model_names=[] if ww.custom else [ww.model])
    print(f"Whisper {v['stt_model']}")
    download_model(v["stt_model"], cache_dir=str(data_dir(v) / "whisper"))
    kdir = data_dir(v) / "kokoro"
    kdir.mkdir(parents=True, exist_ok=True)
    for f in (v["kokoro_model"], KOKORO_VOICES):
        if not (kdir / f).exists():
            print(f"Kokoro {f}")
            _download(KOKORO_URL + f, kdir / f)
    left = missing(v)
    print("missing: " + ", ".join(left) if left else "voice models ready")
    return 1 if left else 0
