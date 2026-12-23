"""MCP client against a small stdio server."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from support import make_cfg, make_session

from computer_agent import mcp, tools  # noqa: F401
from computer_agent.registry import Turn, dispatch

FAKE = str(Path(__file__).with_name("fake_mcp.py"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        self.starts = self.home / "starts"
        old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        os.environ["FAKE_MCP_STARTS"] = str(self.starts)

    def hub(self, **spec):
        server = {"enabled": True, "command": sys.executable, "args": ["-I", FAKE], **spec}
        cfg = make_cfg(self.home, mcp={"servers": {"srv": server, "off": {"enabled": False, "command": "x"}}})
        session = make_session(cfg)
        hub = mcp.Hub(cfg, cache=self.home / "cache")
        self.addCleanup(hub.close)
        session.providers.append(hub)
        return session, hub

    def started(self) -> int:
        return len(self.starts.read_text().splitlines()) if self.starts.exists() else 0


class Mcp(Base):
    def test_tools_are_listed_across_pages_and_named(self):
        session, hub = self.hub()
        names = [n for n in session.tools() if n.startswith("mcp_")]
        self.assertEqual(names, ["mcp_srv_fetch", "mcp_srv_git_status", "mcp_srv_boom"])
        t = session.tools()["mcp_srv_fetch"]
        self.assertEqual((t.required, t.description), (("url",), "[srv] Fetch a URL."))

    def test_call_result_and_error(self):
        session, hub = self.hub()
        out = dispatch(Turn(session), "mcp_srv_fetch", {"url": "https://a"})
        self.assertEqual(out, 'fetch {"url": "https://a"}\n[image content]')
        self.assertEqual(dispatch(Turn(session), "mcp_srv_boom", {}), "ERROR: bad")

    def test_allow_list(self):
        session, hub = self.hub(tools=["git-status"])
        self.assertEqual([n for n in session.tools() if n.startswith("mcp_")], ["mcp_srv_git_status"])

    def test_tool_list_is_cached_and_the_server_starts_on_first_call(self):
        session, hub = self.hub()
        session.tools()
        hub.close()
        self.assertEqual(self.started(), 1)
        session, hub = self.hub()                              # a new run: from the cache
        self.assertIn("mcp_srv_fetch", session.tools())
        self.assertEqual(self.started(), 1)
        dispatch(Turn(session), "mcp_srv_fetch", {"url": "u"})
        self.assertEqual(self.started(), 2)
        session, hub = self.hub(args=["-I", FAKE, "--changed"])   # other settings: listed again
        session.tools()
        self.assertEqual(self.started(), 3)

    def test_a_server_that_died_is_started_again(self):
        session, hub = self.hub()
        dispatch(Turn(session), "mcp_srv_fetch", {"url": "u"})
        proc = hub.running["srv"].proc
        proc.kill()
        proc.wait()
        self.assertIn('fetch {"url": "u"}', dispatch(Turn(session), "mcp_srv_fetch", {"url": "u"}))
        self.assertEqual(self.started(), 2)

    def test_a_broken_server_does_not_stop_the_agent(self):
        session, hub = self.hub(command="/nonexistent/server")
        self.assertFalse([n for n in session.tools() if n.startswith("mcp_")])
        self.assertIn("srv", hub.errors)
        self.assertIn("read_file", session.tools())


if __name__ == "__main__":
    unittest.main()
