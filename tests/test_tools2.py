"""Web search, screen and python sandbox, against stand-in programs and the
scripted model server."""

import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import FakeServer, make_cfg, make_session, text

from computer_agent import tools  # noqa: F401
from computer_agent.llm import LLM
from computer_agent.registry import Turn, dispatch

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


def stub(directory: Path, name: str, body: str) -> None:
    f = directory / name
    f.write_text("#!/bin/sh\n" + body)
    f.chmod(f.stat().st_mode | stat.S_IXUSR)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        os.environ["PATH"] = f"{self.bin}:{old['PATH']}"

    def session(self, replies=(), **over):
        self.server = FakeServer(list(replies))
        self.addCleanup(self.server.close)
        over.setdefault("llm", {})
        over["llm"] = {"url": self.server.url, **over["llm"]}
        cfg = make_cfg(self.home, **over)
        s = make_session(cfg)
        s.llm = LLM(cfg)
        return s


@unittest.skipUnless(importlib.util.find_spec("ddgs"), "optional ddgs package not installed")
class WebSearch(Base):
    def test_results(self):
        s = self.session()
        with mock.patch("ddgs.DDGS") as fake:
            fake.return_value.text.return_value = [{"title": "T", "href": "https://x", "body": "B"}]
            self.assertEqual(dispatch(Turn(s), "web_search", {"query": " q "}), "T\nhttps://x\nB")
        fake.return_value.text.assert_called_once_with("q", max_results=5)


class Screen(Base):
    def test_a_model_without_eyes_is_an_error(self):
        stub(self.bin, "hyprctl", "echo '[]'\n")
        stub(self.bin, "grim", f'cp {self.home}/p.png "$1"\n')
        (self.home / "p.png").write_bytes(PNG)
        s = self.session(replies=[])                            # server answers 500
        out = dispatch(Turn(s), "look_at_screen", {"question": "what is open?"})
        self.assertTrue(out.startswith("ERROR: m-a could not look at the screen"), out)

    def test_screen(self):
        stub(self.bin, "hyprctl", 'echo \'[{"name":"eDP-1","focused":true}]\'\n')
        stub(self.bin, "grim", f'printf "%s " "$@" > {self.home}/grim.args; cp {self.home}/p.png "$3"\n')
        (self.home / "p.png").write_bytes(PNG)
        s = self.session(replies=[text("an error dialog")])
        self.assertEqual(dispatch(Turn(s), "look_at_screen", {"question": "what is open?"}),
                         "[screen] an error dialog")
        self.assertTrue((self.home / "grim.args").read_text().startswith("-o eDP-1 "))
        part = self.server.requests[0]["messages"][0]["content"]
        self.assertEqual(part[0], {"type": "text", "text": "what is open?"})
        self.assertTrue(part[1]["image_url"]["url"].startswith("data:image/png;base64,iVBOR"))


class Sandbox(Base):
    def test_runs_python_through_bwrap_with_limits(self):
        # Stand-in bwrap: drops its own options and runs the command at the end.
        stub(self.bin, "bwrap", 'printf "%s\\n" "$@" > "$BWRAP_ARGS"\nwhile [ "$2" != "-I" ]; do shift; done\n'
                               'exec "$@"\n')
        os.environ["BWRAP_ARGS"] = str(self.home / "bwrap.args")
        s = self.session(python={"interpreter": sys.executable})
        self.assertIn("python", s.tools())
        code = "import resource\nprint(6*7, resource.getrlimit(resource.RLIMIT_CPU))"
        out = dispatch(Turn(s), "python", {"code": code})
        self.assertEqual(out, "exit 0\n42 (30, 30)")
        args = (self.home / "bwrap.args").read_text().split("\n")
        for flag in ("--unshare-all", "--clearenv", "--die-with-parent"):
            self.assertIn(flag, args)
        self.assertEqual(args[-4:-1], [str(Path(sys.executable).resolve()), "-I", "-"])    # the real file, not a link
        self.assertEqual(args[args.index("--tmpfs") + 1], "/tmp")
        hidden = [args[i + 1] for i, a in enumerate(args) if a == "--tmpfs"]
        self.assertTrue(hidden and all(Path(d).is_dir() for d in hidden))       # never a missing directory
        self.assertIn("(no output", dispatch(Turn(s), "python", {"code": "x = 1"}))

    def test_system_python_needs_no_home_mapping(self):
        from computer_agent.tools.sandbox import argv
        a = argv("bwrap", "/usr/bin/python3")
        binds = [a[i + 1] for i, x in enumerate(a) if x == "--ro-bind"]
        self.assertEqual(binds, ["/"])
        venv = self.home / "venv/bin"
        venv.mkdir(parents=True)
        os.symlink(sys.executable, venv / "python")                 # like a venv: a link to the real one
        a = argv("bwrap", str(venv / "python"))
        self.assertEqual(a[-3], str(Path(sys.executable).resolve()))

    def test_a_sandbox_failure_is_an_error(self):
        stub(self.bin, "bwrap", 'echo "bwrap: Can\'t mkdir /media: Read-only file system" >&2; exit 1\n')
        out = dispatch(Turn(self.session(python={"interpreter": sys.executable})), "python", {"code": "print(1)"})
        self.assertEqual(out, "ERROR: sandbox could not start: bwrap: Can't mkdir /media: Read-only file system")

    def test_not_offered_without_bwrap_or_interpreter(self):
        stub(self.bin, "bwrap", "exit 0\n")
        self.assertNotIn("python", self.session(python={"interpreter": "/nonexistent/python3"}).tools())
        os.environ["PATH"] = str(self.home / "empty")
        self.assertNotIn("python", self.session(python={"interpreter": sys.executable}).tools())


if __name__ == "__main__":
    unittest.main()
