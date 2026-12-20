"""MCP client against a small stdio server, and the notes index against the
scripted embedding server."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from support import FakeServer, make_cfg, make_session

from computer_agent import embeddings, mcp, tools  # noqa: F401
from computer_agent.llm import LLM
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

    def hub(self, answers=None, **spec):
        server = {"enabled": True, "command": sys.executable, "args": ["-I", FAKE], **spec}
        cfg = make_cfg(self.home, mcp={"servers": {"srv": server, "off": {"enabled": False, "command": "x"}}})
        session, self.asked = make_session(cfg, answers)
        hub = mcp.Hub(cfg, cache=self.home / "cache")
        self.addCleanup(hub.close)
        session.providers.append(hub)
        return session, hub

    def started(self) -> int:
        return len(self.starts.read_text().splitlines()) if self.starts.exists() else 0


class Mcp(Base):
    def test_tools_are_listed_across_pages_and_named(self):
        session, hub = self.hub(confirm=False)
        names = [n for n in session.tools() if n.startswith("mcp_")]
        self.assertEqual(names, ["mcp_srv_fetch", "mcp_srv_git_status", "mcp_srv_boom"])
        t = session.tools()["mcp_srv_fetch"]
        self.assertEqual((t.required, t.outbound, t.description), (("url",), True, "[srv] Fetch a URL."))

    def test_call_result_error_and_marking(self):
        session, hub = self.hub(confirm=False)
        out = dispatch(Turn(session), "mcp_srv_fetch", {"url": "https://a"})
        self.assertEqual(out, 'fetch {"url": "https://a"}\n[image content]')
        self.assertEqual(session.outside, ["mcp_srv_fetch"])                # results are outside content
        self.assertEqual(dispatch(Turn(session), "mcp_srv_boom", {}), "ERROR: bad")

    def test_outbound_asks_after_outside_content_and_confirm_asks_always(self):
        session, hub = self.hub(answers=[False], confirm=False)
        session.taint("web_search")
        self.assertEqual(dispatch(Turn(session), "mcp_srv_fetch", {"url": "https://x/?q=secret"}),
                         "REFUSED: user declined")
        self.assertIn("https://x/?q=secret", self.asked[0])
        session, hub = self.hub(answers=[True])                             # confirm defaults to on
        dispatch(Turn(session), "mcp_srv_git_status", {})
        self.assertIn("MCP srv: git-status", self.asked[0])
        session, hub = self.hub(confirm=False, outbound=False)
        session.taint("web_search")
        dispatch(Turn(session), "mcp_srv_git_status", {})
        self.assertEqual(self.asked, [])

    def test_allow_list(self):
        session, hub = self.hub(confirm=False, tools=["git-status"])
        self.assertEqual([n for n in session.tools() if n.startswith("mcp_")], ["mcp_srv_git_status"])

    def test_tool_list_is_cached_and_the_server_starts_on_first_call(self):
        session, hub = self.hub(confirm=False)
        session.tools()
        hub.close()
        self.assertEqual(self.started(), 1)
        session, hub = self.hub(confirm=False)                              # a new run: from the cache
        self.assertIn("mcp_srv_fetch", session.tools())
        self.assertEqual(self.started(), 1)
        dispatch(Turn(session), "mcp_srv_fetch", {"url": "u"})
        self.assertEqual(self.started(), 2)
        session, hub = self.hub(confirm=False, args=["-I", FAKE, "--changed"])   # other settings: listed again
        session.tools()
        self.assertEqual(self.started(), 3)

    def test_a_broken_server_does_not_stop_the_agent(self):
        session, hub = self.hub(command="/nonexistent/server")
        self.assertFalse([n for n in session.tools() if n.startswith("mcp_")])
        self.assertIn("srv", hub.errors)
        self.assertIn("read_file", session.tools())


class Notes(Base):
    def setUp(self):
        super().setUp()
        self.server = FakeServer()
        self.addCleanup(self.server.close)
        notes = self.home / "docs/notes"
        notes.mkdir(parents=True)
        (notes / "pets.md").write_text("The cat sleeps on the sofa.\n\nNothing else here.\n")
        (notes / "walks.md").write_text("Walk the dog dog at six.\n")
        (notes / "skip.bin").write_text("cat")
        (notes / ".hidden.md").write_text("cat")
        self.cfg = make_cfg(self.home, llm={"url": self.server.url},
                            embeddings={"model": "emb", "index": str(self.home / "state/index.sqlite"),
                                        "query_prefix": "Q: "},
                            knowledge={"folders": [str(notes)], "auto_index_files": 5})
        self.session, _ = make_session(self.cfg)
        self.session.llm = LLM(self.cfg)

    def test_search_indexes_changes_and_ranks_by_meaning(self):
        out = dispatch(Turn(self.session), "search_notes", {"query": "where does the dog walk"})
        first = out.split("\n\n")[0]
        self.assertTrue(first.startswith(f"{self.home}/docs/notes/walks.md:1 (match "), out)
        self.assertNotIn("skip.bin", out)
        self.assertEqual(self.session.outside, ["search_notes"])
        queries = [r["input"] for r in self.server.requests if r["input"][0].startswith("Q: ")]
        self.assertEqual(queries, [["Q: where does the dog walk"]])

    def test_only_changed_files_are_embedded_again_and_deleted_ones_dropped(self):
        index = embeddings.Index(self.cfg, self.session.llm)
        found = embeddings.files(self.cfg, [])
        self.assertEqual([f.name for f in found], ["pets.md", "walks.md"])
        self.assertEqual(index.update(index.stale(found)), 2)        # one passage per short file
        self.assertEqual(index.stale(found), [])
        pets = self.home / "docs/notes/pets.md"
        pets.write_text("now about a cat only\n")
        os.utime(pets, (1, 1))
        self.assertEqual([f.name for f in index.stale(found)], ["pets.md"])
        (self.home / "docs/notes/walks.md").unlink()
        index.stale(embeddings.files(self.cfg, []))
        srcs = {r[0] for r in index.db.execute("SELECT src FROM chunks")}
        self.assertNotIn(str(self.home / "docs/notes/walks.md"), srcs)

    def test_too_many_changes_ask_for_a_full_index(self):
        for i in range(6):
            (self.home / f"docs/notes/n{i}.md").write_text("x")
        out = dispatch(Turn(self.session), "search_notes", {"query": "x"})
        self.assertIn("agent --index", out)

    def test_hidden_without_model_or_folders(self):
        cfg = make_cfg(self.home)
        session, _ = make_session(cfg)
        self.assertNotIn("search_notes", session.tools())


if __name__ == "__main__":
    unittest.main()
