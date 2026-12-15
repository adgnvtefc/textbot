"""textbot: an iMessage bot answered by a local Qwen model.

Usage: python3 bot.py

It answers only the people under "chat" in contacts.json ({"chat": {"name": "+15551234567"}}),
a phone number or an email each. The file is read again whenever messages arrive, so edits
take effect without a restart. Logs say the name, never the number.

Before the model answers a text, subroutiner gets the first look (see offer()): if the text is
about a reminder, subroutiner handles it and its reply is what gets sent. Every message answered
gets a note in notes.jsonl (notes.py): what kind of message it was, never its words.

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

import imessage
import notes

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent / "harness" / ".env"        # the model server's key
OWN_ENV = HERE / ".env"                            # textbot's own tokens, one per app it works with
CONTACTS = HERE / "contacts.json"
SUBROUTINER = "http://127.0.0.1:8796/message"
# Added to the model's instructions while subroutiner has the first look. A text that reaches the
# model was NOT taken by subroutiner, so whatever it asked for, nothing was scheduled; the earlier
# "Set. #1: ..." replies in the conversation are subroutiner's, and the model must not copy them.
NO_REMINDERS = ("\n\nYou cannot set reminders, alarms or scheduled texts, and you must never say you did. "
                "A separate system sets them, and its replies in this conversation start with \"Set.\", "
                "\"Not set yet.\" or \"Cancelled\". If this message asks for one, it was not set: say so, "
                "and ask them to send it again in one message with what to send and when.")
OFFER_SECONDS = 120              # subroutiner asks the model too, and gives up at 90 s itself
MODEL = "Qwen3.8-27B-MLX-8bit"
POLL_SECONDS = 2
HISTORY = 20                     # how many recent messages the model sees
HEALTH_PORT = 8766
STALE_SECONDS = 360              # healthy if the loop ran this recently (a model call can take 300 s)
CATSEYE = "http://127.0.0.1:8790/v1/e"
last_tick = time.monotonic()     # when the loop last went round; /health reads it

# Your own prompt goes in system_prompt.txt next to this file (gitignored, so it stays private).
PROMPT_FILE = Path(__file__).resolve().parent / "system_prompt.txt"
DEFAULT_PROMPT = (
    "You are textbot, a friendly assistant people talk to over iMessage. "
    "Be helpful, concise, and answer the relevant questions."
)
SYSTEM_PROMPT = PROMPT_FILE.read_text() if PROMPT_FILE.exists() else DEFAULT_PROMPT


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


def history(db, handle, upto):
    """The conversation with `handle` as OpenAI-style messages, oldest first."""
    return [{"role": "assistant" if from_me else "user", "content": text}
            for from_me, text in imessage.conversation(db, handle, upto, HISTORY)]


def ask_model(messages, base_url, api_key):
    """One chat completion. No `tools` are sent, so the model can only answer with text."""
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps({"model": MODEL, "messages": messages}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        choice = json.load(resp)["choices"][0]
    if choice.get("finish_reason") == "length":
        print("warning: reply was cut off (finish_reason=length)")
    return (choice["message"].get("content") or "").strip()


def offer(name, text, token, url=SUBROUTINER):
    """Give subroutiner the first look at a text. Returns (reply, note): the reply it wants sent,
    when the text was for it (about a reminder, STOP, ...), and its note on the exchange. The
    reply is None when the text is ordinary chat, or subroutiner is off or not answering: then
    the model answers as usual.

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


def answer(db, message, name, keys):
    """Reply to one text: with subroutiner's reply if it takes the text, otherwise the model's.
    Reports how it went to catseye, then re-raises any error.
    `message` is (rowid, handle, text); `keys` has the model server's "base_url" and "api_key", and the "subroutiner" token."""
    rowid, handle, text = message
    started = time.monotonic()
    try:
        reply, note = offer(name, text, keys.get("subroutiner"))
        if reply:
            print(f"{name}: taken by subroutiner, {len(reply)} chars out")
        else:
            # With subroutiner on, the model is told it can't set reminders itself, so it never says it did.
            system = SYSTEM_PROMPT + (NO_REMINDERS if keys.get("subroutiner") else "")
            messages = [{"role": "system", "content": system}] + history(db, handle, rowid)
            reply = ask_model(messages, keys["base_url"], keys["api_key"])
            note = {"category": "chat"}
            print(f"{name}: {len(messages) - 1} msgs in, {len(reply)} chars out")
        if not reply:
            raise ValueError("the model returned an empty reply")
        imessage.send(handle, reply)
        notes.add(name, note, rowid)      # after the send: a note says what the person was actually told
    except Exception as e:
        # Only the error's type: messages can hold the contact's number (osascript's often do).
        report("reply", {"ok": False, "seconds": round(time.monotonic() - started, 1), "error": type(e).__name__})
        raise
    report("reply", {"ok": True, "seconds": round(time.monotonic() - started, 1)})


def main():
    global last_tick
    try:
        allowed = allowlist()
    except (OSError, ValueError) as e:
        sys.exit(f"can't read {CONTACTS}: {e}")
    if not allowed:
        sys.exit(f'no one to answer: add {{"chat": {{"name": "+15551234567"}}}} to {CONTACTS}')
    env = load_env(ENV_FILE)
    api_key = os.environ.get("OMLX_API_KEY") or env.get("OMLX_API_KEY")
    base_url = os.environ.get("OMLX_BASE_URL") or env.get("OMLX_BASE_URL") or "http://127.0.0.1:8000/v1"
    if not api_key:
        sys.exit(f"no OMLX_API_KEY in the environment or {ENV_FILE}")
    own = load_env(OWN_ENV) if OWN_ENV.exists() else {}
    keys = {"base_url": base_url, "api_key": api_key, "subroutiner": own.get("NOTIFY_TOKEN_SUBROUTINER", "")}

    db = imessage.connect()
    last = imessage.latest_id(db)
    try:
        start_health()
    except OSError:
        sys.exit(f"port {HEALTH_PORT} is taken: is another bot.py already running?")
    print(f"watching from message {last}; answering {sorted(allowed.values())}; health on 127.0.0.1:{HEALTH_PORT}; "
          f"subroutiner {'gets the first look' if keys['subroutiner'] else 'is off (no NOTIFY_TOKEN_SUBROUTINER in .env)'}")
    while True:
        last_tick = time.monotonic()
        new = imessage.new_messages(db, last)
        if new:
            try:
                allowed = allowlist()       # picks up edits; a half-saved file keeps the last good list
            except (OSError, ValueError) as e:
                print(f"can't read {CONTACTS.name}, still using the last allowlist: {e}")
        for rowid, handle, text in new:
            last = rowid                    # advance even when we skip, so nothing repeats
            name = allowed.get(handle)
            if not name or not text:
                continue
            try:
                answer(db, (rowid, handle, text), name, keys)
            except Exception as e:          # log and skip; one bad message shouldn't kill the bot
                # Errors can quote the number (a timed-out osascript prints its whole command), so swap in the name.
                print(f"error on message {rowid}: {str(getattr(e, 'stderr', '') or e).replace(handle, name)}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
