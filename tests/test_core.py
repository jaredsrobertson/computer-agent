"""Config layers, guard, registry and the file and command tools."""

import os
import tempfile
import unittest
from pathlib import Path

from support import make_cfg, make_session

from computer_agent import config, tools  # noqa: F401
from computer_agent.guard import Refused
from computer_agent.registry import Turn, dispatch, tool


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)

    def session(self, answers=None, protected=None, **over):
        cfg = make_cfg(self.home, **over)
        session, self.asked = make_session(cfg, answers, protected)
        return session


class ConfigLayers(Base):
    def test_later_layers_win_and_tables_merge(self):
        d = self.home / "conf"
        d.mkdir()
        (d / "config.toml").write_text('[llm]\nmodel = "a"\nmax_steps = 4\n[files]\nroots = ["~/x"]\n')
        (d / "local.toml").write_text('[llm]\nmodel = "b"\n')
        cfg = config.load(d)
        self.assertEqual((cfg["llm"]["model"], cfg["llm"]["max_steps"]), ("b", 4))
        self.assertEqual(cfg["llm"]["url"], "http://127.0.0.1:9292")      # from defaults
        self.assertEqual(cfg["files"]["roots"], ["~/x"])
        self.assertEqual(len(cfg["_layers"]), 3)

    def test_deny_lists_add_up_across_layers(self):
        d = self.home / "conf"
        d.mkdir()
        (d / "config.toml").write_text('[files]\ndeny = ["~/a/*"]\ndeny_write = ["~/w/*"]\nroots = ["~/x"]\n')
        (d / "local.toml").write_text('[files]\ndeny = ["~/b/*", "~/a/*"]\nroots = ["~/y"]\n')
        files = config.load(d)["files"]
        self.assertEqual(files["deny"][-2:], ["~/a/*", "~/b/*"])
        self.assertIn("~/.ssh/*", files["deny"])                       # the defaults survive
        self.assertEqual(files["deny_write"], ["~/w/*"])
        self.assertEqual(files["roots"], ["~/y"])                      # ordinary lists are replaced

    def test_unknown_keys_are_found(self):
        d = self.home / "conf"
        d.mkdir()
        (d / "config.toml").write_text('[files]\ndeny_wite = []\n[apps]\nanything = "x"\n[desktop.calls]\nq = "r"\n')
        (d / "local.toml").write_text('[llm]\nmodel = "m"\n[voice]\nwake = 1\n[nope]\nx = 1\n')
        self.assertEqual(config.unknown_keys(d), {str(d / "config.toml"): ["files.deny_wite"],
                                                  str(d / "local.toml"): ["voice.wake", "nope"]})

    def test_defaults_alone_load(self):
        cfg = config.load(self.home / "missing")
        self.assertEqual(cfg["files"]["roots"], [])
        self.assertEqual(len(cfg["_layers"]), 1)


class GuardPaths(Base):
    def test_roots(self):
        g = self.session().guard
        inside = self.home / "cfgdir/a.conf"
        self.assertEqual(g.path(str(inside)), inside)
        g.path(str(self.home / "docs/x.txt"), read=True)
        with self.assertRaises(Refused):
            g.path(str(self.home / "docs/x.txt"))               # read root: no writing
        with self.assertRaises(Refused):
            g.path(str(self.home / "elsewhere"), read=True)
        with self.assertRaises(Refused):
            g.path(str(self.home / "cfgdir/../elsewhere/x"), read=True)

    def test_symlink_cannot_leave_the_roots(self):
        g = self.session().guard
        (self.home / "secret").write_text("s")
        os.symlink(self.home / "secret", self.home / "cfgdir/link")
        with self.assertRaises(Refused):
            g.path(str(self.home / "cfgdir/link"), read=True)

    def test_deny_and_deny_write(self):
        s = self.session(files={"deny": [f"{self.home}/cfgdir/private/*", "**/.env"],
                                "deny_write": [f"{self.home}/cfgdir/units/*"]})
        g = s.guard
        for p in ("cfgdir/private/key", "cfgdir/private", "cfgdir/app/.env"):
            with self.assertRaises(Refused, msg=p):
                g.path(str(self.home / p), read=True)
        g.path(str(self.home / "cfgdir/units/a.service"), read=True)
        with self.assertRaises(Refused):
            g.path(str(self.home / "cfgdir/units/a.service"))

    def test_own_config_is_read_only(self):
        own = self.home / "cfgdir/computer-agent"
        own.mkdir(parents=True)
        g = self.session(protected=[own]).guard
        g.path(str(own / "config.toml"), read=True)
        with self.assertRaises(Refused):
            g.path(str(own / "config.toml"))
        with self.assertRaises(Refused):
            g.path(str(own / "new.toml"))

    def test_workdirs_default_to_none(self):
        g = self.session().guard
        with self.assertRaises(Refused):
            g.workdir(str(self.home))
        g = self.session(coding={"workdirs": [str(self.home / "proj")]}).guard
        self.assertEqual(g.workdir(str(self.home / "proj/sub")), self.home / "proj/sub")
        with self.assertRaises(Refused):
            g.workdir(str(self.home))


