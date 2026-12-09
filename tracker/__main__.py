"""python -m tracker [--port N] [--no-browser] | sync | analyze | reanalyze | import"""
from __future__ import annotations

import argparse
import sys
import webbrowser

from . import config, db


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m tracker", description="Outreach tracker (local web UI)")
    p.add_argument("command", nargs="?", default="serve", choices=["serve", "sync", "analyze", "reanalyze", "import"])
    p.add_argument("--port", type=int, default=config.PORT)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()

    db.init()
    from . import ai, gmail, server, sheets  # after db.init; imports the emailer module

    if args.command == "import":
        print(sheets.import_sheets())
        return
    if args.command == "sync":
        print(sheets.import_sheets())
        print(gmail.sync())
        print(ai.analyze_pending())
        return
    if args.command == "reanalyze":
        ai.reset()
        print(ai.analyze_pending())
        return
    if args.command == "analyze":
        print(ai.analyze_pending())
        return

    sheets.import_sheets()
    httpd = server.serve(args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Outreach tracker running at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("bye")
        sys.exit(0)


if __name__ == "__main__":
    main()
