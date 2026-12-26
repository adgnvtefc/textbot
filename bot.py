"""textbot: an iMessage bot answered by a local Qwen model, through orchestra.

Usage: python3 bot.py

It answers only the people under "chat" in contacts.json ({"chat": {"name": "+15551234567"}}),
a phone number or an email each. The file is read again whenever messages arrive, so edits
take effect without a restart. Logs say the name, never the number.

Before the model answers a text, subroutiner gets the first look (see offer()): if the text is
about a reminder, subroutiner handles it and its reply is what gets sent. Otherwise the text is
one more turn of that person's chat, which orchestra keeps and runs (chat.py). Every message
answered gets a note in notes.jsonl (notes.py): what kind of message it was, never its words.

A photo sent with a text is handed to orchestra first, which keeps it in the person's symphony
and gives back one line that stands for it (with_photos()). The text then goes on with that line
under the person's words, to subroutiner and to the chat alike; the agent that reads it is shown
the photo itself. textbot keeps no photo.

    GET http://127.0.0.1:8766/health   "ok" while the loop is running, for monitor-hub's Services
Each reply is reported to catseye as a "reply" event: whether it worked and how long it took
(never who, never what was said).
"""
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import chat
import imessage
import notes
import photos

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent / "harness" / ".env"        # the model server's key
OWN_ENV = HERE / ".env"                            # textbot's own tokens, one per app it works with
CONTACTS = HERE / "contacts.json"
SUBROUTINER = "http://127.0.0.1:8796/message"
# Added to the model's instructions while subroutiner has the first look. A text that reaches the
# model was NOT taken by subroutiner, so whatever it asked for, nothing was scheduled; the reminder
# system's own replies appear in the conversation as notes (chat.saw), and the model must not copy them.
NO_REMINDERS = ("\n\nYou cannot set reminders, alarms or scheduled texts, and you must never say you did. "
                "A separate reminder system sets them. Its answers appear in this conversation in parentheses, "
                "marked as not yours; never write one yourself. If this message asks for a reminder, it was "
                "not set: say so, and ask them to send it again in one message with what to send and when.")
OFFER_SECONDS = 180              # subroutiner asks the model too: its sorting gives up at 60 s and its agent's turn at 100 s, so it answers first
POLL_SECONDS = 2
HISTORY = 20                     # how many of a person's latest notes subroutiner is given
MAX_PHOTOS = 4                   # looked at in one message: the most orchestra shows a model in one turn
NO_WORDS = "(They sent a photo with no words.)"
UNREADABLE = "(They sent a photo that couldn't be opened.)"
HEALTH_PORT = 8766
STALE_SECONDS = 700              # healthy if the bot got somewhere this recently. The longest single step: a chat turn (300 s) that has to begin again (30 s, then 300 s)
CATSEYE = "http://127.0.0.1:8790/v1/e"
last_tick = time.monotonic()     # when the loop last went round; /health reads it

# Your own prompt goes in system_prompt.txt next to this file (gitignored, so it stays private).
PROMPT_FILE = Path(__file__).resolve().parent / "system_prompt.txt"
DEFAULT_PROMPT = (
    "You are textbot, a friendly assistant people talk to over iMessage. "
    "Be helpful, concise, and answer the relevant questions."
)
SYSTEM_PROMPT = PROMPT_FILE.read_text() if PROMPT_FILE.exists() else DEFAULT_PROMPT


def instructions(subroutiner_on):
    """What the model is told. With subroutiner on, also that it can't set reminders itself, so it never says it did."""
    return SYSTEM_PROMPT + (NO_REMINDERS if subroutiner_on else "")


def load_env(path):
    """Read KEY=VALUE lines as plain text. Never run the file, never print values."""
    env = {}
    for line in path.read_text(errors="replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            env[key.strip()] = value.strip().strip("'\"")
    return env


def allowlist():
    """{handle: name} for everyone under "chat" in contacts.json: the only people the bot answers."""
    return {handle: name for name, handle in json.loads(CONTACTS.read_text()).get("chat", {}).items()}


def offer(name, text, token, url=SUBROUTINER):
    """Give subroutiner the first look at a text. Returns (reply, note): the reply it wants sent,
    when the text was for it (about a reminder, STOP, ...), and its note on the exchange. The
    reply is None when the text is ordinary chat, or subroutiner is off or not answering: then
    it goes to the person's chat.

    What is passed on: the sender's name, this one text, and the notes on their latest messages
    (notes.py: kinds of message, no words). Whatever comes back can only go to the person who
    just texted. `token` is the one textbot and subroutiner share (NOTIFY_TOKEN_SUBROUTINER in
    .env); without it nothing is offered.
    """
    if not token:
        return None, None
    body = {"from": name, "text": text, "recent": notes.recent(name, HISTORY)}
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=OFFER_SECONDS) as resp:
            answer = json.load(resp)
        reply, note = answer.get("reply"), answer.get("note")
    except Exception as e:      # off, slow, or a bad answer: never a reason not to reply
        print(f"subroutiner didn't answer ({type(e).__name__}); answering as chat")
        return None, None
    return (reply.strip(), note) if isinstance(reply, str) and reply.strip() else (None, None)


def alive():
    """The bot just got somewhere: /health counts from here. Called each time round the loop and
    after each slow step of an answer, so a long answer isn't taken for a stuck bot."""
    global last_tick
    last_tick = time.monotonic()


