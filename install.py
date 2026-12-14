"""Copy the ClaudeLive Remote Script into Ableton Live's User Library.

    python install.py                     # finds the User Library from Live's Library.cfg
    python install.py --user-library "D:/Music/User Library"

Then, once, in Live: Settings > Link, Tempo & MIDI > Control Surface > ClaudeLive.
After later updates to handlers.py, run this again and send the "reload" command
(python livecli.py reload); changes to surface.py need a Live restart.
"""
import argparse
import shutil
import sys
from pathlib import Path

from live_client import find_user_library

SRC = Path(__file__).resolve().parent / "remote_script" / "ClaudeLive"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user-library")
    args = ap.parse_args()
    lib = Path(args.user_library) if args.user_library else find_user_library()
    if not lib.is_dir():
        sys.exit(f"User Library not found at {lib}; pass --user-library")
    dest = lib / "Remote Scripts" / "ClaudeLive"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest / "__pycache__", ignore_errors=True)
    for f in sorted(SRC.glob("*.py")):
        shutil.copyfile(f, dest / f.name)  # new mtime, so Live recompiles it
        print(f"copied {f.name}")
    print(f"installed to {dest}")


if __name__ == "__main__":
    main()
