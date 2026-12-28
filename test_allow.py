"""Tests for allow.py, on throwaway copies of the two files it changes. Run: python3 -m unittest test_allow"""
import json
import os
import pty
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import allow

HERE = Path(__file__).resolve().parent


class AllowTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / ".env").write_text("NOTIFY_TOKEN_JEWELS=jewels-token\n")
        (self.dir / "contacts.json").write_text(json.dumps({"jewels": {"alice": "+15550001"}, "chat": {"carol": "+15550003", "dave": "+15550004"}}))

    def contacts(self):
        return json.loads((self.dir / "contacts.json").read_text())

    def test_it_lists_the_person_for_the_app_and_makes_the_apps_token(self):
        did, token = allow.allow(" Subroutiner ", " Carol ", self.dir)
        self.assertEqual(len(did), 2)
        self.assertGreater(len(token), 40)
        self.assertEqual(allow.load_env(self.dir / ".env"), {"NOTIFY_TOKEN_JEWELS": "jewels-token", "NOTIFY_TOKEN_SUBROUTINER": token})   # the other apps' tokens stay
        self.assertEqual(self.contacts(), {"jewels": {"alice": "+15550001"}, "chat": {"carol": "+15550003", "dave": "+15550004"},
                                           "subroutiner": {"carol": "+15550003"}})
        for name in (".env", "contacts.json"):
            self.assertEqual((self.dir / name).stat().st_mode & 0o777, 0o600, name)
        self.assertFalse(any(secret in " ".join(did) for secret in (token, "+1555")))     # no number and no token in what it says it did
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [".env", "contacts.json"])      # and no other file is touched

    def test_again_changes_nothing_and_a_second_person_keeps_the_same_token(self):
        _, token = allow.allow("subroutiner", "carol", self.dir)
        self.assertEqual(allow.allow("subroutiner", "carol", self.dir), (["nothing to change: subroutiner could already text carol"], token))
        self.assertEqual(allow.allow("subroutiner", "dave", self.dir)[1], token)
        self.assertEqual(self.contacts()["subroutiner"], {"carol": "+15550003", "dave": "+15550004"})

    def test_someone_the_chatbot_does_not_answer_and_a_bad_app_name_are_refused(self):
        for app, name in (("subroutiner", "alice"), ("chat", "carol"), ("two words", "carol"), ("", "carol")):
            with self.assertRaises(ValueError, msg=(app, name)):
                allow.allow(app, name, self.dir)
        self.assertEqual((self.dir / ".env").read_text(), "NOTIFY_TOKEN_JEWELS=jewels-token\n")
        self.assertNotIn("subroutiner", self.contacts())

    def test_the_token_is_only_ever_written_into_a_pipe_and_alone(self):
        # Run the real command against the throwaway folder (a copy of allow.py there: it works on the folder it is in).
        (self.dir / "allow.py").write_text((HERE / "allow.py").read_text())
        plain = subprocess.run([sys.executable, str(self.dir / "allow.py"), "subroutiner", "carol"], capture_output=True, text=True, check=True)
        token = allow.load_env(self.dir / ".env")["NOTIFY_TOKEN_SUBROUTINER"]
        self.assertNotIn(token, plain.stdout + plain.stderr)                # without --token it is never printed
        piped = subprocess.run([sys.executable, str(self.dir / "allow.py"), "subroutiner", "carol", "--token"], capture_output=True, text=True, check=True)
        self.assertEqual((piped.stdout, token in piped.stderr), (token + "\n", False))     # the pipe carries the token and nothing else

    def test_the_token_is_refused_to_a_screen(self):
        (self.dir / "allow.py").write_text((HERE / "allow.py").read_text())
        screen, ours = pty.openpty()         # a terminal for the command to write to, as when it is typed by hand
        try:
            shown = subprocess.run([sys.executable, str(self.dir / "allow.py"), "subroutiner", "carol", "--token"], stdout=ours, stderr=subprocess.PIPE, text=True)
        finally:
            os.close(ours)
            os.close(screen)
        self.assertEqual(shown.returncode, 1)
        self.assertIn("never the screen", shown.stderr)
        self.assertNotIn("NOTIFY_TOKEN_SUBROUTINER", (self.dir / ".env").read_text())      # and nothing was made


if __name__ == "__main__":
    unittest.main()
