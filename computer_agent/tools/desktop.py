"""Desktop tools: browser, apps, shell panels, theme, window manager, audio,
brightness, power mode."""

from __future__ import annotations

import json
import shlex
from urllib.parse import urlsplit

from .. import desktop_env as de
from ..config import xpath
from ..guard import Refused
from ..registry import STRING, Own, Turn, tool


def _has(*path: str):
    """when=: the config key [desktop]... is set."""
    def check(cfg: dict) -> bool:
        node = cfg.get("desktop", {})
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        return bool(node)
    return check


def _norm(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


# --- browser, apps ---------------------------------------------------------------
@tool("open_url", "Open a web page (http/https) in the browser on this machine's screen. For a site name "
      "without a URL, use its homepage, e.g. https://github.com.", {"url": STRING}, ("url",),
      outbound=True, trusted=True,
      when=lambda cfg: bool(cfg.get("web", {}).get("browser")),
      hint="open_url for web pages.")
def open_url(turn: Turn, url: str) -> str:
    url = url.strip()
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc or any(c.isspace() or ord(c) < 32 for c in url):
        raise Refused(f"not an http(s) URL: {url!r}")
    out = de.launch(f"{turn.cfg['web']['browser']} {shlex.quote(url)}")
    return f"opened {url}" if out == "ok" else out


@tool("launch_app", "Start a desktop app on this machine's screen. Only the names in the system prompt.",
      {"name": STRING}, ("name",), trusted=True, when=lambda cfg: bool(cfg.get("apps")),
      hint=lambda cfg: f"launch_app for apps: {', '.join(cfg['apps'])}.")
def launch_app(turn: Turn, name: str) -> str:
    apps = {k.lower(): v for k, v in turn.cfg["apps"].items()}
    cmd = apps.get(name.strip().lower())
    if not cmd:
        raise Refused(f"unknown app {name!r}; configured: {', '.join(apps)}")
    out = de.launch(cmd)
    return f"started {name}" if out == "ok" else out


# --- shell panels, theme ---------------------------------------------------------
def _panels(cfg: dict) -> list[str]:
    d = cfg.get("desktop", {})
    return [*d.get("panels", {}), *(["overview"] if d.get("overview") else []),
            *(["close"] if d.get("close_panels") else [])]


@tool("ui", "Open a panel of the desktop shell on this screen, or `close` all panels. Panels are listed in the "
      "system prompt.", {"panel": STRING}, ("panel",), trusted=True, when=_has("panels"),
      hint=lambda cfg: f"ui for desktop panels: {', '.join(_panels(cfg))}.")
def ui(turn: Turn, panel: str) -> str:
    d = turn.cfg["desktop"]
    key = panel.strip().lower().replace(" ", "_").replace("-", "_")
    key = d.get("panel_aliases", {}).get(key, key)
    if key not in _panels(turn.cfg):
        raise Refused(f"unknown panel {panel!r}; panels: {', '.join(_panels(turn.cfg))}")
    if key == "close":
        for fn in d["close_panels"]:
            de.ipc_raw(turn.cfg, fn)
        return "closed panels"
    if key == "overview":
        return de.result(de.run(shlex.split(d["overview"])), "overview toggled")
    de.ipc_raw(turn.cfg, *shlex.split(d["panels"][key]))
    return f"{key}: ok"


def theme_ids(cfg: dict) -> list[str]:
    directory = cfg.get("desktop", {}).get("themes")
    return sorted(p.stem for p in xpath(directory).glob("*.json")) if directory else []


@tool("theme", "Switch the desktop color theme. `name`: a theme from the system prompt, or `next`.",
      {"name": STRING}, ("name",), trusted=True, when=_has("calls", "theme"),
      hint=lambda cfg: f"theme for color themes: {', '.join(theme_ids(cfg)) or 'none found'}.")
def theme(turn: Turn, name: str) -> str:
    n = _norm(name)
    if n in ("next", "another", "random", "cycle"):
        de.ipc(turn.cfg, "theme_next")
        return "switched to the next theme"
    ids = theme_ids(turn.cfg)
    hits = [i for i in ids if _norm(i) == n] or [i for i in ids if n and n in _norm(i)]
    if len(hits) != 1:
        raise Refused(f"no single theme matches {name!r}; themes: {', '.join(ids) or 'none found'}")
    de.ipc(turn.cfg, "theme", hits[0])
    return f"theme {hits[0]}"


# --- desktop actions -------------------------------------------------------------
SINK = "@DEFAULT_AUDIO_SINK@"
# what people say -> power mode
POWER_MODES = {
    "low": "low", "low power": "low", "power saver": "low", "power saving": "low", "saver": "low",
    "eco": "low", "battery": "low", "battery saver": "low", "quiet": "low",
    "balanced": "balanced", "normal": "balanced", "default": "balanced",
    "max": "max", "max power": "max", "maximum": "max", "performance": "max", "high": "max",
    "high performance": "max", "turbo": "max", "extreme": "max",
    "gaming on": "gaming-on", "gaming": "gaming-on", "game": "gaming-on", "game mode": "gaming-on",
    "gaming mode": "gaming-on", "gaming off": "gaming-off",
}
GAMING_REPLY = ("Gaming mode is on. I unloaded the AI models; say it again after gaming, or turn gaming mode "
                "off from the battery panel.")


def _number(action: str, value: str, lo: int, hi: int) -> int:
    try:
        n = round(float(value.rstrip("%")))
    except ValueError:
        raise Refused(f"{action} needs a number {lo}-{hi}") from None
    if not lo <= n <= hi:
        raise Refused(f"{action} {n} is outside {lo}-{hi}")
    return n


def _workspace(turn, value):
    n = _number("workspace", value, 1, 20)
    return de.dispatch(f"hl.dsp.focus({{ workspace = {n} }})", f"on workspace {n}")


def _move_window(turn, value):
    n = _number("move_window", value, 1, 20)
    return de.dispatch(f"hl.dsp.window.move({{ workspace = {n} }})", f"window moved to workspace {n}")


def _windows(turn, value):
    r = de.run(["hyprctl", "clients", "-j"])
    if r.returncode:
        return de.result(r, "")
    rows = sorted(json.loads(r.stdout or "[]"), key=lambda c: c.get("workspace", {}).get("id", 0))
    return "\n".join(f"{'*' if c.get('focusHistoryID') == 0 else ' '} ws {c['workspace']['name']}: "
                     f"{c.get('class', '?')} - {c.get('title', '')[:80]}" for c in rows) or "no windows"


def _volume(turn, value):
    n = _number("volume", value, 0, 100)
    return de.result(de.run(["wpctl", "set-volume", "-l", "1.0", SINK, f"{n / 100:.2f}"]), f"volume {n}%")


def _mute(turn, value):
    r = de.run(["wpctl", "set-mute", SINK, "toggle"])
    now = de.run(["wpctl", "get-volume", SINK]).stdout
    return de.result(r, "output is now muted" if "MUTED" in now else "output is now unmuted (sound on)")


def _brightness(turn, value):
    n = _number("brightness", value, 0, 100)
    return de.result(de.run(de.command(turn.cfg, "brightness", n)), f"brightness {n}%")


def _power_mode(turn, value):
    mode = POWER_MODES.get(value.replace("_", " ").replace("-", " ").strip())
    if not mode:
        raise Refused(f"unknown power mode {value!r}: low, balanced, max, gaming-on, gaming-off")
    r = de.run(de.command(turn.cfg, "power_mode", mode), timeout=60)
    if mode == "gaming-on" and not r.returncode:
        # The script unloaded the model to free the GPU: answer without another
        # model call, which would load it straight back.
        turn.end_reply = GAMING_REPLY
    status = de.run(de.command(turn.cfg, "power_mode", "status")).stdout
    now = dict(ln.split("=", 1) for ln in status.split() if "=" in ln)
    state = f"mode={now.get('mode', '?')}, gaming={now.get('gaming', '?')}"
    return de.result(r, f"power mode set: {state}") + ("" if not r.returncode else f" (now {state})")


def _look(scope: str):
    """Transparency for all windows (global) or the focused one (window)."""
    def act(turn, value):
        words = set(value.replace(",", " ").split())
        modes = ("solid", "blur", "glass") + (("auto",) if scope == "window" else ())
        mode = next((w for w in modes if w in words), None)
        if not mode and {"opaque", "off", "none"} & words:
            mode = "solid"
        if not mode and scope == "window" and {"default", "reset", "normal", "global"} & words:
            mode = "auto"
        if not mode:
            raise Refused(f"needs one of: {', '.join(modes)}")
        r = de.run(de.command(turn.cfg, "transparency", scope, mode), timeout=20)
        if scope == "global":
            return de.result(r, f"all windows are now {mode}")
        return de.result(r, "the focused window follows the other windows again" if mode == "auto"
                         else f"the focused window is now {mode}")
    return act


def _lock(turn, value):
    return de.result(de.run(["loginctl", "lock-session"]), "locked")


def _screen_off(turn, value):
    return de.result(de.run(de.command(turn.cfg, "screen_off")), "screens off")


ACTIONS = {"workspace": _workspace, "move_window": _move_window, "windows": _windows, "volume": _volume,
           "mute": _mute, "brightness": _brightness, "power_mode": _power_mode,
           "transparency": _look("global"), "window_transparency": _look("window"),
           "lock": _lock, "screen_off": _screen_off}


@tool("desktop", "Desktop control on this machine. workspace: focus workspace `value`. move_window: move the "
      "active window to workspace `value`. windows: list open windows. volume: output volume `value` 0-100. "
      "mute: toggle output mute. brightness: screen `value` 0-100. power_mode: `value` low|balanced|max|"
      "gaming-on|gaming-off. transparency: look of ALL windows, `value` solid|blur|glass. window_transparency: "
      "look of the FOCUSED window only, `value` solid|blur|glass, or auto (reset: follow the other windows). "
      "lock: lock the screen. screen_off: turn "
      "displays off.",
      {"action": {"type": "string", "enum": list(ACTIONS)},
       "value": {"type": "string", "description": "number or mode, see action"}}, ("action",),
      hint="desktop for workspaces, windows, volume, brightness, power mode, lock, and window transparency "
           '("reset this window" or "back to normal" is window_transparency with value auto).')
def desktop(turn: Turn, action: str, value: str = "") -> str:
    fn = ACTIONS.get(action)
    if not fn:
        return f"ERROR: unknown action {action}"
    out = fn(turn, str(value if value is not None else "").strip().lower())
    return out if action == "windows" else Own(out)       # window titles come from other programs
