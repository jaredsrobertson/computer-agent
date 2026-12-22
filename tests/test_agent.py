"""Model client and agent loop against a scripted server."""

import tempfile
import unittest
from pathlib import Path

from support import FakeServer, call, make_cfg, make_session, text

from computer_agent import tools  # noqa: F401
from computer_agent.agent import NO_ANSWER, SELF_CHECK, TOO_MANY, Agent, fit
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

    def test_sampling_params_are_sent(self):
        self.start([text("ok")], llm={"params": {"temperature": 0.7, "top_k": 20, "model": "not-this"}})
        self.llm.chat([])
        body = self.server.requests[0]
        self.assertEqual((body["temperature"], body["top_k"], body["model"]), (0.7, 20, "m-a"))

    def test_thinking_can_be_left_on(self):
        self.start([text("ok")], llm={"think": True})
        self.llm.chat([])
        self.assertNotIn("chat_template_kwargs", self.server.requests[0])

    def test_models_running_and_context(self):
        self.start([])
        self.assertEqual(self.llm.models(), ["m-a", "m-b"])
        self.assertEqual(self.llm.running(), ["m-a"])
        self.assertEqual(self.llm.n_ctx("m-a"), 8192)          # from /upstream/m-a/props
        self.assertEqual(self.llm.n_ctx("m-b"), 16384)         # no answer: [llm].context
        self.assertEqual(self.llm.n_ctx("m-a"), 8192)
        asked = [p for p in self.server.paths if "props" in p]
        self.assertEqual(asked, ["/upstream/m-a/props", "/upstream/m-b/props", "/props"])  # once per model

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


class Context(unittest.TestCase):
    def messages(self):
        big = "x" * 6000
        m = [{"role": "system", "content": "s"}]
        for i in range(4):
            m += [{"role": "user", "content": f"ask {i}"},
                  {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]},
                  {"role": "tool", "tool_call_id": f"c{i}", "content": big},
                  {"role": "assistant", "content": f"answer {i}"}]
        return m + [{"role": "user", "content": "now"}]

    def test_nothing_changes_when_it_fits(self):
        m = self.messages()
        self.assertEqual(fit(m, [], 16384), 0)
        self.assertEqual(len(m), 18)

    def test_old_tool_results_are_cut_first(self):
        m = self.messages()
        self.assertGreater(fit(m, [], 6000), 0)                    # 4,500 tokens usable = 13,500 chars
        self.assertEqual(len(m), 18)                               # no message dropped
        self.assertIn("cut to save context", m[3]["content"])
        self.assertEqual((m[0]["content"], m[-1]["content"]), ("s", "now"))

    def test_then_old_exchanges_go_and_the_request_stays(self):
        m = self.messages()
        fit(m, [], 400)
        self.assertEqual([x["role"] for x in m[:2]], ["system", "user"])
        self.assertEqual(m[-1]["content"], "now")
        self.assertLess(len(m), 18)
        tiny = [{"role": "system", "content": "s"}, {"role": "user", "content": "y" * 9000}]
        fit(tiny, [], 400)                                         # cannot fit: left alone, no loop
        self.assertEqual(len(tiny), 2)

    def test_a_self_check_line_never_pushes_out_the_request(self):
        request = {"role": "user", "content": "[10:00] the real request"}
        m = [{"role": "system", "content": "s"}, request,
             {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]},
             {"role": "tool", "tool_call_id": "a", "content": "y" * 3000},
             {"role": "assistant", "content": "done"}, {"role": "user", "content": SELF_CHECK}]
        fit(m, [], 300, request)
        self.assertIs(m[1], request)
        self.assertEqual(m[-1]["content"], SELF_CHECK)

    def test_measured_token_ratio_sets_the_budget(self):
        m = self.messages()
        self.assertEqual(fit(m, [], 6000, chars_per_token=6.0), 0)  # 27,000 chars usable: fits as it is


