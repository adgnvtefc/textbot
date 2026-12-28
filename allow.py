"""Lets an app text a person through notify, and makes the app's token.

    python3 allow.py APP NAME            NAME is someone under "chat" in contacts.json
    python3 allow.py APP NAME --token | <the app's own command that takes its token>

It changes textbot's own two files and nothing else:
- contacts.json   lists NAME under APP, with the number they have under "chat"
- .env            gets NOTIFY_TOKEN_<APP>, a new random token, if APP has none yet
It never prints a number. The token is printed only with --token, and only into a pipe or a
file, never onto the screen: the app's own command reads it from there and keeps it. For
subroutiner, whose token also lets the chatbot hand it incoming texts:

    python3 allow.py subroutiner NAME --token | python3 ~/projects/subroutiner/link.py

Running it again changes nothing that's already right. Afterwards restart notify and the chatbot
(each reads .env when it starts; contacts.json is read fresh at every send).
"""
import json
import os
import re
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_env(path):
    """{key: value} from KEY=VALUE lines, or {} if there's no file. Read as plain text, never run."""
    env = {}
    for line in (path.read_text(errors="replace").splitlines() if path.exists() else []):
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            env[key.strip()] = value.strip().strip("'\"")
    return env


def write(path, text):
    """Replace a private file whole. Only this account can read it."""
    tmp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)


def allow(app, name, folder=HERE):
    """List `name` under `app` and make sure `app` has a token. Returns (what it did, in words;
    the app's token). Raises ValueError if the app's name can't be one, or NAME isn't someone
    the chatbot answers."""
    app, name = app.strip().lower(), name.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", app) or app == "chat":
        raise ValueError(f"{app!r} can't be an app's name: use lowercase letters, digits and _ (\"chat\" is the chatbot's own list)")
    contacts_file, env_file = folder / "contacts.json", folder / ".env"
    contacts = json.loads(contacts_file.read_text())
    if name not in contacts.get("chat", {}):
        raise ValueError(f'{name!r} isn\'t under "chat" in {contacts_file}: an app can only text someone the chatbot answers')
    did = []
    key = f"NOTIFY_TOKEN_{app.upper()}"
    token = load_env(env_file).get(key)
    if not token:
        token = secrets.token_urlsafe(32)
        lines = [line for line in (env_file.read_text().splitlines() if env_file.exists() else []) if not line.startswith(f"{key}=")]
        write(env_file, "\n".join([*lines, f"{key}={token}"]) + "\n")
        did.append(f"made a token for {app} in .env")
    if contacts.setdefault(app, {}).get(name) != contacts["chat"][name]:
        contacts[app][name] = contacts["chat"][name]
        write(contacts_file, json.dumps(contacts, indent=2) + "\n")
        did.append(f"listed {name} under {app!r} in contacts.json")
    return did or [f"nothing to change: {app} could already text {name}"], token


if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if a != "--token"]
    wants_token = "--token" in sys.argv[1:]
    if len(arguments) != 2:       # noqa: PLR2004  (APP and NAME)
        sys.exit(__doc__)
    if wants_token and sys.stdout.isatty():
        sys.exit("--token writes the token to a pipe or a file, never the screen. For subroutiner:\n"
                 "    python3 allow.py subroutiner NAME --token | python3 ~/projects/subroutiner/link.py")
    try:
        did, token = allow(*arguments)
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    for line in [*did, "now restart notify and the chatbot"]:
        print(line, file=sys.stderr if wants_token else sys.stdout)      # with --token, the pipe carries the token alone
    if wants_token:
        print(token)
