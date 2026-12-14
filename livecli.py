"""Send one command to the ClaudeLive Remote Script and print the reply as JSON.

    python livecli.py ping
    python livecli.py get_song
    python livecli.py create_track kind=midi name=Bass
    python livecli.py add_notes '{"track": 0, "slot": 0, "notes": [{"pitch": "C3", "start": 0}]}'
    python livecli.py --file commands.json     # {"cmd", "params"} object, or a list (runs as one batch)
    python livecli.py --timeout 60 browser_search query=piano

key=value values are read as JSON when they parse (numbers, true/false, lists), else as text.
"""
import argparse
import json
import sys

from live_client import LiveClient, LiveError


def parse_params(args):
    params = {}
    for a in args:
        a = a.strip()
        if a.startswith("{"):
            params.update(json.loads(a))
        elif "=" in a:
            key, value = a.split("=", 1)
            try:
                params[key] = json.loads(value)
            except ValueError:
                params[key] = value
        else:
            raise SystemExit(f"can't parse {a!r}: use key=value or a JSON object")
    return params


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="JSON file with a command object or a list of them")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("command", nargs="?")
    ap.add_argument("params", nargs="*")
    args = ap.parse_args()
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            spec = json.load(f)
        if isinstance(spec, list):
            cmd, params = "batch", {"commands": spec}
        else:
            cmd, params = spec["cmd"], spec.get("params") or {}
    elif args.command:
        cmd, params = args.command, parse_params(args.params)
    else:
        ap.error("give a command or --file")
    try:
        result = LiveClient(timeout=args.timeout).call(cmd, params)
    except LiveError as e:
        print(json.dumps({"error": str(e), "traceback": e.traceback}, indent=1, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
