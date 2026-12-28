"""Tests for bot.py's first look for subroutiner. Run: python3 -m unittest test_bot

Nothing here touches Messages, the model, catseye or the real subroutiner: each test gets a
fake send, a fake chat (chat.py's own tests cover orchestra) and a throwaway server standing in for subroutiner.
"""
import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import bot
import chat
import imessage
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
    """What every test here starts with: a fake subroutiner, send, chat and catseye."""

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSubroutiner)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeSubroutiner.seen, FakeSubroutiner.answer = [], (200, {"reply": None})
        self.sent, self.reported, self.asked, self.noted = [], [], [], []
        url = f"http://127.0.0.1:{self.server.server_address[1]}/message"

        def model(name, text, key, prompt):
            self.asked.append((name, text, key, prompt))
            return "the model's answer"

        for patch in (mock.patch.object(bot.offer, "__defaults__", (url,)),      # offer()'s url: the fake, not the real subroutiner
                      mock.patch.object(bot.went_out, "__defaults__", (url,)),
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
        FakeSubroutiner.answer = (200, {"reply": 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.', "said": "r1"})
        bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.')])
        self.assertEqual(self.asked, [])
        self.assertEqual(self.reported, [("reply", True)])
        self.assertEqual(self.noted, [("carol", MESSAGE[2], 'Set #1: "stretch", on Mon Dec 14 at 9:00 PM.')])     # their chat is told it happened
        # subroutiner is told the name and the text, never the number, and then that its reply went out. Nothing else.
        self.assertEqual(FakeSubroutiner.seen, [("/message", f"Bearer {TOKEN}", {"from": "carol", "text": MESSAGE[2]}),
                                                ("/sent", f"Bearer {TOKEN}", {"said": "r1"})])

    def test_a_text_subroutiner_does_not_take_is_the_next_turn_of_the_persons_chat(self):
        bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])
        self.assertEqual(self.asked, [("carol", MESSAGE[2], "test-key", "p1")])     # the name, never the number
        self.assertEqual(self.noted, [])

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
            self.assertEqual(bot.offer("carol", "hi", [], TOKEN), (None, None), answer)
        with mock.patch.object(bot.offer, "__defaults__", ("http://127.0.0.1:9/message",)):   # nothing listens there: subroutiner is off
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_with_no_token_nothing_is_offered(self):
        bot.answer(MESSAGE, "carol", dict(KEYS, subroutiner=""))
        self.assertEqual(FakeSubroutiner.seen, [])
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_a_failed_send_of_subroutiners_reply_is_reported_like_any_other(self):
        FakeSubroutiner.answer = (200, {"reply": "Not set yet. #1 ...", "said": "r1"})

        def broken(handle, text):
            raise TimeoutError("Messages isn't answering")

        with mock.patch.object(imessage, "send", broken), self.assertRaises(TimeoutError):
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual(self.reported, [("reply", False)])
        self.assertEqual([path for path, _, _ in FakeSubroutiner.seen], ["/message"])      # subroutiner is never told a reply went out that didn't

    def test_the_reply_still_goes_out_when_subroutiner_cannot_be_told_it_did(self):
        FakeSubroutiner.answer = (200, {"reply": "Set #1.", "said": "r1"})
        with mock.patch.object(bot.went_out, "__defaults__", ("http://127.0.0.1:9/message",)):      # nothing listens there
            bot.answer(MESSAGE, "carol", KEYS)
        self.assertEqual((self.sent, self.reported), ([("+15550001", "Set #1.")], [("reply", True)]))


class FollowUpsTest(Fakes, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.written = "how'd the dentist go?"

        def write(name, about, key, prompt):
            self.asked.append((name, about))
            if isinstance(self.written, Exception):
                raise self.written
            return self.written

        for patch in (mock.patch.object(chat, "follow_up", write), mock.patch.dict(bot.not_before, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_due(self, *people):
        """One look, when these people's follow-ups are due (their ids are 7, 8, ...). Returns what follow_ups returned, and the doors it used."""
        due = [{"id": number, "person": person, "about": "ask how the dentist went"} for number, person in enumerate(people or ["carol"], 7)]
        FakeSubroutiner.answer = (200, {"due": due, "said": "s7"})      # each door reads its own part
        FakeSubroutiner.seen = []
        with mock.patch("builtins.print"):
            more = bot.follow_ups({"+15550001": "Carol", "+15550002": "ben"}, KEYS, f"http://127.0.0.1:{self.server.server_address[1]}/message")
        return more, [(path, body) for path, _, body in FakeSubroutiner.seen]

    def test_what_is_due_is_written_by_the_chat_then_taken_then_sent(self):
        went, doors = self.run_due()
        self.assertEqual((went, self.asked), (True, [("Carol", "ask how the dentist went")]))
        self.assertEqual(self.sent, [("+15550001", "how'd the dentist go?")])
        self.assertEqual(doors, [("/due", {}), ("/taken", {"id": 7}), ("/sent", {"said": "s7"})])

    def test_one_the_agent_leaves_is_taken_and_nothing_is_sent(self):
        self.written = None
        went, doors = self.run_due()
        self.assertEqual((went, self.sent, [path for path, _ in doors]), (True, [], ["/due", "/taken"]))

    def test_one_that_couldnt_be_written_stays_due_and_holds_up_nobody_else(self):
        self.written = OSError("the model is down")
        more, doors = self.run_due("carol", "ben")
        self.assertEqual((more, self.sent, doors), (True, [], [("/due", {})]))
        self.written = "how'd it go?"
        self.run_due("carol", "ben")
        self.assertEqual(self.sent, [("+15550002", "how'd it go?")])          # carol's is left alone for a while
        self.assertFalse(self.run_due("carol", "ben")[0])
        with mock.patch.object(bot.time, "monotonic", return_value=bot.time.monotonic() + bot.RETRY_SECONDS + 1):
            self.run_due("carol")
        self.assertEqual(self.sent[-1][0], "+15550001")

    def test_a_send_that_fails_is_never_tried_again_or_counted_as_sent(self):
        with mock.patch.object(imessage, "send", side_effect=OSError("Messages")):
            _, doors = self.run_due()
        self.assertEqual([path for path, _ in doors], ["/due", "/taken"])

    def test_nothing_is_sent_when_subroutiner_no_longer_has_it_or_is_off(self):
        real = bot.ask

        def gone(url, *rest):
            if url.endswith("/taken"):
                raise OSError("404: switched off while it was being written")
            return real(url, *rest)

        with mock.patch.object(bot, "ask", gone):
            self.run_due()
        FakeSubroutiner.answer = (500, {})
        with mock.patch("builtins.print"):
            self.assertFalse(bot.follow_ups({"+15550001": "Carol"}, KEYS, f"http://127.0.0.1:{self.server.server_address[1]}/message"))
        self.assertEqual(self.sent, [])

    def test_someone_no_longer_in_contacts_is_never_texted(self):
        more, doors = self.run_due("dave")
        self.assertEqual((more, self.asked, self.sent, doors), (False, [], [], [("/due", {})]))


class PhotosTest(Fakes, unittest.TestCase):
    """A photo sent with a text: orchestra keeps it for the chat, where its line goes under the
    person's words; subroutiner is handed the words and the photo itself."""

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

    def test_subroutiner_gets_the_words_and_the_photo_itself_and_the_chat_gets_the_photos_line(self):
        bot.answer((50, "+15550001", "what is this?", ["~/a/IMG_1.HEIC"]), "carol", KEYS)
        text = "what is this?\nartifact: photo abc001: a made-up photo"
        self.assertEqual(self.kept, [("carol", b"jpeg of ~/a/IMG_1.HEIC", "test-key")])     # kept under the name, with the gateway's key
        # subroutiner: the words alone, and the JPEG in base64. The line names a photo in textbot's symphony, which is no use to it.
        self.assertEqual(FakeSubroutiner.seen[0][2], {"from": "carol", "text": "what is this?", "photos": [base64.b64encode(b"jpeg of ~/a/IMG_1.HEIC").decode()]})
        self.assertEqual(self.asked, [("carol", text, "test-key", "p1")])
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_a_reminder_made_from_a_photo_is_noted_in_the_chat_with_its_line(self):
        FakeSubroutiner.answer = (200, {"reply": "Not set yet. #2: ..."})
        bot.answer((51, "+15550001", "remind me to buy this at 9", ["~/a/IMG_2.HEIC"]), "carol", KEYS)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.noted, [("carol", "remind me to buy this at 9\nartifact: photo abc001: a made-up photo", "Not set yet. #2: ...")])

    def test_a_photo_with_no_words_still_gets_an_answer(self):
        bot.answer((52, "+15550001", None, ["~/a/IMG_3.HEIC"]), "carol", KEYS)
        self.assertEqual((FakeSubroutiner.seen[0][2]["text"], len(FakeSubroutiner.seen[0][2]["photos"])), ("", 1))     # subroutiner: no words, one photo
        self.assertEqual(self.asked[0][1], f"{bot.NO_WORDS}\nartifact: photo abc001: a made-up photo")
        self.assertEqual(self.sent, [("+15550001", "the model's answer")])

    def test_several_photos_each_get_a_line_in_order_and_only_the_first_four_are_looked_at(self):
        bot.answer((53, "+15550001", "compare", [f"~/a/{n}.jpg" for n in range(6)]), "carol", KEYS)
        lines = self.asked[0][1].splitlines()
        self.assertEqual(lines[:5], ["compare"] + [f"artifact: photo abc00{n}: a made-up photo" for n in range(1, 5)])
        self.assertEqual(lines[5], "(And 2 more that weren't looked at: 4 photos at a time is the most.)")
        self.assertEqual([jpeg for _, jpeg, _ in self.kept], [f"jpeg of ~/a/{n}.jpg".encode() for n in range(4)])
        self.assertEqual(len(FakeSubroutiner.seen[0][2]["photos"]), 4)                    # the same four go to subroutiner

    def test_a_photo_that_cant_be_opened_or_kept_becomes_a_line_saying_so(self):
        def broken(path):
            raise FileNotFoundError("the photo's file never arrived")

        with mock.patch.object(photos, "jpeg", broken):
            bot.answer((54, "+15550001", "look", ["~/a/gone.heic"]), "carol", KEYS)
        self.assertEqual(self.asked[0][1], f"look\n{bot.UNREADABLE}")
        self.assertNotIn("photos", FakeSubroutiner.seen[0][2])                            # a photo that couldn't be opened isn't handed on
        with mock.patch.object(photos, "jpeg", broken):
            bot.answer((57, "+15550001", None, ["~/a/gone.heic"]), "carol", KEYS)       # no words and no photo that opened:
        self.assertEqual(len(FakeSubroutiner.seen), 1)                                    # there is nothing to offer subroutiner
        self.assertEqual(self.asked[1][1], f"{bot.NO_WORDS}\n{bot.UNREADABLE}")
        with mock.patch.object(chat, "keep_photo", mock.Mock(side_effect=OSError("orchestra is down"))):
            bot.answer((55, "+15550001", None, ["~/a/ok.heic"]), "carol", KEYS)
        self.assertEqual(self.asked[2][1], f"{bot.NO_WORDS}\n{bot.UNREADABLE}")
        self.assertEqual(len(FakeSubroutiner.seen[1][2]["photos"]), 1)                    # one that opened but couldn't be kept here still is
        self.assertEqual(len(self.sent), 3)

    def test_each_slow_step_of_an_answer_tells_health_the_bot_is_alive(self):
        beats = []
        with mock.patch.object(bot, "alive", lambda: beats.append(len(self.kept))):
            bot.answer((56, "+15550001", "two", ["~/a/1.jpg", "~/a/2.jpg"]), "carol", KEYS)
        self.assertEqual(beats, [1, 2, 2])      # after each photo, and after subroutiner's look

    def test_a_text_with_no_photo_is_passed_on_as_it_was(self):
        self.assertEqual(bot.with_photos("carol", "hello", [], "test-key"), ("hello", []))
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
