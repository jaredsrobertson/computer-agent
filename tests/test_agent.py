"""Model client and agent loop against a scripted server."""

import tempfile
import unittest
from pathlib import Path

from support import FakeServer, call, make_cfg, make_session, text

from computer_agent import tools  # noqa: F401
from computer_agent.agent import NO_ANSWER, TOO_MANY, Agent, multi_step
from computer_agent.llm import LLM, LLMError


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)

    def start(self, replies, answers=None, **over):
        self.server = FakeServer(replies)
        self.addCleanup(self.server.close)
        cfg = make_cfg(self.home, **over)
        cfg["llm"]["url"] = self.server.url
        self.llm = LLM(cfg)
        self.session, self.asked = make_session(cfg, answers)
        return cfg


class Client(Base):
    def test_text_streams_and_thinking_is_dropped(self):
        self.start([[{"reasoning_content": "hmm, let me think"}, *text("hello there")]])
        pieces = []
        reply = self.llm.chat([{"role": "user", "content": "hi"}], on_text=pieces.append)
        self.assertEqual((reply.content, "".join(pieces)), ("hello there", "hello there"))
        self.assertEqual(reply.thought, 17)
        self.assertEqual(reply.message(), {"role": "assistant", "content": "hello there"})
        body = self.server.requests[0]
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual((body["model"], body["stream"]), ("m-a", True))
        self.assertNotIn("tools", body)

    def test_tool_calls_are_joined_across_events(self):
        self.start([[*call("a", {"x": 1}, 0), *call("b", {"path": "/p q"}, 1)]])
        reply = self.llm.chat([], tools=[{"type": "function"}])
        self.assertEqual([(c.name, c.args, c.id) for c in reply.calls],
                         [("a", {"x": 1}, "c0"), ("b", {"path": "/p q"}, "c1")])
        self.assertEqual(reply.message()["tool_calls"][0]["function"], {"name": "a", "arguments": '{"x": 1}'})

    def test_broken_arguments_are_none_and_empty_is_empty(self):
        self.start([[{"tool_calls": [{"index": 0, "function": {"name": "a", "arguments": '{"x": '}}]}],
                    [{"tool_calls": [{"index": 0, "function": {"name": "a"}}]}]])
        self.assertIsNone(self.llm.chat([]).calls[0].args)
        reply = self.llm.chat([])
        self.assertEqual((reply.calls[0].args, reply.calls[0].id), ({}, "call_0"))

    def test_thinking_can_be_left_on(self):
        self.start([text("ok")], llm={"think": True})
        self.llm.chat([])
        self.assertNotIn("chat_template_kwargs", self.server.requests[0])

    def test_models_running_once_embed(self):
        self.start([text("one shot")])
        self.assertEqual(self.llm.models(), ["m-a", "m-b"])
        self.assertEqual(self.llm.running(), ["m-a"])
        self.assertEqual(self.llm.once("sys", "user"), "one shot")
        self.assertEqual(self.llm.embed(["a", "bbb"], "e"), [[1.0], [3.0]])       # server order is reversed

    def test_broken_or_short_stream_is_an_error(self):
        self.start([])
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        def serve(body: bytes):
            class H(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_POST(self):
                    self.rfile.read(int(self.headers["Content-Length"]))
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.shutdown)
            return f"http://127.0.0.1:{httpd.server_port}"

        good = "data: " + json.dumps({"choices": [{"delta": {"content": "half an ans"}}]}) + "\n\n"
        self.llm.url = serve((good + "data: {not json\n\n").encode())
        with self.assertRaisesRegex(LLMError, "broke off"):
            self.llm.chat([])
        self.llm.url = serve(good.encode())                 # no [DONE]
        with self.assertRaisesRegex(LLMError, "ended early"):
            self.llm.chat([])

    def test_errors_are_readable(self):
        self.start([])
        with self.assertRaisesRegex(LLMError, "HTTP 500"):
            self.llm.chat([])
        self.llm.url = "http://127.0.0.1:9"
        with self.assertRaisesRegex(LLMError, "cannot reach the model server"):
            self.llm.models()


class Evals(unittest.TestCase):
    def test_judge(self):
        from computer_agent.evals import judge
        case = {"tool": "desktop", "args": {"action": "volume", "value": ["30", "30%"]}}
        self.assertEqual(judge(case, "desktop", {"action": "Volume ", "value": 30}), "")
        self.assertEqual(judge(case, "desktop", {"action": "volume", "value": "40"}), "value='40'")
        self.assertEqual(judge(case, "music", {}), "called music")
        self.assertEqual(judge(case, None, None), "no tool call")
        self.assertEqual(judge({"tool": ["a", "b"]}, "b", {"x": 1}), "")

    def test_shipped_cases_parse(self):
        import tomllib
        from pathlib import Path
        cases = tomllib.loads((Path(__file__).parent.parent / "evals/cases.toml").read_text())["case"]
        self.assertTrue(all("ask" in c and "tool" in c for c in cases))


