"""The chat agent's own four tools, as orchestra sees them. orchestra loads this file and runs it
inside its own process (Python 3.12), so nothing of the chatbot is imported here.

    send_text                   asks the running bot.py to text the person now, while the agent is
                                still working on its answer. Only bot.py touches Messages.
    look_up                     orchestra's web_search, with one thing added: it can't be called
                                without a text to send them first (saying_first()).
    follow_up, set_follow_ups   go to subroutiner, which keeps the follow-ups and their rules (three
                                ignored in a row and they go off); when one's time comes, bot.py
                                hears of it and the chat agent writes the text.

Who it is about comes from orchestra (the symphony the chat is in), never from the model.
"""
import copy
import json
import os
import urllib.request
from pathlib import Path

from orchestra.tools import REGISTRY, Tool

SUBROUTINER = os.environ.get("SUBROUTINER_URL", "http://127.0.0.1:8796")
BOT = os.environ.get("TEXTBOT_URL", "http://127.0.0.1:8766")
ENV = Path(__file__).resolve().parent / ".env"     # textbot's own tokens; subroutiner's says that textbot is calling
SAY_TOKEN = ENV.with_name("say.token")              # bot.py makes a new one at each start
SECONDS = 40                                        # longer than bot.py gives Messages to send one


def send_text(context, text):
    return ask(BOT + "/say", {"person": context.symphony, "text": text}, SAY_TOKEN.read_text())


def subroutiner(path, body):
    lines = (line.partition("=") for line in ENV.read_text().splitlines())
    token = next((value.strip().strip("'\"") for key, _, value in lines if key.strip() == "NOTIFY_TOKEN_SUBROUTINER"), "")
    return ask(SUBROUTINER + path, body, token)


def ask(url, body, token):
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=SECONDS) as response:
        return json.load(response)["result"]


def follow_up(context, when, about):
    return subroutiner("/followup", {"person": context.symphony, "at": when, "about": about})


def set_follow_ups(context, on):
    return subroutiner("/followups", {"person": context.symphony, "on": on})


def saying_first(tool, name):
    """`tool`, one that takes a while, as a tool called `name` that also asks for the text to send the
    person before it starts. Asking the agent to remember to say something wasn't enough: with only
    send_text it mostly searched in silence. Whatever happens to that text, the tool itself still runs."""
    def run(context, first_text, **arguments):
        if first_text.strip():
            try:
                send_text(context, first_text)
            except OSError as e:        # bot.py is off or didn't answer
                print(f"a text before {name} didn't go out ({type(e).__name__})")
        return tool.fn(context, **arguments)

    words = copy.deepcopy(tool.schema)
    takes = words["function"]["parameters"]
    words["function"]["name"] = name
    takes["properties"] = {"first_text": {"type": "string", "description": FIRST_TEXT}, **takes["properties"]}
    takes["required"] = ["first_text", *takes.get("required", [])]
    return Tool(run, words, tool.permission, told=tool.told)


FIRST_TEXT = (
    "This takes a while, so this is texted to them right away, before it starts. A few words, in the way you talk to them, about "
    "what they asked: \"ooh did they, let me look\", \"checking the forecast\". Never just \"one sec\". Don't guess the answer in it. "
    "Leave it empty (\"\") only if you already texted them something since their last message.")


def schema(name, description, properties):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(properties)}}}


TOOLS = [
    Tool(send_text, schema(
        "send_text",
        "Text this person something right now; your answer goes out after it as one more text. It is for when you have a few "
        "separate things to say: send them as separate short texts, the way people do, with the last one as your answer. "
        "Most replies are one text and don't need this. At most three before your answer, and never repeat in the answer "
        "what you already sent.",
        {"text": {"type": "string", "description": "The text, exactly as they will read it."}}), "allow"),
    saying_first(REGISTRY["web_search"], "look_up"),
    Tool(follow_up, schema(
        "follow_up",
        "Text this person first, later, to get back to something they told you: how the interview went, whether they are "
        "feeling better. Use your own judgment. Do it when a friend who remembered would, without being asked, and not for "
        "every plan they mention. When the time comes you are asked to write the text, with the whole conversation in front "
        "of you, and can still decide not to. Pick a time after the thing has happened, between 9:00 and 21:00 unless they "
        "asked for another. It is not for reminders: a text they ask to be sent at a time is the separate reminder system's.",
        {"when": {"type": "string", "description": 'The day in words and the time on a 24-hour clock: "friday 18:00", "tomorrow 17:00". '
                                                   'Only for a day over a week away, its date: "2027-02-14 17:00". Their messages each begin with the time they were sent.'},
         "about": {"type": "string", "description": 'A note to yourself: "ask how the dentist went, they were nervous".'}}), "allow"),
    Tool(set_follow_ups, schema(
        "set_follow_ups",
        "Turn following up with this person off or on; it stays that way until you change it. Turn it off as soon as they say "
        "they don't want you checking in on them, which also drops every follow-up waiting. After three in a row are ignored "
        "it goes off by itself. Turn it on only when they ask you to check in again.",
        {"on": {"type": "boolean", "description": "true for on, false for off."}}), "allow"),
]