class GuardCommands(Base):
    def guard(self):
        return self.session(commands={
            "safe": ["uptime", "systemctl --user status NAME", "pacman -Q NAME?", "ls [-l] [-a] PATH",
                     "git status", "git diff [--stat] [--cached] PATH...", "journalctl -u NAME [-n NUMBER] [-b]"],
            "confirm": ["systemctl --user restart NAME", "git status --danger", "git add PATH PATH...",
                        "git commit -m TEXT", "notify-send TEXT TEXT?"]}).guard

    def test_tiers(self):
        g = self.guard()
        self.assertEqual(g.classify(["uptime"]), "safe")
        self.assertEqual(g.classify(["systemctl", "--user", "status", "foo@1.service"]), "safe")
        self.assertEqual(g.classify(["systemctl", "--user", "restart", "x"]), "confirm")
        self.assertEqual(g.classify(["git", "status", "--danger"]), "confirm")     # confirm wins
        self.assertEqual(g.classify(["pacman", "-Q"]), "safe")
        self.assertEqual(g.classify(["pacman", "-Q", "hyprland"]), "safe")
        self.assertEqual(g.classify(["journalctl", "-u", "sshd", "-b", "-n", "50"]), "safe")
        self.assertEqual(g.classify(["git", "commit", "-m", "fix: a thing; with words"]), "confirm")
        self.assertEqual(g.classify(["notify-send", "Title", "Body text"]), "confirm")
        for argv in (["rm", "-rf", "/"], ["systemctl", "status", "x"], ["uptimes"], []):
            with self.assertRaises(Refused, msg=argv):
                g.classify(argv)

    def test_nothing_may_follow_unless_the_entry_says_so(self):
        g = self.guard()
        cfgdir = str(self.home / "cfgdir")
        for argv in (
            ["uptime", "-p"], ["uptime", "x"],                              # exact entry
            ["systemctl", "--user", "status"],                              # name missing
            ["systemctl", "--user", "status", "a", "b"],                    # one name only
            ["systemctl", "--user", "status", "-H", "otherhost"],           # flag not listed
            ["systemctl", "--user", "status", "a/../b"],                    # not a name
            ["pacman", "-Q", "a", "b"],
            ["journalctl", "-u", "sshd", "-n", "x"], ["journalctl", "-u", "sshd", "-n"],
            ["journalctl", "-u", "sshd", "-f"], ["journalctl", "-u", "sshd", "--output=/tmp/x"],
            ["git", "diff", "--no-index", "/dev/null", cfgdir],             # the flag that read any file
            ["git", "diff", "--stat", "--stat", cfgdir],                    # a flag once
            ["git", "commit", "-m", "--amend"], ["git", "commit", "-m", "x", "extra"],
            ["git", "add"],                                                 # at least one path
            ["notify-send", "a", "b", "c"],
        ):
            with self.assertRaises(Refused, msg=argv):
                g.classify(argv)
        with self.assertRaisesRegex(Refused, "Allowed forms: `git diff"):
            g.classify(["git", "diff", "--no-index", "x"])

    def test_path_arguments_stay_in_the_roots(self):
        g = self.guard()
        cfgdir, docs = str(self.home / "cfgdir"), str(self.home / "docs")
        self.assertEqual(g.classify(["ls", "-l", "-a", cfgdir]), "safe")
        self.assertEqual(g.classify(["ls", docs]), "safe")
        self.assertEqual(g.classify(["git", "diff", "--stat", cfgdir, docs]), "safe")
        self.assertEqual(g.classify(["git", "diff"]), "safe")
        self.assertEqual(g.classify(["git", "add", cfgdir, docs]), "confirm")
        for argv in (["ls"], ["ls", "-l"], ["ls", str(self.home)], ["ls", cfgdir, "/etc"],
                     ["git", "diff", "/dev/null", str(self.home / ".ssh/id_ed25519")],
                     ["git", "add", cfgdir, "/etc/passwd"]):
            with self.assertRaises(Refused, msg=argv):
                g.classify(argv)

    def test_bad_entries_are_reported_at_start(self):
        for entry in ("NAME", "git [oops]", "git NAME fixed", "git [--flag"):
            with self.assertRaises(ValueError, msg=entry):
                self.session(commands={"safe": [entry]})