class Loop(Base):
    def test_plain_chat_has_no_tools(self):
        self.start([text("hi")])
        agent = Agent(self.llm, None)
        self.assertEqual(agent.ask("hello"), "hi")
        self.assertNotIn("tools", self.server.requests[0])

    def test_tool_round_trip(self):
        f = self.home / "cfgdir/a.conf"
        self.start([call("read_file", {"path": str(f)}), text("It is red.")])
        f.write_text("color = red")
        seen, said = [], []
        agent = Agent(self.llm, self.session)
        self.assertEqual(agent.ask("what color?", on_tool=lambda n, a, result=None: seen.append((n, result)),
                                   on_text=said.append), "It is red.")
        self.assertEqual(seen, [("read_file", None)])
        self.assertEqual("".join(said), "It is red.")
        second = self.server.requests[1]["messages"]
        self.assertEqual(second[-1], {"role": "tool", "tool_call_id": "c0", "content": "color = red"})
        self.assertEqual(second[-2]["tool_calls"][0]["function"]["name"], "read_file")
        names = [t["function"]["name"] for t in self.server.requests[0]["tools"]]
        self.assertIn("run_command", names)
        self.assertNotIn("t_off", names)
        system = second[0]["content"]
        self.assertIn("read a file before editing", system)
        self.assertIn("Allowed: uptime; free -h; df -h", system)           # the whitelist is in the prompt

    def test_refusal_reaches_model_and_front_end(self):
        self.start([call("read_file", {"path": "/etc/shadow"}), text("I may not read that.")])
        seen = []
        Agent(self.llm, self.session).ask("read it", on_tool=lambda n, a, result=None: seen.append(result))
        self.assertTrue(seen[1].startswith("REFUSED"))
        self.assertTrue(self.server.requests[1]["messages"][-1]["content"].startswith("REFUSED"))

    def test_broken_arguments_go_back_as_an_error(self):
        self.start([[{"tool_calls": [{"index": 0, "id": "c0", "function": {"name": "read_file", "arguments": "{"}}]}],
                    text("sorry")])
        Agent(self.llm, self.session).ask("x")
        self.assertEqual(self.server.requests[1]["messages"][-1]["content"], "bad arguments: not valid JSON")

    def test_multi_step_request_gets_plan_and_self_check(self):
        self.assertTrue(multi_step("switch to nord and open the battery panel"))
        self.assertFalse(multi_step("open the battery panel"))
        d = self.home / "cfgdir"
        self.start([call("list_dir", {"path": str(d)}), text("first answer"), text("checked answer")])
        said = []
        reply = Agent(self.llm, self.session).ask("list the config dir, then tell me a joke", on_text=said.append)
        self.assertEqual((reply, "".join(said)), ("checked answer", "checked answer"))
        self.assertIn("several parts", self.server.requests[0]["messages"][-1]["content"])
        self.assertIn("Self-check", self.server.requests[2]["messages"][-1]["content"])

    def test_empty_reply_after_a_tool_is_nudged_once(self):
        d = self.home / "cfgdir"
        self.start([call("list_dir", {"path": str(d)}), [], text("done")])
        self.assertEqual(Agent(self.llm, self.session).ask("list it"), "done")
        self.assertIn("Continue", self.server.requests[2]["messages"][-1]["content"])

    def test_empty_first_reply_and_step_limit(self):
        self.start([[]])
        self.assertEqual(Agent(self.llm, self.session).ask("hi"), NO_ANSWER)
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d})] * 3, llm={"max_steps": 3})
        said = []
        self.assertEqual(Agent(self.llm, self.session).ask("loop", on_text=said.append), TOO_MANY)
        self.assertEqual(said, [TOO_MANY])                  # shown, not only returned

    def test_interrupted_or_failed_request_leaves_no_trace(self):
        d = str(self.home / "cfgdir")
        self.start([text("first"), call("list_dir", {"path": d})])
        agent = Agent(self.llm, self.session)
        agent.ask("one")
        before = list(agent.messages)

        def interrupt(*a, **k):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            agent.ask("two", on_tool=interrupt)             # Ctrl-C while a tool is about to run
        self.assertEqual(agent.messages, before)
        with self.assertRaises(LLMError):                   # server has no reply left: HTTP 500
            agent.ask("three")
        self.assertEqual(agent.messages, before)

    def test_clear_forgets_messages_and_outside_mark(self):
        self.start([text("a")])
        agent = Agent(self.llm, self.session)
        agent.ask("hi")
        self.session.taint("web")
        agent.reset()
        self.assertEqual((len(agent.messages), self.session.outside), (1, []))

    def test_cancel_stops_before_the_next_tool(self):
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d})])
        agent = Agent(self.llm, self.session)
        self.assertEqual(agent.ask("go", on_tool=lambda *a, **k: agent.cancel.set()), "")
        self.assertEqual(len(self.server.requests), 1)


if __name__ == "__main__":
    unittest.main()
