"""Voice: sentence splitting, recording, barge-in and the loop, against
stand-in audio parts (no audio devices or models needed)."""

import tempfile
import threading
import time
import unittest
from pathlib import Path

from support import FakeServer, make_cfg, make_session, text

from computer_agent import tools  # noqa: F401
from computer_agent.agent import Agent
from computer_agent.llm import LLM
from computer_agent.voice import activity, loop
from computer_agent.voice.models import WakeWord
from computer_agent.voice.speaker import Speaker


class Wake(unittest.TestCase):
    def test_names_and_phrases(self):
        w = WakeWord({"wake_word": "~/x/computer_v2.onnx"})
        self.assertEqual((w.custom, w.phrase, w.model), (True, "computer", str(Path.home() / "x/computer_v2.onnx")))
        w = WakeWord({"wake_word": "hey_jarvis", "wake_phrase": ""})
        self.assertEqual((w.custom, w.phrase), (False, "hey jarvis"))
        with self.assertRaises(RuntimeError):
            WakeWord({"wake_word": "~/x/model.tflite"})


class Speech(unittest.TestCase):
    def speaker(self):
        said = []

        def play(samples, rate, cancelled):
            said.append(samples)

        return Speaker(lambda t: (t, 24000), play, lambda: None), said

    def test_sentences_are_spoken_as_they_complete(self):
        sp, said = self.speaker()
        for piece in ("The theme is ", "**Nord**. Battery ", "is at 80%", " and charging"):
            sp.feed(piece)
        sp.wait()
        self.assertEqual(said, ["The theme is Nord."])
        sp.flush()
        sp.wait()
        self.assertEqual(said[1], "Battery is at 80% and charging")

    def test_markup_and_empty_pieces_are_dropped(self):
        sp, said = self.speaker()
        sp.say("--- ``` [link](http://x) ok")
        sp.say("[14:41] It is 14:41.")
        self.assertEqual(said, ["link ok", "It is 14:41."])


class End(Exception):
    pass


class FakeFeed:
    """Frames are "speech" | "quiet" | "wake" tags, a few ms apart. When the
    script runs out: None (a timeout), or End to stop the loop."""

    def __init__(self, script, end=False):
        self.script, self.end = list(script), end

    def get(self, timeout=0.2):
        if self.script:
            time.sleep(0.002)
            return self.script.pop(0)
        if self.end:
            raise End
        return None

    def flush(self):
        pass


def parts(script, heard, spoken):
    sp = Speaker(lambda t: (t, 24000), lambda s, r, c: spoken.append(s), lambda: None)
    return loop.Parts(
        feed=FakeFeed(script), wake=lambda f: 1.0 if f == "wake" else 0.0, wake_reset=lambda: None,
        speech=lambda f: 0.9 if f == "speech" else 0.0, speech_reset=lambda: None,
        transcribe=lambda frames: heard.pop(0), speaker=sp, beep=lambda *a, **k: None,
        concat=lambda frames: frames)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)

    def cfg(self, **over):
        voice = {"silence_ms": 240, "max_record_s": 5, "follow_up_s": 1, "wake_frames": 1}
        return make_cfg(self.home, voice=voice, **over)


class Recording(Base):
    def test_starts_on_speech_keeps_lead_in_ends_on_quiet(self):
        got = []
        p = parts(["quiet"] * 4 + ["quiet", "speech", "speech", "quiet", "quiet", "quiet", "quiet"],
                  ["turn it up"], [])
        p.transcribe = lambda frames: got.append(frames) or "turn it up"
        v = loop.Voice(self.cfg(), p, "computer")
        self.assertEqual(v.listen(), "turn it up")
        frames = got[0]
        self.assertEqual(frames[:3], ["quiet", "quiet", "speech"])     # lead-in kept: the first word is not clipped
        self.assertEqual(frames[-3:], ["quiet", "quiet", "quiet"])

    def test_no_speech_gives_up(self):
        p = parts(["quiet"] * 200, [], [])
        self.assertEqual(loop.Voice(self.cfg(), p, "computer").listen(start_timeout=1.0), "")


class Barge(Base):
    def test_lower_barge_threshold_and_ptt(self):
        p = parts(["quiet", "wake"], [], [])
        p.wake = lambda f: 0.3 if f == "wake" else 0.0
        v = loop.Voice(self.cfg(), p, "computer")
        self.assertFalse(v.watch(lambda: bool(p.feed.script)))          # 0.3 < threshold 0.5
        p.feed.script = ["quiet", "wake"]
        v.v["barge_threshold"] = 0.25
        self.assertTrue(v.watch(lambda: True))
        threading.Timer(0.1, v.ptt.set).start()                          # push-to-talk while it speaks
        self.assertTrue(v.watch(lambda: True))

    def test_only_the_wake_word(self):
        self.assertTrue(loop._only("Computer.", "computer"))
        self.assertTrue(loop._only("hey jarvis", "hey jarvis"))
        self.assertFalse(loop._only("computer what time is it", "computer"))
        self.assertFalse(loop._only("", "computer"))


