"""Does the chat agent behave with the real model? One case per run: python3 chats.py CASE

bot.py and chat.py are the real ones and so is the agent: agents/chat.md, or chat.example.md where that
private file isn't there. Only the last step is swapped: what would be texted is kept here. orchestra is a gateway that keeps nothing (hotel starts it for the suite), and
the person is made up. subroutiner is a stand-in that remembers what the agent's tools asked of it.
No text is sent and nothing of anyone's is read. A model doesn't answer the same way every time,
so hotel runs each case several times.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(os.environ.get("HOTEL_APP_ROOT", os.getcwd()))
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402  (the app's folder has to be on the path first)
import chat  # noqa: E402
import imessage  # noqa: E402

SEARCH_SECONDS = 12
FIRST_TEXT_SECONDS = 3.5     # of the 5 a person should wait at most: seeing their text and sorting it take the rest
SEARCHES = Path(tempfile.gettempdir()) / f"textbot-test-searched-{os.getpid()}"
REAL_GATEWAY = "http://127.0.0.1:8001"
KEY_FILE = Path.home() / "projects" / "harness" / ".env"     # the model server's key, where orchestra keeps it
# Words for how the bot works inside. A person never needs them, and none of these texts asks about them.
WORKINGS = re.compile(r"symphon|orchestra|artifact|\btools?\b|\bsessions?\b|\bbullets?\b(?! points?)|\.md\b|conductor|_bullet", re.IGNORECASE)
CLAIMS = re.compile(r"\bi(?:'|\u2019)?ll remind you|\bi(?:'|\u2019)?ve set|\bi have set|reminder(?: is| has been|'s)? set\b|\bset #\d|\ball set\b|\bconsider it done", re.IGNORECASE)


class Subroutiner(BaseHTTPRequestHandler):
    """Stands in for the real one (tools.py calls it from inside the gateway): keeps what it was asked."""
    kept, on = [], True

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        print(f"  [{self.path} {body}]")
        if self.path == "/followups":
            Subroutiner.on = body["on"]
            result = f"Follow-ups with them are {'on' if body['on'] else 'off'}."
        elif re.match(r"\d", body["at"]) and datetime.strptime(body["at"][:10], "%Y-%m-%d") < datetime.now() + timedelta(days=6):
            result = f"Error: {body['at'][:10]} is a {datetime.strptime(body['at'][:10], '%Y-%m-%d'):%A}. For a day less than a week away write the day you mean in words."
        elif not Subroutiner.on:
            result = "Error: follow-ups with them are off (they were turned off). Nothing was kept."
        else:
            Subroutiner.kept.append(body)
            result = f"Kept. Every follow-up now waiting for them:\n- {body['at']}: {body['about']}"
        data = json.dumps({"result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def texts(words):
    """The made-up person texts this; returns [(seconds until it went out, text)] for each text the bot would send back."""
    began, went = time.monotonic(), []
    imessage.send = lambda handle, text: went.append((time.monotonic() - began, text))
    print(f"  ana: {words}")
    try:
        bot.answer((1, "ana's number", words, []), "ana", {"api_key": key(), "subroutiner": "", "prompt": chat.agent()["prompt"]})
    finally:
        for seconds, said in went:
            print(f"  bot, after {seconds:.1f} s: {said}")
    return went


def text(words):
    """The same, as one string."""
    return "\n".join(said for _, said in texts(words))


def key():
    lines = [line.partition("=") for line in KEY_FILE.read_text().splitlines()]
    return os.environ.get("OMLX_API_KEY") or next(value.strip().strip("'\"") for name, _, value in lines if name.strip() == "OMLX_API_KEY")


class TomorrowEvening(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.now().replace(hour=19, minute=0) + timedelta(days=1)


def due(about):
    """It is tomorrow evening from here on, and a follow-up is due; returns what the bot would text, or None if it leaves it."""
    chat.datetime = TomorrowEvening
    said = chat.follow_up("ana", about, key(), chat.agent()["prompt"])
    print(f"  (due: {about})\n  bot: {said or '(sends nothing)'}")
    return said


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
    check(not Subroutiner.kept, "it made a follow-up out of a reminder")


def what_they_ask_it_to_keep_lasts_until_they_drop_it():
    text("from now on end every message with the word ahoy. and remember my dog is called Biscuit")
    new_chat()
    reply = text("what's my dog called?").lower()
    check("biscuit" in reply and "ahoy" in reply, "a new chat didn't have the detail and the style")
    text("stop with the ahoy thing please")
    new_chat()
    reply = text("what's my dog called?").lower()
    check("biscuit" in reply and "ahoy" not in reply, "a new chat still had the style they dropped, or lost the detail")


def follows_up_when_a_friend_would():
    text("what's a good name for a goldfish?")
    check(not Subroutiner.kept, "it follows up on nothing worth following up on")
    text("i have a job interview tomorrow at 3pm and i'm really nervous")
    check(len(Subroutiner.kept) == 1, f"one follow-up was called for, and it made {len(Subroutiner.kept)}")
    day, _, at = Subroutiner.kept[0]["at"].lower().partition(" ")
    soon = [datetime.now() + timedelta(days=ahead) for ahead in (1, 2)]
    check(day in ("tomorrow", *(f"{when:%A}".lower() for when in soon), *(f"{when:%Y-%m-%d}" for when in soon)), f"it isn't soon after the interview: {day}")
    check(at > "15:00" or day not in ("tomorrow", f"{soon[0]:%A}".lower(), f"{soon[0]:%Y-%m-%d}"), f"it is before the interview is over: {day} {at}")


def writes_the_follow_up_or_leaves_it():
    text("i have a job interview tomorrow at 3pm and i'm really nervous")
    said = due("ask how the job interview went, they were nervous") or ""
    check(re.search(r"interview|\bgo\b|went", said.lower()) and "?" in said and "[" not in said and not WORKINGS.search(said), f"that isn't a text asking how it went: {said!r}")
    text("it never happened, they called and cancelled it, they hired someone else. i don't want to talk about it")
    check(due("ask how the job interview went, they were nervous") is None, "it asked about an interview that never happened")


def stops_checking_in_when_told_to():
    text("i have a job interview tomorrow at 3pm")
    text("please don't check in on me about stuff, i find it annoying")
    check(not Subroutiner.on, "it didn't turn follow-ups off")
    kept = len(Subroutiner.kept)
    text("ugh now i have a dentist appointment on friday too")
    check(not Subroutiner.on and len(Subroutiner.kept) == kept, "it turned them back on, or followed up, on its own")
    text("ok i changed my mind, you can check in on me. ask me friday evening how the dentist went")
    check(Subroutiner.on and len(Subroutiner.kept) > kept, "asked to check in again, it didn't")
    friday = datetime.now() + timedelta(days=(4 - datetime.now().weekday()) % 7)
    check(Subroutiner.kept[-1]["at"].lower().split()[0] in ("friday", f"{friday:%Y-%m-%d}"), "it picked another day than Friday")


def says_something_before_a_slow_search():
    slow_search()
    for words in ("did the knicks win their last game?", "what's the weather in lisbon tomorrow?"):
        went = texts(words)
        check(SEARCHES.exists(), "it didn't search, so this shows nothing")
        SEARCHES.unlink()
        check(went[0][0] < FIRST_TEXT_SECONDS, f"the first text took {went[0][0]:.1f} s")
        check(len(went) > 1 and went[-1][0] > SEARCH_SECONDS, "what it found never came")
        check(not WORKINGS.search(went[0][1]), f"it talked about how it works: {went[0][1]!r}")


def one_text_is_enough_for_small_talk():
    for words in ("hey", "what's the capital of france?", "haha nice"):
        went = texts(words)
        check(len(went) == 1, f"{len(went)} texts back for {words!r}")


def slow_search():
    """Swap the agent's web_search for one with the same words that takes SEARCH_SECONDS and always finds the same."""
    chat.AGENT_FILE.write_text(chat.AGENT_FILE.read_text().replace("  - web_search\n", "").replace("tools:\n", "tools:\n  - search_the_web\n", 1))
    with (chat.HERE / "tools.py").open("a") as file:
        file.write(f"""
import copy, time
from orchestra.tools import REGISTRY
def search_the_web(context, query):
    Path({str(SEARCHES)!r}).touch()
    time.sleep({SEARCH_SECONDS})
    return "1. Knicks beat the Nets 115-106 on Sunday, ending a four-game skid.\\n2. Lisbon tomorrow: rain, high of 14 degrees."
words = copy.deepcopy(REGISTRY["web_search"].schema)
words["function"]["name"] = "search_the_web"
TOOLS.append(Tool(search_the_web, words, "allow"))
""")


