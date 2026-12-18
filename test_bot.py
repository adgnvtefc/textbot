"""Tests for bot.py's first look for subroutiner. Run: python3 -m unittest test_bot

Nothing here touches Messages, the model, catseye or the real subroutiner: each test gets a
fake send, a fake chat (chat.py's own tests cover orchestra) and a throwaway server standing in for subroutiner.
"""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import tempfile
from pathlib import Path

import bot
import chat
import imessage
import notes

TOKEN = "test-token"
KEYS = {"api_key": "test-key", "subroutiner": TOKEN, "prompt": "p1"}
MESSAGE = (41, "+15550001", "remind me at 9 to stretch")


class FakeSubroutiner(BaseHTTPRequestHandler):
    seen, answer = [], (200, {"reply": None})

    def do_POST(self):
        FakeSubroutiner.seen.append((self.path, self.headers["Authorization"],
                                     json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        status, body = FakeSubroutiner.answer
        data = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class BotTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSubroutiner)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeSubroutiner.seen, FakeSubroutiner.answer = [], (200, {"reply": None})
        self.sent, self.reported, self.asked, self.noted = [], [], [], []
        url = f"http://127.0.0.1:{self.server.server_address[1]}/message"

        def model(name, text, key, prompt):
            self.asked.append((name, text, key, prompt))
            return "the model's answer"

        for patch in (mock.patch.object(notes, "FILE", Path(tempfile.mkdtemp()) / "notes.jsonl"),     # never the real notes
                      mock.patch.object(bot.offer, "__defaults__", (url,)),      # offer()'s url: the fake, not the real subroutiner
                      mock.patch.object(imessage, "send", lambda handle, text: self.sent.append((handle, text))),
                      mock.patch.object(bot, "report", lambda name, data: self.reported.append((name, data["ok"]))),
                      mock.patch.object(chat, "saw", lambda name, text, said, key: self.noted.append((name, text, said))),
                      mock.patch.object(chat, "reply", model)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_a_text_subroutiner_takes_gets_its_reply_and_the_model_is_never_asked(self):
        FakeSubroutiner.answer = (200, {"reply": 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.'})
        bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.')])
        self.assertEqual(self.asked, [])
        self.assertEqual(self.reported, [("reply", True)])
        self.assertEqual(self.noted, [("carol", MESSAGE[2], 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.')])     # their chat is told it happened
        # subroutiner is told the name and the text, never the number
        self.assertEqual(FakeSubroutiner.seen, [("/message", f"Bearer {TOKEN}", {"from": "carol", "text": MESSAGE[2], "recent": []})])

    def test_each_answer_leaves_a_note_and_the_next_text_carries_the_latest_notes(self):
        FakeSubroutiner.answer = (200, {"reply": "Not set yet. #3: ...", "note": {"category": "proposed", "reminder": 3, "session": "s-3", "words": "dropped"}})
        bot.answer(MESSAGE, "carol", KEYS)
        FakeSubroutiner.answer = (200, {"reply": None, "note": {"category": "chat"}})
        bot.answer((42, "+15550001", "yes"), "carol", KEYS)
        bot.answer((43, "+15550002", "hi"), "dave", KEYS)
        kept = [{key: note[key] for key in note if key != "at"} for note in notes.recent("carol")]
        self.assertEqual(kept, [{"who": "carol", "rowid": 41, "category": "proposed", "reminder": 3, "session": "s-3"},     # no words, nothing extra
                                {"who": "carol", "rowid": 42, "category": "chat"}])                                  # the model's own answer
        self.assertEqual([n["category"] for n in FakeSubroutiner.seen[1][2]["recent"]], ["proposed"])     # "yes" arrived with the note on the draft
        self.assertEqual(FakeSubroutiner.seen[2][2]["recent"], [])                                        # and nobody gets another person's notes
        self.assertEqual(notes.FILE.stat().st_mode & 0o777, 0o600)

    def test_a_text_subroutiner_does_not_take_is_the_next_turn_of_the_persons_chat(self):
        bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])
        self.assertEqual(self.asked, [("carol", MESSAGE[2], "test-key", "p1")])     # the name, never the number
        self.assertEqual(self.noted, [])

    def test_the_model_is_told_it_cannot_set_reminders_only_while_subroutiner_is_on(self):
        self.assertEqual(bot.instructions(TOKEN), bot.SYSTEM_PROMPT + bot.NO_REMINDERS)
        self.assertEqual(bot.instructions(""), bot.SYSTEM_PROMPT)

    def test_when_the_chat_has_no_answer_nothing_is_sent(self):
        def cut_off(name, text, key, prompt):
            raise ValueError("the model gave no answer to send (cut_off)")

        with mock.patch.object(chat, "reply", cut_off), self.assertRaises(ValueError):
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual((self.sent, self.reported), ([], [("reply", False)]))

    def test_the_model_answers_whenever_subroutiner_cannot(self):
        for answer in ((500, {"error": "broken"}), (401, {"error": "bad token"}), (200, b"not json"),
                       (200, {"reply": "   "}), (200, {"reply": ["not", "text"]}), (200, ["a list"])):
            FakeSubroutiner.answer = answer
            self.assertEqual(bot.offer("carol", "hi", TOKEN), (None, None), answer)
        with mock.patch.object(bot.offer, "__defaults__", ("http://127.0.0.1:9/message",)):   # nothing listens there: subroutiner is off
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_with_no_token_nothing_is_offered(self):
        bot.answer(MESSAGE, "carol", dict(KEYS, subroutiner=""))
        self.assertEqual(FakeSubroutiner.seen, [])
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_a_failed_send_of_subroutiners_reply_is_reported_like_any_other(self):
        FakeSubroutiner.answer = (200, {"reply": "Set #1."})

        def broken(handle, text):
            raise TimeoutError("Messages isn't answering")

        with mock.patch.object(imessage, "send", broken), self.assertRaises(TimeoutError):
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.reported, [("reply", False)])


def body(text, marker=b""):
    """An attributedBody blob holding `text`, the way Messages stores it."""
    data = text.encode()
    width = {b"": 0, b"\x81": 2, b"\x82": 4}[marker]
    length = marker + len(data).to_bytes(width, "little") if marker else bytes([len(data)])
    return b"\x04\x0bstreamtyped" + b"NSString" + b"\x01\x94\x84\x01+" + length + data + b"\x86\x84"


class DecodeTest(unittest.TestCase):
    def test_text_of_any_length_is_read_out_of_a_message_body(self):
        self.assertEqual(imessage.decode_body(body("hello")), "hello")
        self.assertEqual(imessage.decode_body(body("x" * 300, b"\x81")), "x" * 300)
        self.assertEqual(imessage.decode_body(body("y" * 70000, b"\x82")), "y" * 70000)
        self.assertIsNone(imessage.decode_body(b"no string in here"))
        self.assertIsNone(imessage.decode_body(None))


if __name__ == "__main__":
    unittest.main()
