"""Everything textbot knows about Messages: read chat.db, send an iMessage.

Reading needs Full Disk Access for the app that runs the script. Sending only needs
permission to control Messages, which macOS asks for the first time.
"""
import sqlite3
import time
import subprocess
from pathlib import Path

DB = Path.home() / "Library/Messages/chat.db"

# The message text is passed in as an argument (argv), never pasted into this source,
# so a quote in the text can't break the script and a crafted message can't run AppleScript.
SEND_SCRIPT = """
on run argv
    tell application "Messages"
        set svc to 1st account whose service type = iMessage
        send (item 2 of argv) to participant (item 1 of argv) of svc
    end tell
end run
"""

# New incoming messages, 1:1 chats only. A 1:1 chat's identifier is the other person's
# handle; group chats have ids like "chat1234...", so they never match.
NEW_MESSAGES = """
SELECT m.ROWID, h.id, m.text, m.attributedBody
FROM message m
JOIN handle h ON m.handle_id = h.ROWID
JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
JOIN chat c ON c.ROWID = cmj.chat_id
WHERE m.ROWID > ? AND m.is_from_me = 0 AND m.associated_message_type = 0
  AND c.chat_identifier = h.id
ORDER BY m.ROWID
"""

# The files that came with one message, oldest first. A photo's mime_type starts with "image/".
ATTACHMENTS = """
SELECT a.filename, a.mime_type
FROM message_attachment_join j
JOIN attachment a ON a.ROWID = j.attachment_id
WHERE j.message_id = ?
ORDER BY a.ROWID
"""
PLACEHOLDER = "\ufffc"     # what Messages puts in a message's text where an attachment sits
ATTACHMENT_TRIES = 5        # looks, a second apart, for attachments the message's text says are there
UNOPENED = "(They sent an attachment with no words. It isn't a photo you can be shown, so it couldn't be opened.)"
PICTURES = (".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp")     # for an attachment with no type given

# Whether this process's last send failed. Each service's /health reads it: Messages can stop
# sending while everything keeps running (it did for a week in Nov 2026), and that should show.
last_send_failed = False


def send(handle, text):
    """Send `text` to a phone number or email over iMessage. Raises if osascript fails."""
    global last_send_failed
    try:
        subprocess.run(["osascript", "-e", SEND_SCRIPT, handle, text],
                       check=True, capture_output=True, text=True, timeout=30)
    except Exception:
        last_send_failed = True
        raise
    last_send_failed = False


def connect():
    """Open chat.db read-only: textbot never writes it."""
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def latest_id(db):
    """The newest message's ROWID, so a fresh start skips old history."""
    return db.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()[0]


def new_messages(db, after):
    """[(rowid, handle, text, photos)] received in 1:1 chats after `after`. text is the words
    typed, or None when there are none; photos is the paths of the pictures sent with them.
    A message that is only an attachment textbot can't use (a video, a voice note, a file, or
    a picture whose record never showed up) gets UNOPENED as its text, so it is still answered."""
    found = []
    for rowid, handle, text, body in db.execute(NEW_MESSAGES, (after,)).fetchall():
        raw = text or decode_body(body) or ""
        pictures = photos(db, rowid, raw.count(PLACEHOLDER))
        said = words(raw)
        if said is None and not pictures and PLACEHOLDER in raw:
            said = UNOPENED
        found.append((rowid, handle, said, pictures))
    return found


def words(text):
    """A message's text without the marks Messages leaves where attachments sit. None if nothing is left."""
    return (text or "").replace(PLACEHOLDER, "").strip() or None


def photos(db, rowid, expected=0):
    """Where Messages keeps the pictures that came with message `rowid`, in order. Other kinds of
    attachment (a video, a voice note, a link's preview) are left out. A picture is one whose
    type says image, or, when Messages gives no type, whose file name ends like one. A picture
    Messages has no file for yet is "" here, so the person is still told it couldn't be opened.

    `expected`: how many attachments the message's text has a mark for. If fewer are on record
    yet (Messages can still be writing them), or the database is busy, this looks again, once a
    second, up to ATTACHMENT_TRIES times. A chat.db without the attachment tables gives none.
    Nothing here stops the bot: what can't be read is said in the log and skipped."""
    rows = []
    for attempt in range(ATTACHMENT_TRIES):
        try:
            rows = db.execute(ATTACHMENTS, (rowid,)).fetchall()
        except sqlite3.OperationalError as e:
            print(f"can't read attachments from chat.db ({e})")
            if "no such" in str(e):     # a table or column that isn't there won't appear by waiting
                return []
        if len(rows) >= expected or attempt == ATTACHMENT_TRIES - 1:
            break
        time.sleep(1)
    return [name or "" for name, kind in rows
            if (kind or "").startswith("image/") or (not kind and (name or "").lower().endswith(PICTURES))]


# In a typedstream, a length byte of 0x81 or 0x82 isn't the length: it says the length follows, in 2 or 4 bytes.
LENGTH_IN_2_BYTES, LENGTH_IN_4_BYTES = 0x81, 0x82


def decode_body(blob):
    """Pull the plain text out of an attributedBody blob (an Apple 'typedstream')."""
    if not blob:
        return None
    i = blob.find(b"NSString")
    if i < 0:
        return None
    i += len(b"NSString") + 5          # skip the class header bytes, up to the '+' marker
    n = blob[i]; i += 1                # one length byte, or a marker for a longer length
    if n == LENGTH_IN_2_BYTES:
        n = int.from_bytes(blob[i:i + 2], "little"); i += 2
    elif n == LENGTH_IN_4_BYTES:
        n = int.from_bytes(blob[i:i + 4], "little"); i += 4
    return blob[i:i + n].decode("utf-8", errors="replace")
