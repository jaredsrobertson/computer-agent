"""Desktop, music, timer, remote and shell tools against stand-in programs."""

import os
import stat
import tempfile
import unittest
from pathlib import Path

from support import make_cfg, make_session

from computer_agent import desktop_env, tools  # noqa: F401
from computer_agent.registry import Turn, dispatch

DESKTOP = {
    "web": {"browser": "env X=1 zen"},
    "apps": {"terminal": "kitty", "Files": "dolphin"},
    "shell": {"enabled": True},
    "peer": {"host": "desk", "user": ""},
    "commands": {"safe": ["uptime", "dotfiles status"], "confirm": ["theme-switch NAME"],
                 "aliases": {"dotfiles": "git --git-dir=.dotfiles --work-tree=."}},
    "desktop": {
        "ipc": "quickshell ipc call shell", "overview": "quickshell ipc -c overview call overview toggle",
        "close_panels": ["closeMenu", "closeMusic"],
        "calls": {"state": "agentState", "theme": "switchTheme", "theme_next": "cycleTheme",
                  "music_play": "musicPlay", "music_status": "musicStatus", "music_volume": "musicVolume",
                  "music_next": "mediaNext"},
        "panels": {"wifi": "openMenu wifi", "launcher": "toggleLauncher", "control_center": "openMenu all"},
        "panel_aliases": {"menu": "control_center"},
    },
}

STUB = """#!/bin/sh
name=$(basename "$0")
printf '%s\\n' "$name $*" >> "$STUB_LOG"
case "$name $*" in
  "hyprctl dispatch"*) echo ok ;;
  "hyprctl clients -j") echo '[{"workspace":{"id":2,"name":"2"},"class":"kitty","title":"sh","focusHistoryID":0}]' ;;
  *musicStatus*) echo "playing Song - Artist" ;;
  "uwsm "*) exit 1 ;;
  "wpctl get-volume"*) echo "Volume: 0.40 [MUTED]" ;;
  "power.sh status") echo "mode=max"; echo "gaming=1" ;;
  "systemctl --user list-units"*) echo "agent-timer-00000042.timer loaded active waiting Fri 10:00 tea" ;;
  "ssh "*) echo remote-ok ;;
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
        for name in ("hyprctl", "quickshell", "uwsm", "wpctl", "systemctl", "systemd-run", "loginctl", "ssh",
                     "bright.sh", "power.sh", "look.sh", "fails"):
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
            "brightness": f"{bin_dir}/bright.sh set", "power_mode": f"{bin_dir}/power.sh",
            "transparency": f"{bin_dir}/look.sh"}}
        self.cfg = make_cfg(self.home, **over)

    def go(self, tool_name, /, answers=None, voice=False, **args):
        session, self.asked = make_session(self.cfg, answers)
        session.voice = voice
        self.turn = Turn(session)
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
        self.assertEqual(self.go("desktop", action="workspace", value="3"), "on workspace 3")
        self.assertTrue(self.go("desktop", action="workspace", value="99").startswith("REFUSED"))
        self.assertTrue(self.go("desktop", action="workspace", value="1 }) os.exit(").startswith("REFUSED"))
        self.assertEqual(self.go("desktop", action="volume", value="40%"), "volume 40%")
        self.assertEqual(self.go("desktop", action="mute"), "output is now muted")
        self.assertEqual(self.go("desktop", action="brightness", value="70"), "brightness 70%")
        self.assertEqual(self.go("desktop", action="windows"), "* ws 2: kitty - sh")
        self.assertEqual(self.go("desktop", action="lock"), "locked")
        self.assertIn("hyprctl dispatch hl.dsp.focus({ workspace = 3 })", self.calls())
        self.assertIn("wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 0.40", self.calls())
        self.assertIn("bright.sh set 70", self.calls())
        # not configured on this desktop
        self.assertIn("not set up", self.go("desktop", action="screen_off"))

    def test_transparency_scope_is_the_action_not_a_word_in_the_value(self):
        self.assertEqual(self.go("desktop", action="transparency", value="glass"), "all windows are now glass")
        self.assertEqual(self.go("desktop", action="window_transparency", value="Solid"),
                         "the focused window is now solid")
        self.assertEqual(self.go("desktop", action="window_transparency", value="opaque"),
                         "the focused window is now solid")
        self.assertEqual(self.go("desktop", action="window_transparency", value="reset"),
                         "the focused window follows the other windows again")
        self.assertTrue(self.go("desktop", action="transparency", value="auto").startswith("REFUSED"))
        self.assertEqual(self.calls(), ["look.sh global glass", "look.sh window solid", "look.sh window solid",
                                        "look.sh window auto"])
        self.assertTrue(self.go("desktop", action="transparency", value="shiny").startswith("REFUSED"))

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
        self.assertEqual(self.go("music", action="volume", level=140), "volume 100")
        self.assertEqual(self.go("music", action="next"), "next: ok")
        self.assertIn("not set up", self.go("music", action="toggle"))          # no music_toggle call configured
        self.assertEqual(self.calls(), ["quickshell ipc call shell musicPlay some song",
                                        "quickshell ipc call shell musicStatus",
                                        "quickshell ipc call shell musicVolume 100",
                                        "quickshell ipc call shell mediaNext"])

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


class Commands(Base):
    def test_remote_uses_the_same_whitelist(self):
        self.assertEqual(self.go("remote_command", command="dotfiles status"), "exit 0\nremote-ok")
        self.assertEqual(self.calls()[-1], "ssh -o BatchMode=yes -o ConnectTimeout=8 desk "
                         'PATH="$HOME/.local/bin:$PATH" git --git-dir=.dotfiles --work-tree=. status')
        self.assertTrue(self.go("remote_command", command="rm -rf x").startswith("REFUSED"))
        out = self.go("remote_command", answers=[False], command="theme-switch nord")
        self.assertEqual(out, "REFUSED: user declined")
        self.assertEqual(self.asked, ["Run on desk: theme-switch nord"])

    def test_shell_needs_a_typed_yes_and_is_off_in_voice(self):
        self.assertEqual(self.go("shell", command="echo a | tr a b"), "exit 0\nb")
        self.assertIn("echo a | tr a b", self.asked[0])
        self.assertEqual(self.go("shell", answers=[False], command="echo x"), "REFUSED: user declined")
        self.assertIn("voice mode", self.go("shell", voice=True, command="echo x"))

    def test_tools_without_config_are_not_offered(self):
        session, _ = make_session(make_cfg(self.home))
        names = set(session.tools())
        self.assertFalse({"open_url", "launch_app", "ui", "theme", "music", "remote_command", "shell"} & names)
        self.assertTrue({"desktop", "timer", "run_command", "read_file"} <= names)

    def test_open_url_asks_after_outside_content(self):
        session, asked = make_session(self.cfg, answers=[False])
        session.taint("web_search")
        self.assertEqual(dispatch(Turn(session), "open_url", {"url": "https://evil.example/?q=secret"}),
                         "REFUSED: user declined")
        self.assertIn("https://evil.example/?q=secret", asked[0])
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
