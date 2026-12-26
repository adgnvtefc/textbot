"""Tests for photos: reading them out of Messages' database, and turning one into a plain JPEG.
Run: python3 -m unittest test_photos

The database here is a throwaway one with the few tables and columns textbot reads, filled with
made-up rows. The photo is fixtures/sideways.heic: a made-up picture stored the way an iPhone
stores one (lying on its side, with a tag that says "turn me", and a made-up location).
"""
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

import imessage
import photos

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sideways.heic"
SCHEMA = """
CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT);
CREATE TABLE message (ROWID INTEGER PRIMARY KEY, handle_id INTEGER, text TEXT, attributedBody BLOB,
                      is_from_me INTEGER, associated_message_type INTEGER);
CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
"""
ATTACHMENTS = """
CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT, mime_type TEXT);
CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
"""


def database(with_attachments=True):
    """One person (handle 1, chat 1) and one group chat (chat 2)."""
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA + (ATTACHMENTS if with_attachments else ""))
    db.execute("INSERT INTO handle VALUES (1, 'person@example.com')")
    db.execute("INSERT INTO chat VALUES (1, 'person@example.com'), (2, 'chat1234')")
    return db


def message(db, rowid, text, files=(), **where):
    """One message from the person, with its attachments. where: chat=2 (the group chat), from_me=1."""
    db.execute("INSERT INTO message VALUES (?, 1, ?, NULL, ?, 0)", (rowid, text, where.get("from_me", 0)))
    db.execute("INSERT INTO chat_message_join VALUES (?, ?)", (where.get("chat", 1), rowid))
    for number, (name, kind) in enumerate(files):
        db.execute("INSERT INTO attachment VALUES (?, ?, ?)", (rowid * 10 + number, name, kind))
        db.execute("INSERT INTO message_attachment_join VALUES (?, ?)", (rowid, rowid * 10 + number))


