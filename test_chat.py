"""Tests for chat.py. Run: python3 -m unittest test_chat

Nothing here reaches orchestra or a model: a throwaway server stands in for orchestra's gateway,
and the files chat.py keeps (chats.json, the agent file) go in a temp folder.
"""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import chat

KEY = "test-key"
BASE = "/subroutiner/symphonies"


class FakeGateway(BaseHTTPRequestHandler):
    """Answers like orchestra's gateway. `seen` is every request; `answers` are the turns' results, in order."""
    seen, answers, missing = [], [], set()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.seen.append((self.path, self.headers["Authorization"], body))
        if any(session in self.path for session in FakeGateway.missing):
            status, result = 404, {"error": "no such session"}
        elif self.path == BASE:
            status, result = 200, {"name": body["name"], "created": True}
        elif self.path.endswith("/notes"):
            status, result = 200, {"session": "noted"}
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

    def test_each_person_has_their_own_session(self):
        FakeGateway.answers = [said("hi carol", "chat-1"), said("hi dave", "chat-2"), said("again", "chat-1")]
        chat.reply("carol", "hello", KEY, "p1")
        chat.reply("dave", "hello", KEY, "p1")
        chat.reply("carol", "again", KEY, "p1")
        self.assertEqual(self.paths()[-1], f"{BASE}/carol/sessions/chat-1/turns")
        self.assertEqual(chat.chats()["dave"]["session"], "chat-2")

    def test_new_instructions_or_a_session_orchestra_no_longer_has_begin_a_fresh_session(self):
        FakeGateway.answers = [said("one", "chat-1"), said("two", "chat-2"), said("three", "chat-3")]
        chat.reply("carol", "hello", KEY, "p1")
        chat.reply("carol", "hello", KEY, "p2")                    # the instructions changed
        self.assertEqual(chat.chats()["carol"], {"session": "chat-2", "prompt": "p2"})
        FakeGateway.missing = {"chat-2"}
        self.assertEqual(chat.reply("carol", "hello", KEY, "p2"), "three")     # orchestra answered 404 for chat-2
        self.assertEqual(chat.chats()["carol"]["session"], "chat-3")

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
        FakeGateway.missing = {"chat-1"}
        chat.saw("carol", "yes", "Set. #1", KEY)                               # orchestra refusing never raises: the reply already went out

    def test_the_agent_file_holds_the_settings_and_the_instructions_and_its_fingerprint_follows_them(self):
        first = chat.write_agent("Be kind.\n")
        text = chat.AGENT_FILE.read_text()
        self.assertTrue(text.startswith("---\nmodel: "))
        self.assertTrue(text.endswith("---\nBe kind.\n"))
        self.assertIn(f"max_tokens: {chat.MAX_TOKENS}\n", text)
        self.assertEqual(chat.AGENT_FILE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(chat.write_agent("Be kind.\n"), first)
        self.assertNotEqual(chat.write_agent("Be brief."), first)


if __name__ == "__main__":
    unittest.main()
