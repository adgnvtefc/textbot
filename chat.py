"""The chatbot's conversation with each person, kept and run by orchestra.

Each person has a symphony in orchestra, named after them, under the app "textbot". Their chat
is one long-lived session there, and the photos they send are kept there. Nothing but textbot
puts anything in these symphonies. orchestra runs the model and keeps the conversation; this
file only asks, over HTTP to its always-on gateway (port 8001). Nothing in textbot calls a model
any other way.

    agent()               read the chat agent's file, agents/chat.md: which model it names, and a fingerprint of its instructions
    keep_photo(name, jpeg) hand orchestra a photo to keep in that person's symphony; the answer is one line
                          that stands for the photo in a message ("artifact: photo e23kgl: a red apple")
    reply(name, text)     the model's answer to a text, as one turn of that person's chat session
    follow_up(name, about) the model's text to someone it asked to get back to, or None if the moment has passed
    saw(name, text, said) tell the chat session about an exchange subroutiner handled, with no model call

Which session is whose is kept in chats.json beside this file (private: gitignored, this account
only). orchestra fixes a session's instructions when it starts, so when the instructions have
changed since a person's session began, they get a new session that continues the old one: it
starts with the new instructions and then everything they and the bot said before. A person with
no session yet, or whose session orchestra no longer has, starts with nothing.

The chat agent is defined in one place: agents/chat.md, written by hand (chat.example.md shows its
shape). Its model, its limits, its tools and its instructions are all there and nowhere else.
orchestra reads that file at every turn; nothing in textbot writes it.
"""
import base64
import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
URL = os.environ.get("ORCHESTRA_URL", "http://127.0.0.1:8001")
APP = os.environ.get("ORCHESTRA_APP", "textbot")     # the name orchestra files everything of textbot's under (a rehearsal uses another)
AGENT = "chat"
AGENT_FILE = HERE / "agents" / f"{AGENT}.md"     # the chat agent, whole. Hand-written and private; nothing here writes it
CHATS = HERE / "chats.json"                      # {name: {"session": its id, "prompt": the instructions it began with}}
CHATS_LOCK = threading.Lock()
TURN_SECONDS, PHOTO_SECONDS, QUICK_SECONDS = 300, 90, 30
# What the fingerprint covers besides the instructions: the settings every chat began with (2026-12-18).
# These words never change, whatever the agent file's settings become: orchestra fixes only a session's
# instructions when it starts, so only new instructions are a reason to begin anyone's chat again.
BEGAN_WITH = "---\nmodel: Qwen3.8-27B-MLX-8bit\ntemperature: null\nmax_steps: 1\nmax_tokens: 4000\n---\n"
NOT_FOUND = 404
REFUSED = range(400, 500)        # orchestra's answers that mean "not this request", as against "not now" (500 and up)
ARTIFACT = re.compile(r"artifact: [a-z]+ [a-z0-9]{6}: \S.*")     # a line that stands for a photo (orchestra writes them: keep_photo)
# What the chat agent reads when a follow-up it asked for (tools.py) is due.
DUE = ("[This is not from them. You asked to get back to them now: {about}. Write the text to send them, as you always talk to them. "
       "If it no longer makes sense after what was said since, answer with only the word SKIP.]")
# What orchestra shows every session in a person's symphony.
CONDUCTOR = "# {name}\nThis symphony is one person, {name}: their chat with textbot, and the photos they have sent it.\n"


def agent(path=None):
    """Read the chat agent's file (agents/chat.md, or `path`). Returns the two things textbot itself
    needs from it: {"model": the model it names (a photo is described by the same one), "prompt": a
    short fingerprint of its instructions, so reply() can tell when they have changed}.
    Raises OSError if the file isn't there, ValueError if it isn't an agent file or names no model."""
    lines = [line.rstrip() for line in (path or AGENT_FILE).read_text().splitlines()]
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("an agent file starts with a '---' line, then its settings, then another '---' line")
    end = lines.index("---", 1)
    settings = dict(line.split(":", 1) for line in lines[1:end] if ":" in line and not line.startswith((" ", "#")))
    model = settings.get("model", "").strip().strip("\"'")
    if not model:
        raise ValueError("its settings name no model")
    instructions = "\n".join(lines[end + 1:]).strip()
    return {"model": model, "prompt": hashlib.sha256(f"{BEGAN_WITH}{instructions}\n".encode()).hexdigest()[:12]}


def keep_photo(name, jpeg, key):
    """Hand orchestra a photo `name` sent, to keep in their symphony (made now if this is the
    first thing of theirs). `jpeg`: the photo's bytes (photos.jpeg). One model call there
    describes it, with the model the chat agent's file names (read now, as orchestra reads it at
    every turn, so the two never ask for different models). Returns the line that stands for the
    photo: put it in the message on a line of its own, and the chat agent that reads that message
    is shown the photo itself."""
    open_symphony(name, key)
    body = {"image": base64.b64encode(jpeg).decode(), "model": agent()["model"]}
    return post(f"/{APP}/symphonies/{quote(name, safe='')}/photos", body, key, PHOTO_SECONDS)["line"]


