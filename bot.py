"""textbot: an iMessage bot answered by a local Qwen model, through orchestra.

Usage: python3 bot.py

It answers only the people under "chat" in contacts.json ({"chat": {"name": "+15551234567"}}),
a phone number or an email each. The file is read again whenever messages arrive, so edits
take effect without a restart. Logs say the name, never the number.

Before the model answers a text, subroutiner gets the first look (see offer()): if the text is
about a reminder, subroutiner handles it and its reply is what gets sent. Otherwise the text is
one more turn of that person's chat, which orchestra keeps and runs (chat.py). subroutiner is a
separate system that textbot uses: it is handed the person's name, their words and their photos,
and hands back a reply or nothing. textbot keeps nothing for it.

The bot can also text first. While chatting, its agent can ask to get back to someone later
(tools.py); subroutiner keeps the time and the note. Once a minute the bot asks what is due, and
the agent writes the text then, or decides the moment has passed (follow_ups()).

A photo sent with a text is handed to orchestra first, which keeps it in the person's symphony
(textbot's) and gives back one line that stands for it (with_photos()). The chat gets the text
with that line under the person's words, and its agent is shown the photo itself. subroutiner
gets the words and the photo itself, as a JPEG. No photo is kept in this folder.

    GET http://127.0.0.1:8766/health   "ok" while the loop is running, for monitor-hub's Services
Each reply is reported to catseye as a "reply" event: whether it worked and how long it took
(never who, never what was said).
"""
import base64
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
import photos

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent / "harness" / ".env"        # the model server's key
OWN_ENV = HERE / ".env"                            # textbot's own tokens, one per app it works with
CONTACTS = HERE / "contacts.json"
SUBROUTINER = "http://127.0.0.1:8796/message"
OFFER_SECONDS = 180              # how long subroutiner gets to answer. It asks the model too; if it is slower than this, the text is answered as chat
SENT_SECONDS = 20                # telling subroutiner its reply went out, and asking it about follow-ups
FOLLOW_SECONDS = 60              # how often to ask which follow-ups are due
RETRY_SECONDS = 600              # and how long to leave one that couldn't be written: each try adds to that person's chat
POLL_SECONDS = 2
MAX_PHOTOS = 4                   # looked at in one message: the most orchestra shows a model in one turn
NO_WORDS = "(They sent a photo with no words.)"
UNREADABLE = "(They sent a photo that couldn't be opened.)"
HEALTH_PORT = 8766
STALE_SECONDS = 700              # healthy if the bot got somewhere this recently. The longest single step: a chat turn (300 s) that has to begin again (30 s, then 300 s)
CATSEYE = "http://127.0.0.1:8790/v1/e"
last_tick = time.monotonic()     # when the loop last went round; /health reads it
not_before = {}                  # a follow-up's id -> when it may be tried (again)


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


