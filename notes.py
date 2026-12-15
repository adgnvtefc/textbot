"""Notes on the messages textbot handles: a copy of each conversation that holds no words.

One line per message textbot answered or sent, in order, saying only what kind of message it was
and, when it was about a reminder, which reminder and which session of subroutiner's:

    {"who": "carol", "at": "2026-12-15T21:04:10", "rowid": 4123, "category": "proposed", "reminder": 3, "session": "2026-..."}

The categories are subroutiner's fixed list ("proposed", "confirmed", "delivered", ...), plus
"chat" for an ordinary reply from the model. textbot doesn't read meaning into them: it keeps
them, and hands a person's latest ones to subroutiner with their next text, which is how
subroutiner knows that a "yes" answers the draft it just showed. Messages itself is never
written to. Kept in notes.jsonl beside this file (private: gitignored, this account only).
"""
import json
import os
import time
from pathlib import Path

FILE = Path(__file__).resolve().parent / "notes.jsonl"
KINDS = {"category": str, "reminder": int, "session": str}     # all a note may hold, so nothing else is ever kept


def add(name, note, rowid=None):
    """Keep one note about a message to or from `name`. `rowid` is the message's id in Messages
    when textbot knows it (a text it received). Anything in `note` that isn't in KINDS is dropped."""
    kept = {key: note[key] for key, kind in KINDS.items() if isinstance((note or {}).get(key), kind)}
    if "category" not in kept:
        return
    line = json.dumps({"who": name, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rowid": rowid, **kept}) + "\n"
    # O_APPEND: bot.py and notify.py both write here, and each line lands whole
    with os.fdopen(os.open(FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "w") as f:
        f.write(line)


def recent(name, limit=20):
    """The notes on the last `limit` messages with `name`, oldest first: the same stretch of
    the conversation the model sees."""
    if not FILE.exists():
        return []
    found = []
    for line in FILE.read_text().splitlines():
        try:
            note = json.loads(line)
        except ValueError:
            continue
        if note.get("who") == name:
            found.append(note)
    return found[-limit:]
