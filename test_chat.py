"""Tests for chat.py. Run: python3 -m unittest test_chat

Nothing here reaches orchestra or a model: a throwaway server stands in for orchestra's gateway,
and the files chat.py keeps (chats.json, the agent file) go in a temp folder.
"""
import base64
import hashlib
import json
import tempfile
import re
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import chat

KEY = "test-key"
BASE = "/textbot/symphonies"


class FakeGateway(BaseHTTPRequestHandler):
    """Answers like orchestra's gateway. `seen` is every request; `answers` are the turns' results, in order."""
    seen, answers, missing, unreadable, down, stamps = [], [], set(), set(), False, []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "message" in body:      # every message begins with the time it was sent; the tests compare the rest
            FakeGateway.stamps.append(re.match(r"\[It is [A-Z][a-z]+ \d{4}-\d\d-\d\d \d\d:\d\d\] ", body["message"]).group())
            body["message"] = body["message"][len(FakeGateway.stamps[-1]):]
        FakeGateway.seen.append((self.path, self.headers["Authorization"], body))
        if any(session in self.path for session in FakeGateway.missing) or body.get("continues") in FakeGateway.missing:
            status, result = 404, {"error": "no such session"}
        elif body.get("continues") in FakeGateway.unreadable:
            status, result = 400, {"error": "its history is corrupt"}
        elif FakeGateway.down and self.path.endswith("/sessions"):
            status, result = 502, {"error": "the model didn't answer"}
        elif self.path == BASE:
            status, result = 200, {"name": body["name"], "created": True}
        elif self.path.endswith("/notes"):
            status, result = 200, {"session": "noted"}
        elif self.path.endswith("/photos"):
            status, result = 200, {"id": "e23kgl", "description": "a red apple", "line": "artifact: photo e23kgl: a red apple"}
        else:
            status, result = 200, FakeGateway.answers.pop(0)
        data = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def said(words, session="chat-1", outcome="answered"):
    return {"session": session, "answer": words, "outcome": outcome}


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeGateway.seen, FakeGateway.answers, FakeGateway.missing = [], [], set()
        FakeGateway.unreadable, FakeGateway.down = set(), False
        self.dir = Path(tempfile.mkdtemp())
        for patch in (mock.patch.object(chat, "URL", f"http://127.0.0.1:{self.server.server_address[1]}"),
                      mock.patch.object(chat, "CHATS", self.dir / "chats.json"),
                      mock.patch.object(chat, "AGENT_FILE", self.dir / "agents" / "chat.md")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def paths(self):
        return [path for path, _, _ in FakeGateway.seen]

    def test_the_first_text_starts_a_session_in_the_persons_symphony_and_the_next_continues_it(self):
        FakeGateway.answers = [said("hi carol"), said("still here")]
        self.assertEqual(chat.reply("carol", "hello", KEY, "p1"), "hi carol")
        self.assertEqual(chat.reply("carol", "you there?", KEY, "p1"), "still here")
        self.assertEqual(self.paths(), [BASE, f"{BASE}/carol/sessions", f"{BASE}/carol/sessions/chat-1/turns"])
        opened, started, turned = (body for _, _, body in FakeGateway.seen)
        self.assertEqual((opened["name"], opened["agents"]), ("carol", ["chat"]))
        self.assertEqual(started, {"agent": "chat", "project": str(chat.HERE), "message": "hello"})
        self.assertEqual(turned, {"message": "you there?"})
        self.assertTrue(all(key == f"Bearer {KEY}" for _, key, _ in FakeGateway.seen))
        self.assertEqual(chat.chats(), {"carol": {"session": "chat-1", "prompt": "p1"}})
        self.assertEqual(chat.CHATS.stat().st_mode & 0o777, 0o600)

    def test_a_follow_up_is_a_turn_of_their_chat_and_the_agent_can_leave_it(self):
        FakeGateway.answers = [said("good luck!"), said("how'd the dentist go?"), said("SKIP."), said("SKIP - they said it was cancelled"), said("Skip the gym today?")]
        chat.reply("carol", "dentist tomorrow", KEY, "p1")
        self.assertEqual(chat.follow_up("carol", "ask how the dentist went", KEY, "p1"), "how'd the dentist go?")
        path, _, body = FakeGateway.seen[-1]
        self.assertEqual(path, f"{BASE}/carol/sessions/chat-1/turns")
        self.assertIn("You asked to get back to them now: ask how the dentist went.", body["message"])
        self.assertIsNone(chat.follow_up("carol", "ask how the dentist went", KEY, "p1"))
        self.assertIsNone(chat.follow_up("carol", "ask how the dentist went", KEY, "p1"))     # a reason is never texted to them
        self.assertEqual(chat.follow_up("carol", "the gym", KEY, "p1"), "Skip the gym today?")     # words that only begin like it are

    def test_each_person_has_their_own_session(self):
        FakeGateway.answers = [said("hi carol", "chat-1"), said("hi dave", "chat-2"), said("again", "chat-1")]
        chat.reply("carol", "hello", KEY, "p1")
        chat.reply("dave", "hello", KEY, "p1")
        chat.reply("carol", "again", KEY, "p1")
        self.assertEqual(self.paths()[-1], f"{BASE}/carol/sessions/chat-1/turns")
        self.assertEqual(chat.chats()["dave"]["session"], "chat-2")

    def test_new_instructions_begin_a_session_that_continues_the_old_one(self):
        FakeGateway.answers = [said("one", "chat-1"), said("two", "chat-2"), said("three", "chat-2")]
        chat.reply("carol", "hello", KEY, "p1")
        self.assertEqual(chat.reply("carol", "what did I say?", KEY, "p2"), "two")      # the instructions changed
        path, _, body = FakeGateway.seen[-1]
        self.assertEqual(path, f"{BASE}/carol/sessions")
        self.assertEqual(body, {"agent": "chat", "project": str(chat.HERE), "message": "what did I say?", "continues": "chat-1"})
        self.assertEqual(chat.chats()["carol"], {"session": "chat-2", "prompt": "p2"})
        chat.reply("carol", "and now?", KEY, "p2")                                      # the same instructions: the next turn
        self.assertEqual(self.paths()[-1], f"{BASE}/carol/sessions/chat-2/turns")

    def test_a_chat_orchestra_refuses_to_carry_on_begins_with_nothing(self):
        FakeGateway.answers = [said("one", "chat-1"), said("two", "chat-2")]
        chat.reply("carol", "hello", KEY, "p1")
        FakeGateway.unreadable = {"chat-1"}
        with mock.patch("builtins.print") as printed:
            self.assertEqual(chat.reply("carol", "hello again", KEY, "p2"), "two")     # answered all the same
        self.assertIn("wouldn't carry their chat on (400)", printed.call_args[0][0])
        self.assertNotIn("continues", FakeGateway.seen[-1][2])
        self.assertEqual(chat.chats()["carol"], {"session": "chat-2", "prompt": "p2"})

    def test_while_orchestra_or_the_model_is_down_nothing_is_begun_and_the_next_text_tries_again(self):
        FakeGateway.answers = [said("one", "chat-1"), said("two", "chat-2")]
        chat.reply("carol", "hello", KEY, "p1")
        FakeGateway.down = True
        with self.assertRaises(urllib.error.HTTPError):
            chat.reply("carol", "are you there?", KEY, "p2")
        self.assertEqual(chat.chats()["carol"], {"session": "chat-1", "prompt": "p1"})  # still their old chat
        FakeGateway.down = False
        self.assertEqual(chat.reply("carol", "hello?", KEY, "p2"), "two")
        self.assertEqual(FakeGateway.seen[-1][2]["continues"], "chat-1")

    def test_a_session_orchestra_no_longer_has_is_not_continued(self):
        FakeGateway.answers = [said("one", "chat-1"), said("two", "chat-2"), said("three", "chat-3")]
        chat.reply("carol", "hello", KEY, "p1")
        FakeGateway.missing = {"chat-1"}
        self.assertEqual(chat.reply("carol", "hello", KEY, "p1"), "two")     # its next turn answered 404: begin with nothing
        self.assertNotIn("continues", FakeGateway.seen[-1][2])
        FakeGateway.missing = {"chat-2"}
        self.assertEqual(chat.reply("carol", "hello", KEY, "p2"), "three")   # new instructions, and the old session is gone
        tried, began = FakeGateway.seen[-2:]
        self.assertEqual((tried[2].get("continues"), "continues" in began[2]), ("chat-2", False))
        self.assertEqual(chat.chats()["carol"]["session"], "chat-3")

    def test_orchestra_refusing_for_another_reason_is_an_error(self):
        FakeGateway.answers = [said("one", "chat-1")]
        chat.reply("carol", "hello", KEY, "p1")
        with mock.patch.object(chat, "post", side_effect=urllib.error.HTTPError("u", 400, "Bad Request", {}, None)):
            with self.assertRaises(urllib.error.HTTPError):
                chat.begin("carol", "hello", KEY, "chat-1")

    def test_a_cut_off_or_empty_answer_is_never_returned(self):
        FakeGateway.answers = [said("", outcome="cut_off"), said("   ")]
        with self.assertRaisesRegex(ValueError, "no answer to send \\(cut_off\\)"):
            chat.reply("carol", "hello", KEY, "p1")
        self.assertEqual(chat.chats()["carol"]["session"], "chat-1")           # the session exists, and the next text continues it
        with self.assertRaisesRegex(ValueError, "no answer to send"):
            chat.reply("carol", "hello?", KEY, "p1")
        self.assertEqual(self.paths()[-1], f"{BASE}/carol/sessions/chat-1/turns")

    def test_a_reminder_exchange_is_noted_in_the_chat_with_no_model_call(self):
        chat.saw("carol", "remind me at 9", "Not set yet. #1", KEY)            # no chat yet: nothing to tell
        self.assertEqual(FakeGateway.seen, [])
        FakeGateway.answers = [said("hi")]
        chat.reply("carol", "hello", KEY, "p1")
        chat.saw("carol", "remind me at 9", "Not set yet. #1", KEY)
        path, _, body = FakeGateway.seen[-1]
        self.assertEqual(path, f"{BASE}/carol/sessions/chat-1/notes")
        self.assertEqual(body, {"text": '(They texted: "remind me at 9". The reminder system, not you, answered: "Not set yet. #1")'})
        chat.saw("carol", "remind me to buy this\nartifact: photo e23kgl: a red apple", "Not set yet. #2", KEY)
        self.assertEqual(FakeGateway.seen[-1][2], {"text": '(They texted: "remind me to buy this"\nartifact: photo e23kgl: a red apple\n'
                                                           'The reminder system, not you, answered: "Not set yet. #2")'})     # the photo's line stays whole
        chat.saw("carol", "two lines\nartifact: my own words, not a photo's line", "Listed.", KEY)
        self.assertEqual(FakeGateway.seen[-1][2], {"text": '(They texted: "two lines\nartifact: my own words, not a photo\'s line". '
                                                           'The reminder system, not you, answered: "Listed.")'})          # only a real line is lifted out
        FakeGateway.missing = {"chat-1"}
        chat.saw("carol", "yes", "Set. #1", KEY)                               # orchestra refusing never raises: the reply already went out

    def write_agent(self, instructions="Be kind.\n", settings="model: some-model\ntemperature: 1.0\nmax_steps: 3\ntools:\n  - retrieve_photo\n"):
        chat.AGENT_FILE.parent.mkdir(exist_ok=True)
        chat.AGENT_FILE.write_text(f"---\n{settings}---\n{instructions}")

    def test_the_agent_file_is_read_for_its_model_and_a_fingerprint_of_its_instructions(self):
        self.write_agent()
        first = chat.agent()
        self.assertEqual(first["model"], "some-model")
        self.write_agent("Be kind.")                                   # the same words: the same fingerprint
        self.assertEqual(chat.agent(), first)
        self.write_agent("Be brief.")
        self.assertNotEqual(chat.agent()["prompt"], first["prompt"])

    def test_a_change_of_settings_alone_never_begins_anyones_chat_again(self):
        # The fingerprint before photos (2026-12-18), spelled out: chats that began then must carry on,
        # whatever the file's settings are now.
        before = hashlib.sha256(b"---\nmodel: Qwen3.8-27B-MLX-8bit\ntemperature: null\nmax_steps: 1\nmax_tokens: 4000\n---\nBe kind.\n").hexdigest()[:12]
        self.write_agent()
        self.assertEqual(chat.agent()["prompt"], before)
        self.write_agent(settings='model: "claude:sonnet"\ntemperature: null\nmax_steps: 9\nmax_tokens: 123\n')
        self.assertEqual(chat.agent(), {"model": "claude:sonnet", "prompt": before})

    def test_nothing_writes_the_agent_file(self):
        self.write_agent()
        written, FakeGateway.answers = chat.AGENT_FILE.read_bytes(), [said("hi")]
        chat.reply("carol", "hello", KEY, chat.agent()["prompt"])
        chat.keep_photo("carol", b"\xff\xd8\xffjpeg", KEY)
        chat.saw("carol", "yes", "Set. #1", KEY)
        self.assertEqual(chat.AGENT_FILE.read_bytes(), written)
        self.assertFalse(hasattr(chat, "write_agent"))

    def test_a_missing_or_broken_agent_file_is_an_error_that_says_why(self):
        with self.assertRaises(OSError):
            chat.agent()                                               # no file at all
        chat.AGENT_FILE.parent.mkdir()
        chat.AGENT_FILE.write_text("Be kind.\n")
        with self.assertRaisesRegex(ValueError, "starts with a '---' line"):
            chat.agent()
        self.write_agent(settings="temperature: 1.0\n")
        with self.assertRaisesRegex(ValueError, "name no model"):
            chat.agent()

    def test_the_example_in_the_repo_is_a_whole_agent(self):
        example = Path(chat.__file__).resolve().parent / "chat.example.md"
        self.assertEqual(chat.agent(example)["model"], "Qwen4-35B-A3B-MLX-8bit")
        text = example.read_text()
        for setting in ("temperature: 1.0\n", "max_steps: 8\n", "max_tokens: 4000\n", "tools:\n  - send_text\n  - retrieve_photo\n  - add_bullet\n  - edit_bullet\n  - forget_bullet\n"):
            self.assertIn(setting, text)
        self.assertIn("You cannot set reminders", text)                # what is particular to this agent is in its own file
        self.assertNotIn("artifact:", text)                            # what a photo's line means is orchestra's to say: it tells
                                                                       # every agent that lists retrieve_photo

    def test_a_photo_is_handed_to_orchestra_for_the_persons_symphony_and_its_line_comes_back(self):
        self.write_agent()
        self.assertEqual(chat.keep_photo("carol", b"\xff\xd8\xffjpeg", KEY), "artifact: photo e23kgl: a red apple")
        (opened, _, made), (path, key, body) = FakeGateway.seen
        self.assertEqual((opened, made["name"], made["agents"]), (BASE, "carol", ["chat"]))     # their symphony is there first
        self.assertEqual((path, key), (f"{BASE}/carol/photos", f"Bearer {KEY}"))
        self.assertEqual(body, {"image": base64.b64encode(b"\xff\xd8\xffjpeg").decode(), "model": "some-model"})     # the model the agent's file names


if __name__ == "__main__":
    unittest.main()