class Evals(unittest.TestCase):
    def test_judge(self):
        from computer_agent.evals import judge
        case = {"tool": "desktop", "args": {"action": "volume", "value": ["30", "30%"]}}
        self.assertEqual(judge(case, "desktop", {"action": "Volume ", "value": 30}), "")
        self.assertEqual(judge(case, "desktop", {"action": "volume", "value": "40"}), "value='40'")
        self.assertEqual(judge(case, "music", {}), "called music")
        self.assertEqual(judge(case, None, None), "no tool call")
        self.assertEqual(judge({"tool": ["a", "b"]}, "b", {"x": 1}), "")
        self.assertEqual(judge({"tool": "s", "args": {"path": ["~/x", ""]}}, "s", {"text": "t"}), "")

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
        self.assertEqual(second[-1], {"role": "tool", "tool_call_id": "c0",
                                      "content": f"[{f}: 1 lines in total; showing 1-1]\n    1\tcolor = red"})
        self.assertEqual(second[-2]["tool_calls"][0]["function"]["name"], "read_file")
        names = [t["function"]["name"] for t in self.server.requests[0]["tools"]]
        self.assertIn("run_command", names)
        self.assertNotIn("t_off", names)
        system = second[0]["content"]
        self.assertIn("read_file before editing", system)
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

    def test_two_tool_calls_get_one_self_check_and_one_answer(self):
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d}), call("list_dir", {"path": d}),
                    text("first answer"), text("checked answer")])
        said = []
        reply = Agent(self.llm, self.session).ask("list it twice", on_text=said.append)
        self.assertEqual((reply, "".join(said)), ("checked answer", "checked answer"))     # nothing said twice
        self.assertIn("Self-check", self.server.requests[3]["messages"][-1]["content"])

    def test_one_tool_call_streams_without_self_check(self):
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d}), text("only answer")])
        said = []
        agent = Agent(self.llm, self.session)
        agent.ask("what is the difference between nord and gruvbox, and why", on_text=said.append)
        self.assertEqual(("".join(said), len(self.server.requests)), ("only answer", 2))

    def test_request_carries_the_time_and_the_prompt_stays_the_same(self):
        self.start([text("a"), text("b")])
        agent = Agent(self.llm, self.session)
        agent.ask("one")
        agent.ask("two")
        first, second = (r["messages"] for r in self.server.requests)
        self.assertRegex(first[-1]["content"], r"^\[\d\d:\d\d\] one$")
        self.assertEqual(first[0], second[0])                       # identical system prompt: reusable
        self.assertRegex(first[0]["content"], r"Today is \w+ \d{4}-\d\d-\d\d\.$")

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

    def test_cancel_while_a_call_is_written_leaves_no_call_behind(self):
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d}), text("next answer")])
        agent = Agent(self.llm, self.session)
        chat = self.llm.chat

        def cancelled_mid_stream(*a, **k):
            reply = chat(*a, **k)
            agent.cancel.set()
            return reply
        self.llm.chat = cancelled_mid_stream
        self.assertEqual(agent.ask("list it"), "")
        self.assertEqual([m["role"] for m in agent.messages], ["system", "user"])
        self.llm.chat = chat
        self.assertEqual(agent.ask("again"), "next answer")
        self.assertFalse(any(m.get("tool_calls") for m in self.server.requests[1]["messages"]))

    def test_context_comes_from_the_server_and_tokens_from_its_count(self):
        self.start([text("a"), text("b")])
        self.server.prompt_tokens = 100
        agent = Agent(self.llm, self.session)
        agent.ask("hi")
        self.assertIn("/upstream/m-a/props", self.server.paths)
        self.assertEqual(self.llm.n_ctx(), 8192)
        self.assertEqual(agent.chars_per_token, 6.0)               # big prompt / 100 tokens: capped
        self.assertEqual(self.server.requests[0]["stream_options"], {"include_usage": True})

    def test_cancel_stops_before_the_next_tool(self):
        d = str(self.home / "cfgdir")
        self.start([call("list_dir", {"path": d})])
        agent = Agent(self.llm, self.session)
        self.assertEqual(agent.ask("go", on_tool=lambda *a, **k: agent.cancel.set()), "")
        self.assertEqual(len(self.server.requests), 1)


if __name__ == "__main__":
    unittest.main()
