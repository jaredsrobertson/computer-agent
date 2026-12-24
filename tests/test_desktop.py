"""Desktop, music and timer tools against stand-in programs."""

import os
import stat
import tempfile
import unittest
from pathlib import Path

from support import make_cfg, make_session

from computer_agent import desktop_env, direct, tools  # noqa: F401
from computer_agent.agent import Agent
from computer_agent.registry import Turn, dispatch

DESKTOP = {
    "web": {"browser": "env X=1 zen"},
    "apps": {"terminal": "kitty", "Files": "dolphin"},
    "desktop": {
        "ipc": "quickshell ipc call shell", "overview": "quickshell ipc -c overview call overview toggle",
        "close_panels": ["closeMenu", "closeMusic"],
        "calls": {"state": "agentState", "theme": "switchTheme", "theme_next": "cycleTheme",
                  "music_play": "musicPlay", "music_status": "musicStatus", "music_open": "openMusic"},
        "panels": {"wifi": "openMenu wifi", "launcher": "toggleLauncher", "control_center": "openMenu all"},
        "panel_aliases": {"menu": "control_center"},
    },
}

STUB = """#!/bin/sh
name=$(basename "$0")
printf '%s\\n' "$name $*" >> "$STUB_LOG"
case "$name $*" in
  "hyprctl dispatch"*) echo ok ;;
  *musicStatus*) echo "playing Song - Artist" ;;
  "uwsm "*) exit 1 ;;
  "power.sh status") echo "mode=max"; echo "gaming=1" ;;
  "systemctl --user list-units"*) echo "agent-timer-00000042.timer loaded active waiting Fri 10:00 tea" ;;
  "fails "*) echo nope >&2; exit 3 ;;
esac
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        self.log = self.home / "calls.log"
        for name in ("hyprctl", "quickshell", "uwsm", "systemctl", "systemd-run", "loginctl",
                     "power.sh", "fails"):
            f = bin_dir / name
            f.write_text(STUB)
            f.chmod(f.stat().st_mode | stat.S_IXUSR)
        old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        os.environ.update(PATH=f"{bin_dir}:{old['PATH']}", STUB_LOG=str(self.log))
        desktop_env._session_vars.cache_clear()
        desktop_env._uwsm.cache_clear()
        desktop_env._last_state = None
        (self.home / "themes").mkdir()
        for t in ("nord", "tokyo-night", "gruvbox-dark"):
            (self.home / f"themes/{t}.json").write_text("{}")
        over = {k: dict(v) for k, v in DESKTOP.items()}
        over["desktop"] = {**DESKTOP["desktop"], "themes": str(self.home / "themes"), "scripts": {
            "power_mode": f"{bin_dir}/power.sh"}}
        self.cfg = make_cfg(self.home, **over)

    def go(self, tool_name, /, **args):
        self.turn = Turn(make_session(self.cfg))
        return dispatch(self.turn, tool_name, args)

    def calls(self):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [ln for ln in lines if not ln.startswith(("systemctl --user show-environment", "uwsm "))]


class Desktop(Base):
    def test_open_url_and_apps_go_through_hyprland(self):
        self.assertEqual(self.go("open_url", url="https://example.org/a?b=1"), "opened https://example.org/a?b=1")
        self.assertEqual(self.calls(), [
            "hyprctl dispatch hl.dsp.exec_cmd([==[env X=1 zen 'https://example.org/a?b=1']==])"])
        for bad in ("file:///etc/passwd", "https://", "https://a b", "javascript:alert(1)"):
            self.assertTrue(self.go("open_url", url=bad).startswith("REFUSED"), bad)
        self.assertEqual(self.go("launch_app", name="files"), "started files")
        self.assertIn("hl.dsp.exec_cmd([==[dolphin]==])", self.calls()[-1])
        self.assertTrue(self.go("launch_app", name="rm -rf").startswith("REFUSED"))

    def test_panels(self):
        self.assertEqual(self.go("ui", panel="Wifi"), "wifi: ok")
        self.assertEqual(self.go("ui", panel="menu"), "control_center: ok")
        self.assertEqual(self.go("ui", panel="overview"), "overview toggled")
        self.assertEqual(self.go("ui", panel="close"), "closed panels")
        self.assertEqual(self.calls(), [
            "quickshell ipc call shell openMenu wifi", "quickshell ipc call shell openMenu all",
            "quickshell ipc -c overview call overview toggle",
            "quickshell ipc call shell closeMenu", "quickshell ipc call shell closeMusic"])
        self.assertTrue(self.go("ui", panel="settings").startswith("REFUSED"))

    def test_theme(self):
        self.assertEqual(self.go("theme", name="Tokyo Night"), "theme tokyo-night")
        self.assertEqual(self.go("theme", name="gruv"), "theme gruvbox-dark")
        self.assertEqual(self.go("theme", name="next"), "switched to the next theme")
        self.assertTrue(self.go("theme", name="o").startswith("REFUSED"))        # two themes match
        self.assertEqual(self.calls(), ["quickshell ipc call shell switchTheme tokyo-night",
                                        "quickshell ipc call shell switchTheme gruvbox-dark",
                                        "quickshell ipc call shell cycleTheme"])

    def test_desktop_actions(self):
        self.assertEqual(self.go("desktop", action="lock"), "locked")
        self.assertEqual(self.calls(), ["loginctl lock-session"])
        for gone in ("volume", "mute", "brightness", "workspace", "windows", "transparency", "screen_off"):
            self.assertTrue(self.go("desktop", action=gone).startswith("ERROR: unknown action"), gone)

    def test_power_mode_and_gaming_reply(self):
        self.assertEqual(self.go("desktop", action="power_mode", value="Performance"),
                         "power mode set: mode=max, gaming=1")
        self.assertIsNone(self.turn.end_reply)
        self.go("desktop", action="power_mode", value="gaming mode")
        self.assertIn("Gaming mode is on", self.turn.end_reply)
        self.assertIn("power.sh gaming-on", self.calls())
        self.assertTrue(self.go("desktop", action="power_mode", value="warp").startswith("REFUSED"))

    def test_music(self):
        self.assertEqual(self.go("music", action="play", query=" some song "), "playing Song - Artist")
        self.assertEqual(self.go("music", action="open"), "open: ok")
        self.assertIn("not set up", self.go("music", action="close"))           # no music_close call configured
        self.assertTrue(self.go("music", action="toggle").startswith("ERROR"))
        self.assertEqual(self.calls(), ["quickshell ipc call shell musicPlay some song",
                                        "quickshell ipc call shell musicStatus",
                                        "quickshell ipc call shell openMusic"])

    def test_exact_phrases_need_no_model(self):
        offered = make_session(self.cfg).tools()
        play = lambda q: ("music", {"action": "play", "query": q})             # noqa: E731
        for text, want in {
            "Play Christmas in Hollis by Run-DMC.": play("Christmas in Hollis by Run-DMC"),
            "computer, play Simon and Garfunkel please": play("Simon and Garfunkel"),
            "Open the terminal.": ("launch_app", {"name": "terminal"}),
            "open files": ("launch_app", {"name": "files"}),
            "show me the wifi panel": ("ui", {"panel": "wifi"}),
            "open menu": ("ui", {"panel": "control_center"}),
            "close all panels": ("ui", {"panel": "close"}),
            "switch to Tokyo Night": ("theme", {"name": "tokyo-night"}),
            "nord theme": ("theme", {"name": "nord"}), "next theme": ("theme", {"name": "next"}),
            "lock my laptop": ("desktop", {"action": "lock"}), "What time is it?": ("", {}),
        }.items():
            self.assertEqual(direct.match(self.cfg, offered, text), want, text)
        for text in ("play it again", "play some music", "play Nord and open the terminal", "open the door",
                     "tokyo", "nord", "switch to balanced", "open terminal and files", "lock", "play",
                     "how do I play chess", "what theme is this", "close everything", "open github.com"):
            self.assertIsNone(direct.match(self.cfg, offered, text), text)

    def test_exact_phrase_through_the_agent(self):
        session, said = make_session(self.cfg), []
        agent = Agent(None, session)                                            # no model at all
        self.assertEqual(agent.ask("open the terminal", on_text=said.append), "Opening terminal.")
        self.assertEqual(said, ["Opening terminal."])
        self.assertEqual(agent.ask("play Artist"), "Playing Song - Artist.")
        self.assertEqual([m["role"] for m in agent.messages], ["system", *["user", "assistant"] * 2])

    def test_bar_state_is_sent_once_per_change(self):
        for s in ("thinking", "thinking", "idle"):
            desktop_env.state(self.cfg, s)
        import time
        time.sleep(0.3)
        self.assertEqual(sorted(self.calls()), ["quickshell ipc call shell agentState idle",
                                                "quickshell ipc call shell agentState thinking"])

    def test_timer(self):
        out = self.go("timer", action="set", minutes=1.5, message="tea  time")
        self.assertRegex(out, r"^reminder \d{8} set for \d\d:\d\d")
        run = self.calls()[-1]
        self.assertIn("--on-active=90s", run)
        self.assertTrue(run.endswith("Reminder tea time"))
        self.assertEqual(self.go("timer", action="list"), "00000042: Fri 10:00 tea")
        self.assertEqual(self.go("timer", action="cancel", id="all"), "cancelled 00000042")
        self.assertEqual(self.calls()[-1], "systemctl --user stop agent-timer-00000042.timer")
        self.assertTrue(self.go("timer", action="cancel", id="x; rm").startswith("ERROR"))


class Offered(Base):
    def test_tools_without_config_are_not_offered(self):
        names = set(make_session(make_cfg(self.home)).tools())
        self.assertFalse({"open_url", "launch_app", "ui", "theme", "music"} & names)
        self.assertTrue({"desktop", "timer", "read_file", "find_files", "search"} <= names)


if __name__ == "__main__":
    unittest.main()