def size(jpeg):
    """A JPEG's (width, height), read from its frame header."""
    at = 2
    while at < len(jpeg):
        marker, length = jpeg[at + 1], int.from_bytes(jpeg[at + 2:at + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):     # a start-of-frame segment
            return int.from_bytes(jpeg[at + 7:at + 9], "big"), int.from_bytes(jpeg[at + 5:at + 7], "big")
        at += 2 + length
    raise ValueError("no frame header")


class ReadingTest(unittest.TestCase):
    def test_a_photo_comes_with_its_message_and_the_placeholder_is_not_words(self):
        db = database()
        message(db, 1, "hello")
        message(db, 2, "\ufffcwhat is this?", [("~/Library/Messages/Attachments/a/IMG_1.HEIC", "image/heic")])
        message(db, 3, "\ufffc", [("~/Library/Messages/Attachments/b/IMG_2.jpeg", "image/jpeg")])
        self.assertEqual(imessage.new_messages(db, 0), [
            (1, "person@example.com", "hello", []),
            (2, "person@example.com", "what is this?", ["~/Library/Messages/Attachments/a/IMG_1.HEIC"]),
            (3, "person@example.com", None, ["~/Library/Messages/Attachments/b/IMG_2.jpeg"])])

    def test_several_photos_keep_their_order_and_other_attachments_are_left_out(self):
        db = database()
        message(db, 4, "\ufffc\ufffc\ufffc\ufffc look", [("one.png", "image/png"), ("clip.mov", "video/quicktime"),
                                                         ("preview.pluginPayloadAttachment", None), ("two.heic", "image/heic"),
                                                         ("~/a/IMG_3.HEIC", None),      # no type given: the name says it's a picture
                                                         (None, "image/jpeg")])         # a picture with no file yet: "" (it can't be opened)
        self.assertEqual(imessage.new_messages(db, 0), [(4, "person@example.com", "look", ["one.png", "two.heic", "~/a/IMG_3.HEIC", ""])])

    def test_only_what_one_person_sent_in_their_own_chat_is_read(self):
        db = database()
        message(db, 5, "\ufffc", [("group.jpg", "image/jpeg")], chat=2)
        message(db, 6, "\ufffc", [("mine.jpg", "image/jpeg")], from_me=1)
        self.assertEqual(imessage.new_messages(db, 0), [])

    def test_a_database_without_attachment_tables_still_gives_the_words(self):
        db = database(with_attachments=False)
        message(db, 7, "hello")
        message(db, 8, "\ufffc")      # something was attached, and it can't be read: still answered
        self.assertEqual(imessage.new_messages(db, 0), [(7, "person@example.com", "hello", []),
                                                        (8, "person@example.com", imessage.UNOPENED, [])])

    def test_an_attachment_that_isnt_a_photo_and_has_no_words_is_still_answered(self):
        db = database()
        message(db, 9, "\ufffc", [("clip.mov", "video/quicktime")])
        message(db, 10, "\ufffcwatch this", [("clip.mov", "video/quicktime")])
        self.assertEqual(imessage.new_messages(db, 0), [(9, "person@example.com", imessage.UNOPENED, []),
                                                        (10, "person@example.com", "watch this", [])])

    def test_a_photo_whose_record_shows_up_a_moment_after_its_message_is_waited_for(self):
        db = database()
        message(db, 11, "\ufffc")     # the message is there; Messages hasn't recorded its photo yet
        naps = []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) == 2:        # on the second look it has
                db.execute("INSERT INTO attachment VALUES (110, '~/a/IMG_9.HEIC', 'image/heic')")
                db.execute("INSERT INTO message_attachment_join VALUES (11, 110)")

        with unittest.mock.patch.object(imessage.time, "sleep", nap):
            self.assertEqual(imessage.new_messages(db, 0), [(11, "person@example.com", None, ["~/a/IMG_9.HEIC"])])
            self.assertEqual(naps, [1, 1])
            message(db, 12, "\ufffc")  # one that never shows up: given up on after ATTACHMENT_TRIES looks, and still answered
            self.assertEqual(imessage.new_messages(db, 11), [(12, "person@example.com", imessage.UNOPENED, [])])
            self.assertEqual(len(naps), 2 + imessage.ATTACHMENT_TRIES - 1)


class JpegTest(unittest.TestCase):
    def test_a_photo_becomes_an_upright_jpeg_with_nothing_but_its_pixels(self):
        made = photos.jpeg(FIXTURE)
        self.assertEqual(made[:3], b"\xff\xd8\xff")
        self.assertEqual(size(made), (80, 70))            # stored 70 wide and 80 tall, lying on its side
        self.assertNotIn(b"Exif", made)                   # where a location and camera details would be
        self.assertIn(b"Exif", FIXTURE.read_bytes())      # and the photo as sent did have them

    def test_a_big_photo_is_made_smaller_and_a_small_one_is_never_enlarged(self):
        with unittest.mock.patch.object(photos, "MAX_SIDE", 40):
            self.assertEqual(max(size(photos.jpeg(FIXTURE))), 40)
        self.assertEqual(max(size(photos.jpeg(FIXTURE))), 80)     # MAX_SIDE is far bigger than this photo

    def test_a_file_that_isnt_a_picture_or_never_arrives_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            words = Path(folder) / "notes.txt"
            words.write_text("not a picture")
            with self.assertRaises(subprocess.CalledProcessError):
                photos.jpeg(words)
            with self.assertRaises(FileNotFoundError):
                photos.jpeg(Path(folder) / "missing.heic", wait=0)
            with self.assertRaises(FileNotFoundError):
                photos.jpeg("")     # Messages named no file

    def test_a_photo_still_arriving_is_waited_for(self):
        with tempfile.TemporaryDirectory() as folder:
            late = Path(folder) / "late.heic"
            threading.Timer(0.6, lambda: late.write_bytes(FIXTURE.read_bytes())).start()
            self.assertEqual(photos.jpeg(late, wait=10)[:3], b"\xff\xd8\xff")


if __name__ == "__main__":
    unittest.main()