class Waiting(Base):
    def wait(self, script, frames=1, busy=lambda: ("", "")):
        p = parts(script, [], [])
        p.feed.end = True
        p.activity = busy
        v = loop.Voice(self.cfg(), p, "computer")
        v.v["wake_frames"] = frames
        return v

    def test_the_score_must_hold(self):
        with self.assertRaises(End):
            self.wait(["wake", "wake", "quiet", "wake", "wake", "quiet"], frames=3).wait_wake()
        self.assertEqual(self.wait(["wake"] * 3, frames=3).wait_wake(), "1.00")

    def test_wake_word_is_off_while_audio_plays_but_not_push_to_talk(self):
        with self.assertRaises(End):
            self.wait(["wake"] * 5, busy=lambda: ("audio", "Zen")).wait_wake()
        v = self.wait(["wake"] * 200, busy=lambda: ("call", "Zen"))
        threading.Timer(0.05, v.ptt.set).start()
        self.assertEqual(v.wait_wake(), "push-to-talk")

    def test_wake_word_does_not_interrupt_while_audio_plays(self):
        v = self.wait(["wake"] * 5, busy=lambda: ("audio", "Zen"))
        self.assertFalse(v.watch(lambda: bool(v.p.feed.script)))


class Busy(unittest.TestCase):
    """Stream properties as PipeWire's pactl reports them."""

    def reason(self, playing=(), recording=()):
        clients = [{"index": 7, "properties": {"application.process.id": "42"}},
                   {"index": 8, "properties": {"application.process.id": "43"}}]
        return activity.reason(list(playing), list(recording), clients, 42, ["easyeffects"])

    def stream(self, name, corked=False, client="8", **props):
        return {"corked": corked, "mute": False, "client": client, "properties": {"application.name": name, **props}}

    def test_what_counts(self):
        s = self.stream
        self.assertEqual(self.reason([s("Zen")]), ("audio", "Zen"))
        self.assertEqual(self.reason([s("Zen")], [s("Discord")]), ("call", "Discord"))
        self.assertEqual(self.reason([s("Zen", corked=True), s("ALSA [python]", client="7"), s("EasyEffects"),
                                      s("Music", client="n/a", **{"node.link-group": "loopback-1"})],
                                     [s("ALSA [python]", client="7"), s("cava", **{"stream.capture.sink": "true"})]),
                         ("", ""))


class Loop(Base):
    def setUp(self):
        super().setUp()
        self.server = FakeServer()
        self.addCleanup(self.server.close)

    def run_loop(self, script, heard, replies):
        cfg = self.cfg(llm={"url": self.server.url})
        self.server.replies = list(replies)
        session = make_session(cfg)
        spoken = []
        voice = loop.Voice(cfg, parts(script, heard, spoken), "computer")
        agent = Agent(LLM(cfg), session)
        log = session.log
        return cfg, voice, agent, log, spoken

    def test_wake_request_reply_spoken(self):
        req = ["quiet"] * 4 + ["speech", "speech", "quiet", "quiet", "quiet", "quiet"]
        cfg, voice, agent, log, spoken = self.run_loop(["wake"] + req, ["how late is it"],
                                                       [text("It is noon. Have a nice day.")])
        loop.run(cfg, voice, agent, log, once=True)
        voice.p.speaker.wait()
        self.assertEqual(spoken, ["It is noon.", "Have a nice day."])
        self.assertIn("how late is it", self.server.requests[0]["messages"][-1]["content"])

    def talk(self, replies, heard, script):
        """Runs until the frames run out; returns requests and history sizes at each reset."""
        cfg, voice, agent, log, spoken = self.run_loop(script, heard, [text(r) for r in replies])
        voice.p.feed.end = True
        agent.llm.load = lambda: None
        resets, real = [], agent.reset
        agent.reset = lambda: (resets.append(len(agent.messages)), real())
        with self.assertRaises(End):
            loop.run(cfg, voice, agent, log)
        self.assertEqual(len(agent.messages), 1)                       # nothing is remembered
        return len(self.server.requests), resets

    REQUEST = ["quiet"] * 4 + ["speech", "speech", "quiet", "quiet", "quiet", "quiet"]

    def test_a_statement_ends_the_conversation(self):
        n, resets = self.talk(["Done."], ["do it", "room talk"], ["wake"] + self.REQUEST * 3)
        self.assertEqual((n, resets), (1, [3]))

    def test_a_question_gets_an_answer_but_not_forever(self):
        n, _ = self.talk(["Which one?"] * 9, ["open it", *["room talk"] * 9], ["wake"] + self.REQUEST * 9)
        self.assertEqual(n, 1 + loop.FOLLOW_UPS)

    def test_no_answer_to_a_question_ends_the_conversation(self):
        n, resets = self.talk(["Which one?"], ["open it"], ["wake"] + self.REQUEST + ["quiet"] * 300)
        self.assertEqual((n, resets), (1, [3]))

    def test_disregard(self):
        n, _ = self.talk([], ["Disregard."], ["wake"] + self.REQUEST)
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()