def open_symphony(name, key):
    """Make the person's symphony if it isn't there yet. One that exists is left as it is."""
    post(f"/{APP}/symphonies", {"name": name, "agents": [AGENT], "conductor": CONDUCTOR.format(name=name)}, key, QUICK_SECONDS)


class SaidNothingError(ValueError):
    """The turn ended properly, with an empty answer: fine if the agent already texted what it had to say (send_text)."""


def reply(name, text, key, prompt):
    """The model's answer to `text` from `name`: one more turn of their chat session, or the
    first turn of a new one. `key` is the model server's key; `prompt` is agent()'s
    fingerprint. Raises when there is no answer fit to send: SaidNothingError when the model
    finished without one, ValueError when it was cut off.
    The model reads the time before each message, since "tomorrow" means nothing without it."""
    text = f"[It is {datetime.now():%A %Y-%m-%d %H:%M}] {text}"
    mine, result = chats().get(name), None
    earlier = mine["session"] if mine else None
    if mine and mine["prompt"] == prompt:
        try:
            result = post(f"{sessions(name)}/{earlier}/turns", {"message": text}, key, TURN_SECONDS)
        except urllib.error.HTTPError as e:
            if e.code != NOT_FOUND:
                raise
            earlier = None               # 404: orchestra no longer has that session, so there is nothing to continue
    if result is None:
        open_symphony(name, key)
        result = begin(name, text, key, earlier)
        with CHATS_LOCK:                 # people are answered at the same time, each in a thread
            write(CHATS, json.dumps({**chats(), name: {"session": result["session"], "prompt": prompt}}, indent=1) + "\n")
    answer = (result.get("answer") or "").strip()
    if result.get("outcome") != "answered":
        raise ValueError(f"the model gave no answer to send ({result.get('outcome')})")
    if not answer:
        raise SaidNothingError("the model gave no answer to send (it was empty)")
    return answer


def follow_up(name, about, key, prompt):
    """The text to send `name` now that a follow-up is due: `about` is the note the chat agent left
    itself. One more turn of their chat, so it knows all that was said since. Returns None when
    the agent decides to leave it."""
    answer = reply(name, DUE.format(about=about), key, prompt)
    # SKIP with a reason after it is still a SKIP; "Skip the gym today?" is a text
    return None if re.match(r"\W*(SKIP\b|[Ss]kip\W*$)", answer) else answer


def begin(name, text, key, earlier):
    """Start a new session for `name` with `text` as its first message. `earlier`: the id of the
    session their chat was in until now, or None. The new session continues it (orchestra copies
    the whole conversation in after the new instructions). If orchestra refuses to (it no longer
    has that session, or can't read it), their chat begins with nothing: an answer without the
    history is better than no answer to every text from now on. When orchestra or the model is
    down (500 and up) nothing is begun, so the next text tries to continue it again."""
    body = {"agent": AGENT, "project": str(HERE), "message": text}
    if earlier:
        try:
            return post(sessions(name), {**body, "continues": earlier}, key, TURN_SECONDS)
        except urllib.error.HTTPError as e:
            if e.code not in REFUSED:
                raise
            print(f"{name}: orchestra wouldn't carry their chat on ({e.code}); beginning it with nothing")
    return post(sessions(name), body, key, TURN_SECONDS)


def saw(name, text, said, key):
    """Tell the person's chat session about a text subroutiner answered, so the chat still makes
    sense afterwards ("thanks!"). Added as a note: no model call. Does nothing if they have no
    chat session yet, and never raises: the reply has already gone out.
    A photo's line in the text stays a line of its own in the note, so the chat can still look
    the photo up by its id."""
    mine = chats().get(name)
    if not mine:
        return
    lines = text.split("\n")
    photos = [line for line in lines if ARTIFACT.fullmatch(line)]
    words = "\n".join(line for line in lines if not ARTIFACT.fullmatch(line))
    sent = f'(They texted: "{words}"' + ("".join(f"\n{line}" for line in photos) + "\n" if photos else ". ")
    try:
        post(f"{sessions(name)}/{mine['session']}/notes",
             {"text": f'{sent}The reminder system, not you, answered: "{said}")'}, key, QUICK_SECONDS)
    except Exception as e:
        print(f"couldn't note a reminder exchange in {name}'s chat ({type(e).__name__})")


def sessions(name):
    return f"/{APP}/symphonies/{quote(name, safe='')}/sessions"


def chats():
    return json.loads(CHATS.read_text()) if CHATS.exists() else {}


def post(path, body, key, seconds):
    request = urllib.request.Request(URL + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(request, timeout=seconds) as response:
        return json.load(response)


def write(path, text):
    """Replace a private file whole. Only this account can read it."""
    tmp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)
