"""Config layers, guard, registry and the file tools."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import make_cfg, make_session, pdf

from computer_agent import config, tools  # noqa: F401
from computer_agent.guard import Refused
from computer_agent.registry import Turn, dispatch, tool
from computer_agent.tools import files


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)

    def session(self, **over):
        return make_session(make_cfg(self.home, **over))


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

    def test_deny_adds_up_across_layers(self):
        d = self.home / "conf"
        d.mkdir()
        (d / "config.toml").write_text('[files]\ndeny = ["~/a/*"]\nroots = ["~/x"]\n')
        (d / "local.toml").write_text('[files]\ndeny = ["~/b/*", "~/a/*"]\nroots = ["~/y"]\n')
        f = config.load(d)["files"]
        self.assertEqual(f["deny"][-2:], ["~/a/*", "~/b/*"])
        self.assertIn("~/.ssh/*", f["deny"])                           # the defaults survive
        self.assertEqual(f["roots"], ["~/y"])                          # ordinary lists are replaced

    def test_unknown_keys_are_found(self):
        d = self.home / "conf"
        d.mkdir()
        (d / "config.toml").write_text('[files]\ndeny_write = []\n[apps]\nanything = "x"\n[desktop.calls]\nq = "r"\n')
        (d / "local.toml").write_text('[llm]\nmodel = "m"\n[voice]\nwake = 1\n[commands]\nsafe = []\n')
        self.assertEqual(config.unknown_keys(d), {str(d / "config.toml"): ["files.deny_write"],
                                                  str(d / "local.toml"): ["voice.wake", "commands"]})

    def test_defaults_alone_load(self):
        cfg = config.load(self.home / "missing")
        self.assertEqual(cfg["files"]["roots"], [])
        self.assertEqual(len(cfg["_layers"]), 1)


class GuardPaths(Base):
    def test_roots(self):
        g = self.session().guard
        inside = self.home / "cfgdir/a.conf"
        self.assertEqual(g.path(str(inside)), inside)
        g.path(str(self.home / "docs/x.txt"))
        for p in ("elsewhere", "cfgdir/../elsewhere/x"):
            with self.assertRaises(Refused, msg=p):
                g.path(str(self.home / p))

    def test_symlink_cannot_leave_the_roots(self):
        g = self.session().guard
        (self.home / "secret").write_text("s")
        os.symlink(self.home / "secret", self.home / "cfgdir/link")
        with self.assertRaises(Refused):
            g.path(str(self.home / "cfgdir/link"))

    def test_deny(self):
        g = self.session(files={"deny": [f"{self.home}/cfgdir/private/*"]}).guard
        for p in ("cfgdir/private/key", "cfgdir/private", "cfgdir/app/.env", "docs/my-secret-codes.txt",
                  "docs/vault.kdbx"):
            with self.assertRaises(Refused, msg=p):
                g.path(str(self.home / p))
        self.assertFalse(g.allowed(self.home / "docs/.env"))
        self.assertTrue(g.allowed(self.home / "docs/notes.txt"))


@tool("t_echo", "test", {"q": {"type": "string"}}, ("q",))
def _echo(turn, q):
    return f"echo {q}"


@tool("t_boom", "test: fails")
def _boom(turn):
    raise RuntimeError("broke")


@tool("t_refuse", "test: refused")
def _refuse(turn):
    raise Refused("not allowed")


@tool("t_off", "test: switched off", when=lambda cfg: False)
def _off(turn):
    return "never"


class Dispatch(Base):
    def test_argument_checks_and_errors(self):
        turn = Turn(self.session())
        self.assertEqual(dispatch(turn, "t_echo", {}), "bad arguments: missing q")
        self.assertIn("unknown x", dispatch(turn, "t_echo", {"q": "a", "x": 1}))
        self.assertEqual(dispatch(turn, "t_echo", None), "bad arguments: not valid JSON")
        self.assertEqual(dispatch(turn, "nope", {}), "unknown tool nope")
        self.assertEqual(dispatch(turn, "t_off", {}), "unknown tool t_off")
        self.assertEqual(dispatch(turn, "t_boom", {}), "ERROR: RuntimeError: broke")
        self.assertEqual(dispatch(turn, "t_refuse", {}), "REFUSED: not allowed")

    def test_log_keeps_calls_and_errors_but_no_results(self):
        s = self.session()
        dispatch(Turn(s), "t_echo", {"q": "private text"})
        dispatch(Turn(s), "t_boom", {})
        log = s.log.path.read_text().splitlines()
        rows = [json.loads(r) for r in log]
        self.assertEqual([(r["tool"], r["status"]) for r in rows], [("t_echo", "ok"), ("t_boom", "error")])
        self.assertNotIn("echo private text", s.log.path.read_text())          # the result is not kept
        self.assertEqual(rows[1]["error"], "ERROR: RuntimeError: broke")
        self.assertEqual(oct(s.log.dir.stat().st_mode & 0o777), "0o700")


class ReadFile(Base):
    def test_pages_with_line_numbers_and_total(self):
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
        short.write_text("a\nb\n")
        self.assertEqual(dispatch(Turn(s), "read_file", {"path": str(short)}),
                         f"[{short}: 2 lines in total; showing 1-2]\n    1\ta\n    2\tb")

    @unittest.skipUnless(shutil.which("pdftotext"), "needs pdftotext")
    def test_pdf_is_read_as_text(self):
        s = self.session()
        f = self.home / "docs/garden.pdf"
        f.write_bytes(pdf("organic gardening with compost"))
        out = dispatch(Turn(s), "read_file", {"path": str(f)})
        self.assertTrue(out.startswith(f"[{f}: "), out)
        self.assertIn("organic gardening with compost", out)

    def test_binary_folder_and_outside(self):
        s = self.session()
        (self.home / "docs/b.bin").write_bytes(b"\0\1\2")
        self.assertIn("not a text file or PDF", dispatch(Turn(s), "read_file", {"path": str(self.home / "docs/b.bin")}))
        self.assertIn("use list_dir", dispatch(Turn(s), "read_file", {"path": str(self.home / "docs")}))
        self.assertTrue(dispatch(Turn(s), "read_file", {"path": "/etc/hostname"}).startswith("REFUSED"))

    def test_nothing_can_write(self):
        names = set(self.session().tools())
        self.assertFalse(names & {"edit_file", "write_file", "run_command", "shell", "memory"})


class ListAndFind(Base):
    def setUp(self):
        super().setUp()
        self.s = self.session()
        for rel, age in (("docs/Lease 2026.pdf", 30), ("docs/taxes/lease-old.pdf", 400), ("docs/.env", 1),
                         ("cfgdir/hypr/keybinds.lua", 5), ("docs/.git/lease.pdf", 1)):
            p = self.home / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
            t = p.stat().st_mtime - age * 86400
            os.utime(p, (t, t))

    def test_list_dir_hides_denied_files(self):
        out = dispatch(Turn(self.s), "list_dir", {"path": str(self.home / "docs")})
        self.assertNotIn(".env", out)
        self.assertIn("Lease 2026.pdf", out)

    def test_find_by_words_newest_first_and_by_pattern(self):
        out = dispatch(Turn(self.s), "find_files", {"name": "lease"}).splitlines()
        self.assertEqual([ln.split("  (")[0] for ln in out],
                         [f"{self.home}/docs/Lease 2026.pdf", f"{self.home}/docs/taxes/lease-old.pdf"])   # no .git
        self.assertIn("KB, ", out[0])
        both = dispatch(Turn(self.s), "find_files", {"name": "lease 2026"})
        self.assertEqual(both.count("\n"), 0)
        self.assertIn("keybinds.lua", dispatch(Turn(self.s), "find_files", {"name": "*.lua"}))
        narrowed = dispatch(Turn(self.s), "find_files", {"name": "lease", "path": str(self.home / "docs/taxes")})
        self.assertNotIn("2026", narrowed)
        self.assertIn("no file name matches", dispatch(Turn(self.s), "find_files", {"name": "gardening"}))
        self.assertNotIn(".env", dispatch(Turn(self.s), "find_files", {"name": "env"}))
        self.assertTrue(dispatch(Turn(self.s), "find_files", {"name": "x", "path": "/etc"}).startswith("REFUSED"))


class Search(Base):
    def test_text_any_word_per_file_limit_and_deny(self):
        s = self.session(files={"deny": [f"{self.home}/cfgdir/secret/*"]})
        (self.home / "cfgdir/secret").mkdir()
        (self.home / "cfgdir/a.lua").write_text("x = 1\nbind(SUPER + G, toggle)\n")
        (self.home / "cfgdir/secret/k").write_text("SUPER token\n")
        (self.home / "docs/n.txt").write_text("compost heap\n" + "garden\n" * 10)
        self.assertEqual(dispatch(Turn(s), "search", {"text": "SUPER"}),
                         f"{self.home}/cfgdir/a.lua:2:bind(SUPER + G, toggle)")
        out = dispatch(Turn(s), "search", {"text": "organic|compost|garden"}).splitlines()
        self.assertEqual(len(out), files.PER_FILE)                         # one file cannot fill the list
        self.assertEqual(out[0], f"{self.home}/docs/n.txt:1:compost heap")
        turn = Turn(s)
        self.assertIn("covers every folder", dispatch(turn, "search", {"text": "nothing-like-this"}))
        again = dispatch(turn, "search", {"text": "Nothing-Like-This", "path": str(self.home / "cfgdir")})
        self.assertIn("stop searching", again)
        self.assertTrue(dispatch(Turn(s), "search", {"text": "x", "path": "/etc"}).startswith("REFUSED"))

    def test_rga_is_used_for_pdfs_when_installed(self):
        found = {"rga": "/usr/bin/rga", "rg": "/usr/bin/rg"}
        with mock.patch.object(files.shutil, "which", found.get):
            argv = files._search_argv(["garden", "compost"], [Path("/d")])
        self.assertEqual(argv[:2], ["rga", "--rga-adapters=poppler"])
        self.assertEqual(argv[-6:], ["-e", "garden", "-e", "compost", "--", "/d"])
        with mock.patch.object(files.shutil, "which", {"rg": "/usr/bin/rg"}.get):
            self.assertEqual(files._search_argv(["a"], [Path("/d")])[0], "rg")
        with mock.patch.object(files.shutil, "which", {}.get):
            self.assertEqual(files._search_argv(["a"], [Path("/d")])[0], "grep")

    @unittest.skipUnless(shutil.which("rga") and shutil.which("pdftotext"), "needs ripgrep-all")
    def test_pdf_content_with_rga(self):
        s = self.session()
        (self.home / "docs/book.pdf").write_bytes(pdf("organic gardening with compost"))
        (self.home / "docs/other.pdf").write_bytes(pdf("tax return 2025"))
        out = dispatch(Turn(s), "search", {"text": "organic|garden"})
        self.assertIn(f"{self.home}/docs/book.pdf:", out)
        self.assertNotIn("other.pdf", out)


if __name__ == "__main__":
    unittest.main()