def ask(url, body, token, seconds):
    """One request to subroutiner. Returns its answer."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=seconds) as resp:
        return json.load(resp)


def offer(name, words, jpegs, token, url=SUBROUTINER):
    """Give subroutiner the first look at a text. Returns (reply, said): the reply it wants sent,
    when the text was for it (about a reminder, STOP, ...), and the id to hand back once that
    reply has gone out (went_out). Returns (None, None) when the text is ordinary chat, or
    subroutiner is off or not answering: then it goes to the person's chat.

    What is passed on: the sender's name, their words, and the photos they sent with them
    (`jpegs`: each one's bytes, from photos.jpeg). Whatever comes back can only go to the person
    who just texted. `token` is the one textbot made for subroutiner (NOTIFY_TOKEN_SUBROUTINER
    in .env); without it nothing is offered.
    """
    if not token or not (words.strip() or jpegs):     # nothing to hand over: no words, and no photo that could be opened
        return None, None
    body = {"from": name, "text": words}
    if jpegs:
        body["photos"] = [base64.b64encode(jpeg).decode() for jpeg in jpegs]
    try:
        answer = ask(url, body, token, OFFER_SECONDS)
        reply, said = answer.get("reply"), answer.get("said")
    except Exception as e:      # off, slow, or a bad answer: never a reason not to reply
        print(f"subroutiner didn't answer ({type(e).__name__}); answering as chat")
        return None, None
    if not isinstance(reply, str) or not reply.strip():
        return None, None
    return reply.strip(), said if isinstance(said, str) else None


def went_out(said, token, url=SUBROUTINER):
    """Tell subroutiner the reply it handed over (the one with the id `said`) reached the person.
    Until it hears this, subroutiner doesn't count the reply as said: a draft in it can't be
    confirmed. Never raises: the text has gone out either way."""
    try:
        ask(url.rsplit("/", 1)[0] + "/sent", {"said": said}, token, SENT_SECONDS)
    except Exception as e:
        print(f"couldn't tell subroutiner its reply went out ({type(e).__name__})")


def follow_ups(allowed, keys, url=SUBROUTINER):
    """Deal with one follow-up that is due: the chat agent writes its text, or leaves it. Returns
    True if there may be another. One at a time, so texts that came in meanwhile are read first.
    Taking it (/taken) comes before the send, so a text that may have gone out is never sent
    twice; subroutiner counts it as sent only after went_out. One that couldn't be written stays
    due and is tried again in a while, and holds up nobody else's."""
    doors, token = url.rsplit("/", 1)[0], keys["subroutiner"]
    handles = {name.lower(): (name, handle) for handle, name in allowed.items()}
    try:
        ready = [due for due in ask(doors + "/due", {}, token, SENT_SECONDS)["due"]
                 if due["person"] in handles and time.monotonic() >= not_before.get(due["id"], 0)]
    except Exception as e:      # off or slow: ask again next time
        print(f"couldn't ask subroutiner what follow-ups are due ({type(e).__name__})")
        return False
    if not ready:
        return False
    due, (name, handle) = ready[0], handles[ready[0]["person"]]
    not_before[due["id"]] = time.monotonic() + RETRY_SECONDS
    try:
        text = chat.follow_up(name, due["about"], keys["api_key"], keys["prompt"])
        said = ask(doors + "/taken", {"id": due["id"]}, token, SENT_SECONDS)["said"]
        print(f"{name}: a follow-up, {f'{len(text)} chars out' if text else 'left unsent'}")
        if text:
            imessage.send(handle, text)
            went_out(said, token, url)
    except Exception as e:      # only the error's type: its words can hold a number
        print(f"{name}: a follow-up didn't go out ({type(e).__name__})")
    alive()
    return True


def alive():
    """The bot just got somewhere: /health counts from here. Called each time round the loop and
    after each slow step of an answer, so a long answer isn't taken for a stuck bot."""
    global last_tick
    last_tick = time.monotonic()


def with_photos(name, text, pictures, key):
    """Returns (the text as the chat gets it, the photos as JPEGs). The text is the person's
    words, then one line for each photo they sent with them. `pictures`: where Messages keeps
    the photos (imessage.photos). Each is turned into a plain JPEG (photos.py) and handed to
    orchestra to keep in the person's symphony (chat.keep_photo), which answers with its line. A
    photo that can't be opened or kept becomes a line saying so: the person still gets an answer.
    The JPEGs are the ones that could be opened, for subroutiner (offer)."""
    if not pictures:
        return text, []
    lines, jpegs = [], []
    for path in pictures[:MAX_PHOTOS]:
        try:
            jpegs.append(photos.jpeg(path))
            lines.append(chat.keep_photo(name, jpegs[-1], key))
        except Exception as e:      # only the error's type: its words can hold a path or what a server said
            print(f"{name}: a photo couldn't be kept ({type(e).__name__})")
            lines.append(UNREADABLE)
        alive()
    if len(pictures) > MAX_PHOTOS:
        lines.append(f"(And {len(pictures) - MAX_PHOTOS} more that weren't looked at: {MAX_PHOTOS} photos at a time is the most.)")
    return "\n".join([text or NO_WORDS, *lines]), jpegs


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
    (chat.agent's fingerprint of the instructions)."""
    rowid, handle, text, pictures = message
    started = time.monotonic()
    try:
        whole, jpegs = with_photos(name, text, pictures, keys["api_key"])
        reply, said = offer(name, text or "", jpegs, keys.get("subroutiner"))
        alive()
        taken = bool(reply)
        if not taken:
            reply = chat.reply(name, whole, keys["api_key"], keys["prompt"])
        print(f"{name}: {'taken by subroutiner' if taken else 'chat'}, {len(reply)} chars out")
        imessage.send(handle, reply)
        if taken:
            if said:
                went_out(said, keys["subroutiner"])              # only now does subroutiner count its reply as said
            chat.saw(name, whole, reply, keys["api_key"])     # so their chat knows this exchange happened
    except Exception as e:
        # Only the error's type: messages can hold the contact's number (osascript's often do).
        report("reply", {"ok": False, "seconds": round(time.monotonic() - started, 1), "error": type(e).__name__})
        raise
    report("reply", {"ok": True, "seconds": round(time.monotonic() - started, 1)})


def people(allowed):
    """The allowlist as it is in the file now; `allowed`, the last good one, if the file is half-saved."""
    try:
        return allowlist()
    except (OSError, ValueError) as e:
        print(f"can't read {CONTACTS.name}, still using the last allowlist: {e}")
        return allowed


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
    try:
        agent = chat.agent()
    except (OSError, ValueError) as e:
        sys.exit(f"can't use {chat.AGENT_FILE}: {e}\nThat file is the chatbot's agent: its model, its limits, its tools and "
                 "its instructions. Copy chat.example.md there and make it yours.")
    keys = {"api_key": api_key, "subroutiner": own.get("NOTIFY_TOKEN_SUBROUTINER", ""), "prompt": agent["prompt"]}

    db = imessage.connect()
    last = imessage.latest_id(db)
    try:
        start_health()
    except OSError:
        sys.exit(f"port {HEALTH_PORT} is taken: is another bot.py already running?")
    print(f"watching from message {last}; answering {sorted(allowed.values())} as agents/chat.md says ({agent['model']}), through orchestra at {chat.URL}; health on 127.0.0.1:{HEALTH_PORT}; "
          f"subroutiner {'gets the first look' if keys['subroutiner'] else 'is off (no NOTIFY_TOKEN_SUBROUTINER in .env)'}")
    look = 0                                # when to next ask what follow-ups are due
    while True:
        alive()
        new = imessage.new_messages(db, last)
        if new:
            allowed = people(allowed)       # picks up edits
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
        if keys["subroutiner"] and time.monotonic() >= look:      # after the texts: what they just said may settle it
            allowed = people(allowed)
            look = time.monotonic() + (0 if follow_ups(allowed, keys) else FOLLOW_SECONDS)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
