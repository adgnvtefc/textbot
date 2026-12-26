"""Photos people text. Messages keeps each one as a file; jpeg() turns that file into what a
model can be sent: a plain JPEG, turned upright, no bigger than MAX_SIDE on its longer side,
and holding nothing but its pixels (no location, no camera details).

macOS's own image code does the work, through photo.swift beside this file. sips, the usual
command for this, was tried and isn't used: it keeps the photo's location, leaves an iPhone
photo lying on its side, and enlarges a small one.
"""
import subprocess
import tempfile
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "photo.swift"
SWIFT = "/usr/bin/swift"
MAX_SIDE = 1024          # pixels: enough to read a receipt, and about a thousand tokens for the model
WAIT_SECONDS = 20        # a photo can still be arriving when its message does
CONVERT_SECONDS = 60


def jpeg(path, wait=WAIT_SECONDS):
    """The photo at `path` (as Messages names it: it may start with ~) as JPEG bytes. Raises if
    the file never arrives or isn't an image."""
    if not path:
        raise FileNotFoundError("Messages has no file for this photo")
    path = Path(path).expanduser()
    deadline = time.monotonic() + wait
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise FileNotFoundError("the photo's file never arrived")
        time.sleep(0.5)
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "photo.jpg"
        subprocess.run([SWIFT, str(SCRIPT), str(path), str(out), str(MAX_SIDE)],
                       check=True, capture_output=True, text=True, timeout=CONVERT_SECONDS)
        return out.read_bytes()