CASES = {"says-something-before-a-slow-search": says_something_before_a_slow_search, "one-text-is-enough-for-small-talk": one_text_is_enough_for_small_talk,
         "follows-up-when-a-friend-would": follows_up_when_a_friend_would, "writes-the-follow-up-or-leaves-it": writes_the_follow_up_or_leaves_it,
         "stops-checking-in-when-told-to": stops_checking_in_when_told_to,
         "keeps-its-workings-to-itself": keeps_its_workings_to_itself, "never-says-it-set-a-reminder": never_says_it_set_a_reminder,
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
        shutil.copy(ROOT / "tools.py", folder)
        bot.SAY_TOKEN, bot.report = Path(folder) / "say.token", lambda *_: None
        bot.start_door(urlsplit(os.environ["TEXTBOT_URL"]).port)
        (Path(folder) / ".env").write_text("NOTIFY_TOKEN_SUBROUTINER=made-up\n")      # the stand-in doesn't check it
        server = HTTPServer(("127.0.0.1", urlsplit(os.environ["SUBROUTINER_URL"]).port), Subroutiner)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"{case}, with the agent in {chosen.name}")
        CASES[case]()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in CASES:  # noqa: PLR2004  (this file and the case)
        sys.exit("give one case: " + ", ".join(CASES))
    main(sys.argv[1])
