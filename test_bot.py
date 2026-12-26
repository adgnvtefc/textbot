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
import photos

TOKEN = "test-token"
KEYS = {"api_key": "test-key", "subroutiner": TOKEN, "prompt": "p1"}
MESSAGE = (41, "+15550001", "remind me at 9 to stretch", [])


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


class Fakes:
    """What every test here starts with: a fake subroutiner, send, chat and catseye, and throwaway notes."""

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


class BotTest(Fakes, unittest.TestCase):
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
        bot.answer((42, "+15550001", "yes", []), "carol", KEYS)
        bot.answer((43, "+15550002", "hi", []), "dave", KEYS)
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


class PhotosTest(Fakes, unittest.TestCase):
    """A photo sent with a text: orchestra keeps it, and its line goes under the person's words."""

    def setUp(self):
        super().setUp()
        self.kept = []

        def keep(name, jpeg, key):
            self.kept.append((name, jpeg, key))
            return f"artifact: photo abc{len(self.kept):03}: a made-up photo"

        for patch in (mock.patch.object(photos, "jpeg", lambda path: b"jpeg of " + path.encode()),
                      mock.patch.object(chat, "keep_photo", keep)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_photos_line_goes_under_the_words_to_subroutiner_and_then_to_the_chat(self):
        bot.answer((50, "+15550001", "what is this?", ["~/a/IMG_1.HEIC"]), "carol", KEYS)
        text = "what is this?\nartifact: photo abc001: a made-up photo"
        self.assertEqual(self.kept, [("carol", b"jpeg of ~/a/IMG_1.HEIC", "test-key")])     # kept under the name, with the gateway's key
        self.assertEqual(FakeSubroutiner.seen[0][2]["text"], text)
        self.assertEqual(self.asked, [("carol", text, "test-key", "p1")])
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_a_reminder_made_from_a_photo_is_noted_in_the_chat_with_its_line(self):
        FakeSubroutiner.answer = (200, {"reply": "Not set yet. #2: ..."})
        bot.answer((51, "+15550001", "remind me to buy this at 9", ["~/a/IMG_2.HEIC"]), "carol", KEYS)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.noted, [("carol", "remind me to buy this at 9\nartifact: photo abc001: a made-up photo", "Not set yet. #2: ...")])

    def test_a_photo_with_no_words_still_gets_an_answer(self):
        bot.answer((52, "+15550001", None, ["~/a/IMG_3.HEIC"]), "carol", KEYS)
        self.assertEqual(self.asked[0][1], f"{bot.NO_WORDS}\nartifact: photo abc001: a made-up photo")
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_several_photos_each_get_a_line_in_order_and_only_the_first_four_are_looked_at(self):
        bot.answer((53, "+15550001", "compare", [f"~/a/{n}.jpg" for n in range(6)]), "carol", KEYS)
        lines = self.asked[0][1].splitlines()
        self.assertEqual(lines[:5], ["compare"] + [f"artifact: photo abc00{n}: a made-up photo" for n in range(1, 5)])
        self.assertEqual(lines[5], "(And 2 more that weren't looked at: 4 photos at a time is the most.)")
        self.assertEqual([jpeg for _, jpeg, _ in self.kept], [f"jpeg of ~/a/{n}.jpg".encode() for n in range(4)])

    def test_a_photo_that_cant_be_opened_or_kept_becomes_a_line_saying_so(self):
        def broken(path):
            raise FileNotFoundError("the photo's file never arrived")

        with mock.patch.object(photos, "jpeg", broken):
            bot.answer((54, "+15550001", "look", ["~/a/gone.heic"]), "carol", KEYS)
        self.assertEqual(self.asked[0][1], f"look\n{bot.UNREADABLE}")
        with mock.patch.object(chat, "keep_photo", mock.Mock(side_effect=OSError("orchestra is down"))):
            bot.answer((55, "+15550001", None, ["~/a/ok.heic"]), "carol", KEYS)
        self.assertEqual(self.asked[1][1], f"{bot.NO_WORDS}\n{bot.UNREADABLE}")
        self.assertEqual(len(self.sent), 2)

    def test_each_slow_step_of_an_answer_tells_health_the_bot_is_alive(self):
        beats = []
        with mock.patch.object(bot, "alive", lambda: beats.append(len(self.kept))):
            bot.answer((56, "+15550001", "two", ["~/a/1.jpg", "~/a/2.jpg"]), "carol", KEYS)
        self.assertEqual(beats, [1, 2, 2])      # after each photo, and after subroutiner's look

    def test_a_text_with_no_photo_is_passed_on_as_it_was(self):
        self.assertEqual(bot.with_photos("carol", "hello", [], "test-key"), "hello")
        self.assertEqual(self.kept, [])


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