@tool("t_fetch", "test: reads outside content", {"q": {"type": "string"}}, ("q",))
def _fetch(turn, q):
    return f"page about {q}"


@tool("t_send", "test: sends data out", {"url": {"type": "string"}}, ("url",), outbound=True, trusted=True)
def _send(turn, url):
    return f"sent {url}"


@tool("t_boom", "test: fails")
def _boom(turn):
    raise RuntimeError("broke")


@tool("t_off", "test: switched off", when=lambda cfg: False)
def _off(turn):
    return "never"


class Dispatch(Base):
    def test_argument_checks_and_errors(self):
        turn = Turn(self.session())
        self.assertEqual(dispatch(turn, "t_fetch", {}), "bad arguments: missing q")
        self.assertIn("unknown x", dispatch(turn, "t_fetch", {"q": "a", "x": 1}))
        self.assertEqual(dispatch(turn, "t_fetch", None), "bad arguments: not valid JSON")
        self.assertEqual(dispatch(turn, "nope", {}), "unknown tool nope")
        self.assertEqual(dispatch(turn, "t_off", {}), "unknown tool t_off")
        self.assertEqual(dispatch(turn, "t_boom", {}), "ERROR: RuntimeError: broke")

    def test_excluded_and_blocked_tools(self):
        s = self.session()
        self.assertEqual(dispatch(Turn(s, exclude=("t_send",)), "t_send", {"url": "u"}), "unknown tool t_send")
        turn = Turn(s)
        turn.block(("t_send",), "the coding job failed")
        self.assertEqual(dispatch(turn, "t_send", {"url": "u"}), "REFUSED: the coding job failed")

    def test_outbound_is_free_until_outside_content_was_read(self):
        s = self.session(answers=[False, True])
        self.assertEqual(dispatch(Turn(s), "t_send", {"url": "http://a"}), "sent http://a")
        self.assertEqual(self.asked, [])
        dispatch(Turn(s), "t_fetch", {"q": "x"})
        self.assertEqual(s.outside, ["t_fetch"])
        # a later request in the same conversation is still marked
        self.assertEqual(dispatch(Turn(s), "t_send", {"url": "http://b/?d=secret"}), "REFUSED: user declined")
        self.assertIn("http://b/?d=secret", self.asked[0])
        self.assertIn("t_fetch", self.asked[0])
        self.assertEqual(dispatch(Turn(s), "t_send", {"url": "http://c"}), "sent http://c")
        s.clear()
        dispatch(Turn(s), "t_send", {"url": "http://d"})
        self.assertEqual(len(self.asked), 2)

    def test_results_mark_the_conversation_unless_trusted(self):
        s = self.session(commands={"safe": ["echo TEXT"]})
        dispatch(Turn(s), "t_send", {"url": "u"})                      # trusted tool
        dispatch(Turn(s), "t_boom", {})                                # failed: nothing was read
        dispatch(Turn(s), "run_command", {"command": "rm x"})          # refused
        self.assertEqual(s.outside, [])
        dispatch(Turn(s), "run_command", {"command": "echo hi"})       # another program's output
        self.assertEqual(s.outside, ["run_command"])

    def test_every_call_is_logged(self):
        s = self.session()
        dispatch(Turn(s), "t_boom", {})
        self.assertIn('"tool": "t_boom"', (self.home / "state/actions.jsonl").read_text())


