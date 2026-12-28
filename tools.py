"""The chat agent's own two tools, as orchestra sees them. orchestra loads this file and runs it
inside its own process (Python 3.12), so nothing of the chatbot is imported here. Each tool passes
the call to subroutiner, which keeps the follow-ups and their rules (three ignored in a row and
they go off); when one's time comes, bot.py hears of it and the chat agent writes the text.

Whose follow-up it is comes from orchestra (the symphony the chat is in), never from the model.
"""
import json
import os
import urllib.request
from pathlib import Path

from orchestra.tools import Tool

SUBROUTINER = os.environ.get("SUBROUTINER_URL", "http://127.0.0.1:8796")
ENV = Path(__file__).resolve().parent / ".env"     # textbot's own tokens; subroutiner's says that textbot is calling
SECONDS = 20


def ask(path, body):
    lines = (line.partition("=") for line in ENV.read_text().splitlines())
    token = next((value.strip().strip("'\"") for key, _, value in lines if key.strip() == "NOTIFY_TOKEN_SUBROUTINER"), "")
    request = urllib.request.Request(SUBROUTINER + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=SECONDS) as response:
        return json.load(response)["result"]


def follow_up(context, when, about):
    return ask("/followup", {"person": context.symphony, "at": when, "about": about})


def set_follow_ups(context, on):
    return ask("/followups", {"person": context.symphony, "on": on})


def schema(name, description, properties):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(properties)}}}


TOOLS = [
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