def with_photos(name, text, pictures, key):
    """The text as subroutiner and the model get it: the person's words, then one line for each
    photo they sent with them. `pictures`: where Messages keeps the photos (imessage.photos).
    Each is turned into a plain JPEG (photos.py) and handed to orchestra to keep (chat.keep_photo),
    which answers with its line. A photo that can't be opened or kept becomes a line saying so:
    the person still gets an answer."""
    if not pictures:
        return text
    lines = []
    for path in pictures[:MAX_PHOTOS]:
        try:
            lines.append(chat.keep_photo(name, photos.jpeg(path), key))
        except Exception as e:      # only the error's type: its words can hold a path or what a server said
            print(f"{name}: a photo couldn't be kept ({type(e).__name__})")
            lines.append(UNREADABLE)
        alive()
    if len(pictures) > MAX_PHOTOS:
        lines.append(f"(And {len(pictures) - MAX_PHOTOS} more that weren't looked at: {MAX_PHOTOS} photos at a time is the most.)")
    return "\n".join([text or NO_WORDS, *lines])


def report(name, data):
    """Send one event to catseye, in the background: catseye being slow or down never affects a reply."""
    body = json.dumps({"site": "textbot", "name": name, "data": data}).encode()

    def post():
        try:
            urllib.request.urlopen(urllib.request.Request(CATSEYE, data=body), timeout=5).read()
        except Exception as e:
            print(f"catseye report failed: {e}")

    threading.Thread(target=post, daemon=True).start()


class Health(BaseHTTPRequestHandler):
    """A stuck loop is down (503), not just a dead one. A running loop whose last reply
    didn't send is "issues": up, but people aren't getting answers."""
    def do_GET(self):
        if self.path != "/health":
            status, body = 404, b"not found"
        elif time.monotonic() - last_tick >= STALE_SECONDS:
            status, body = 503, b"stuck"
        else:
            status, body = 200, b"issues: last send failed" if imessage.last_send_failed else b"ok"
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass                        # the hub asks every minute; keep the terminal for messages


def start_health(port=HEALTH_PORT):
    """Serve /health on localhost in a background thread. Fails if the port is taken,
    which also stops a second copy of the bot from running and answering twice."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def answer(message, name, keys):
    """Reply to one text: with subroutiner's reply if it takes the text, otherwise with the next
    turn of the person's chat in orchestra. Reports how it went to catseye, then re-raises any error.
    `message` is (rowid, handle, text, photos), as imessage.new_messages gives it. `keys`: "api_key"
    (the model server's, which orchestra's gateway asks for), "subroutiner" (its token) and "prompt"
    (chat.write_agent's fingerprint)."""
    rowid, handle, text, pictures = message
    started = time.monotonic()
    try:
        text = with_photos(name, text, pictures, keys["api_key"])
        reply, note = offer(name, text, keys.get("subroutiner"))
        alive()
        taken = bool(reply)
        if not taken:
            reply, note = chat.reply(name, text, keys["api_key"], keys["prompt"]), {"category": "chat"}
        print(f"{name}: {'taken by subroutiner' if taken else 'chat'}, {len(reply)} chars out")
        imessage.send(handle, reply)
        notes.add(name, note, rowid)      # after the send: a note says what the person was actually told
        if taken:
            chat.saw(name, text, reply, keys["api_key"])     # so their chat knows this exchange happened
    except Exception as e:
        # Only the error's type: messages can hold the contact's number (osascript's often do).
        report("reply", {"ok": False, "seconds": round(time.monotonic() - started, 1), "error": type(e).__name__})
        raise
    report("reply", {"ok": True, "seconds": round(time.monotonic() - started, 1)})


def main():
    try:
        allowed = allowlist()
    except (OSError, ValueError) as e:
        sys.exit(f"can't read {CONTACTS}: {e}")
    if not allowed:
        sys.exit(f'no one to answer: add {{"chat": {{"name": "+15551234567"}}}} to {CONTACTS}')
    env = load_env(ENV_FILE)
    api_key = os.environ.get("OMLX_API_KEY") or env.get("OMLX_API_KEY")
    if not api_key:
        sys.exit(f"no OMLX_API_KEY in the environment or {ENV_FILE}")
    own = load_env(OWN_ENV) if OWN_ENV.exists() else {}
    keys = {"api_key": api_key, "subroutiner": own.get("NOTIFY_TOKEN_SUBROUTINER", "")}
    keys["prompt"] = chat.write_agent(instructions(keys["subroutiner"]))

    db = imessage.connect()
    last = imessage.latest_id(db)
    try:
        start_health()
    except OSError:
        sys.exit(f"port {HEALTH_PORT} is taken: is another bot.py already running?")
    print(f"watching from message {last}; answering {sorted(allowed.values())} through orchestra at {chat.URL}; health on 127.0.0.1:{HEALTH_PORT}; "
          f"subroutiner {'gets the first look' if keys['subroutiner'] else 'is off (no NOTIFY_TOKEN_SUBROUTINER in .env)'}")
    while True:
        alive()
        new = imessage.new_messages(db, last)
        if new:
            try:
                allowed = allowlist()       # picks up edits; a half-saved file keeps the last good list
            except (OSError, ValueError) as e:
                print(f"can't read {CONTACTS.name}, still using the last allowlist: {e}")
        for rowid, handle, text, pictures in new:
            last = rowid                    # advance even when we skip, so nothing repeats
            name = allowed.get(handle)
            if not name or not (text or pictures):
                continue
            try:
                answer((rowid, handle, text, pictures), name, keys)
            except Exception as e:          # log and skip; one bad message shouldn't kill the bot
                # Errors can quote the number (a timed-out osascript prints its whole command), so swap in the name.
                print(f"error on message {rowid}: {str(getattr(e, 'stderr', '') or e).replace(handle, name)}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