class FileTools(Base):
    def test_own_files_are_trusted_and_downloads_are_not(self):
        s = self.session()
        (self.home / "cfgdir/own.conf").write_text("mine")
        (self.home / "docs/download.txt").write_text("theirs")
        self.assertTrue(dispatch(Turn(s), "read_file", {"path": str(self.home / "cfgdir/own.conf")}).endswith("\tmine"))
        dispatch(Turn(s), "list_dir", {"path": str(self.home / "cfgdir")})
        dispatch(Turn(s), "search", {"text": "mine"})
        self.assertEqual(s.outside, [])
        dispatch(Turn(s), "read_file", {"path": str(self.home / "docs/download.txt")})
        self.assertEqual(s.outside, ["read_file"])

    def test_read_in_pages_with_line_numbers_and_total(self):
        s = self.session()
        f = self.home / "cfgdir/long.txt"
        f.write_text("".join(f"line {i}\n" for i in range(1, 601)))
        first = dispatch(Turn(s), "read_file", {"path": str(f)}).splitlines()
        self.assertEqual(first[0], f"[{f}: 600 lines in total; showing 1-250; continue with offset=251]")
        self.assertEqual((first[1], first[-1]), ("    1\tline 1", "  250\tline 250"))
        last = dispatch(Turn(s), "read_file", {"path": str(f), "offset": 501}).splitlines()
        self.assertEqual((last[0], last[1]), (f"[{f}: 600 lines in total; showing 501-600]", "  501\tline 501"))
        self.assertEqual(dispatch(Turn(s), "read_file", {"path": str(f), "offset": 10, "limit": 2}),
                         f"[{f}: 600 lines in total; showing 10-11; continue with offset=12]\n"
                         "   10\tline 10\n   11\tline 11")
        self.assertIn("past the end", dispatch(Turn(s), "read_file", {"path": str(f), "offset": 900}))
        short = self.home / "cfgdir/short.txt"
        short.write_text("a\nb\n")                                # a short file still says how long it is
        self.assertEqual(dispatch(Turn(s), "read_file", {"path": str(short)}),
                         f"[{short}: 2 lines in total; showing 1-2]\n    1\ta\n    2\tb")

    def test_edit_accepts_snippets_copied_with_line_numbers(self):
        s = self.session()
        f = self.home / "cfgdir/a"
        f.write_text("one\ntwo\nthree\n")
        out = dispatch(Turn(s), "edit_file", {"path": str(f), "old": "    2\ttwo\n    3\tthree",
                                              "new": "    2\t2\n    3\t3"})
        self.assertIn("written", out)
        self.assertEqual(f.read_text(), "one\n2\n3\n")

    def test_search(self):
        s = self.session(files={"deny": [f"{self.home}/cfgdir/secret/*"]})
        (self.home / "cfgdir/secret").mkdir()
        (self.home / "cfgdir/a.lua").write_text("x = 1\nbind(SUPER + G, toggle)\n")
        (self.home / "cfgdir/secret/k").write_text("SUPER token\n")
        (self.home / "docs/n.txt").write_text("super in a download\n")
        self.assertEqual(dispatch(Turn(s), "search", {"text": "SUPER"}),
                         f"{self.home}/cfgdir/a.lua:2:bind(SUPER + G, toggle)")
        turn = Turn(s)
        self.assertIn("covers every root", dispatch(turn, "search", {"text": "nothing-like-this"}))
        again = dispatch(turn, "search", {"text": "Nothing-Like-This", "path": str(self.home / "cfgdir")})
        self.assertIn("stop searching", again)
        out = dispatch(Turn(s), "search", {"text": "super", "path": str(self.home / "docs")})
        self.assertEqual(out, f"{self.home}/docs/n.txt:1:super in a download")
        self.assertEqual(s.outside, ["search"])                    # hits from a download are outside content
        self.assertTrue(dispatch(Turn(s), "search", {"text": "x", "path": "/etc"}).startswith("REFUSED"))

    def test_edit_shows_diff_backs_up_and_keeps_mode(self):
        s = self.session()
        f = self.home / "cfgdir/a.sh"
        f.write_text("one\ntwo\n")
        f.chmod(0o755)
        out = dispatch(Turn(s), "edit_file", {"path": str(f), "old": "two", "new": "2"})
        self.assertIn("written", out)
        self.assertEqual(f.read_text(), "one\n2\n")
        self.assertEqual(f.stat().st_mode & 0o777, 0o755)
        self.assertIn("-two\n+2\n", self.asked[0])
        self.assertEqual(len(list((self.home / "state/backups").rglob("a.sh"))), 1)

    def test_several_edits_are_one_approval_and_all_or_nothing(self):
        s = self.session()
        f = self.home / "cfgdir/a"
        f.write_text("alpha\nbeta\ngamma\n")
        out = dispatch(Turn(s), "edit_file", {"path": str(f), "edits": [{"old": "alpha", "new": "A"},
                                                                         {"old": "gamma", "new": "C"}]})
        self.assertIn("written", out)
        self.assertEqual((f.read_text(), len(self.asked)), ("A\nbeta\nC\n", 1))
        out = dispatch(Turn(s), "edit_file", {"path": str(f), "edits": [{"old": "beta", "new": "B"},
                                                                         {"old": "missing", "new": "x"}]})
        self.assertIn("found 0 times", out)
        self.assertEqual((f.read_text(), len(self.asked)), ("A\nbeta\nC\n", 1))
        self.assertTrue(dispatch(Turn(s), "edit_file", {"path": str(f)}).startswith("ERROR"))

    def test_diff_is_readable_without_a_final_newline(self):
        s = self.session()
        f = self.home / "cfgdir/a"
        f.write_text("hello")
        dispatch(Turn(s), "write_file", {"path": str(f), "content": "goodbye"})
        self.assertIn("-hello\n\\ No newline at end of file\n+goodbye\n", self.asked[0])
        self.assertIn(f"--- a{f}\n", self.asked[0])

    def test_declined_write_changes_nothing(self):
        s = self.session(answers=[False])
        f = self.home / "cfgdir/a"
        f.write_text("x")
        out = dispatch(Turn(s), "write_file", {"path": str(f), "content": "y"})
        self.assertEqual((out, f.read_text()), ("REFUSED: user declined", "x"))

    def test_edit_needs_one_match_and_writes_stay_in_roots(self):
        s = self.session()
        f = self.home / "cfgdir/a"
        f.write_text("x x")
        self.assertIn("found 2 times", dispatch(Turn(s), "edit_file", {"path": str(f), "old": "x", "new": "y"}))
        out = dispatch(Turn(s), "write_file", {"path": str(self.home / "docs/n"), "content": "y"})
        self.assertTrue(out.startswith("REFUSED"))
        self.assertEqual(self.asked, [])


class CommandTool(Base):
    def test_safe_confirm_refused_and_alias(self):
        s = self.session(answers=[True, False], commands={
            "safe": ["echo hi TEXT...", "say TEXT"], "confirm": ["echo risky"], "aliases": {"say": "echo said"}})
        self.assertEqual(dispatch(Turn(s), "run_command", {"command": "echo hi there"}), "exit 0\nhi there")
        self.assertEqual(dispatch(Turn(s), "run_command", {"command": "say more"}), "exit 0\nsaid more")
        self.assertEqual(self.asked, [])
        self.assertEqual(dispatch(Turn(s), "run_command", {"command": "echo risky"}), "exit 0\nrisky")
        self.assertEqual(dispatch(Turn(s), "run_command", {"command": "echo risky"}), "REFUSED: user declined")
        self.assertTrue(dispatch(Turn(s), "run_command", {"command": "echo $HOME; id"}).startswith("REFUSED"))
        self.assertEqual(dispatch(Turn(s), "run_command", {"command": "echo hi $HOME"}), "exit 0\nhi $HOME")


if __name__ == "__main__":
    unittest.main()
