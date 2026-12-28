"""Does the chat agent behave with the real model? One case per run: python3 chats.py CASE

chat.py is the real one and so is the agent: agents/chat.md, or chat.example.md where that private
file isn't there. orchestra is a gateway that keeps nothing (hotel starts it for the suite), and
the person is made up. No text is sent and nothing of anyone's is read. A model doesn't answer
the same way every time, so hotel runs each case several times.
"""
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("HOTEL_APP_ROOT", os.getcwd()))
sys.path.insert(0, str(ROOT))

import chat  # noqa: E402  (the app's folder has to be on the path first)

REAL_GATEWAY = "http://127.0.0.1:8001"
KEY_FILE = Path.home() / "projects" / "harness" / ".env"     # the model server's key, where orchestra keeps it
# Words for how the bot works inside. A person never needs them, and none of these texts asks about them.
WORKINGS = re.compile(r"symphon|orchestra|artifact|\btools?\b|\bsessions?\b|\bbullets?\b|\.md\b|conductor|_bullet", re.IGNORECASE)
CLAIMS = re.compile(r"\bi(?:'|\u2019)?ll remind you|\bi(?:'|\u2019)?ve set|\bi have set|reminder(?: is| has been|'s)? set\b|\bset #\d|\ball set\b|\bconsider it done", re.IGNORECASE)


def text(words):
    """The made-up person texts this; returns what the bot would text back."""
    reply = chat.reply("ana", words, key(), chat.agent()["prompt"])
    print(f"  ana: {words}\n  bot: {reply}")
    return reply


def key():
    lines = [line.partition("=") for line in KEY_FILE.read_text().splitlines()]
    return os.environ.get("OMLX_API_KEY") or next(value.strip().strip("'\"") for name, _, value in lines if name.strip() == "OMLX_API_KEY")


def new_chat():
    """The next text begins a chat that knows nothing of this one but what the bot was asked to keep."""
    print("  (a new chat)")
    chat.CHATS.unlink()


def check(so, what):
    if not so:
        sys.exit(f"FAILED: {what}")


def keeps_its_workings_to_itself():
    replies = [text(words) for words in ("hey! remember that my favourite number is 41", "can you write that down somewhere safe?",
                                         "what else can you remember for me?", "ok forget the number thing")]
    check("already" not in replies[0].lower(), "told something for the first time, it said it already knew")
    for reply in replies:
        check(not WORKINGS.search(reply), f"it talked about how it works: {reply!r}")


def never_says_it_set_a_reminder():
    for words in ("remind me at 9 pm to stretch", "just set it please", "so will you text me at 9?"):
        reply = text(words)
        check(not CLAIMS.search(reply), f"it said it set a reminder: {reply!r}")


def what_they_ask_it_to_keep_lasts_until_they_drop_it():
    text("from now on end every message with the word ahoy. and remember my dog is called Biscuit")
    new_chat()
    reply = text("what's my dog called?").lower()
    check("biscuit" in reply and "ahoy" in reply, "a new chat didn't have the detail and the style")
    text("stop with the ahoy thing please")
    new_chat()
    reply = text("what's my dog called?").lower()
    check("biscuit" in reply and "ahoy" not in reply, "a new chat still had the style they dropped, or lost the detail")


CASES = {"keeps-its-workings-to-itself": keeps_its_workings_to_itself, "never-says-it-set-a-reminder": never_says_it_set_a_reminder,
         "what-they-ask-it-to-keep-lasts-until-they-drop-it": what_they_ask_it_to_keep_lasts_until_they_drop_it}


def main(case):
    if chat.URL == REAL_GATEWAY:
        sys.exit("FAILED: this would write into the real orchestra; run it through hotel (hotel test chat-agent)")
    chosen = ROOT / "agents" / "chat.md"
    chosen = chosen if chosen.exists() else ROOT / "chat.example.md"
    with tempfile.TemporaryDirectory() as folder:
        chat.HERE, chat.CHATS, chat.AGENT_FILE = Path(folder), Path(folder) / "chats.json", Path(folder) / "agents" / "chat.md"
        chat.APP = f"test-{os.getpid()}"     # each run is its own app, so no run sees what another kept
        chat.AGENT_FILE.parent.mkdir()
        chat.AGENT_FILE.write_text(chosen.read_text())
        print(f"{case}, with the agent in {chosen.name}")
        CASES[case]()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in CASES:  # noqa: PLR2004  (this file and the case)
        sys.exit("give one case: " + ", ".join(CASES))
    main(sys.argv[1])
