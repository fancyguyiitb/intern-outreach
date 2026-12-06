"""Command line entry point.  python -m radar <command>"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from .config import settings
from .db import DB
from .http import Fetcher
from . import pipeline

ALL_SOURCES = {"yc", "hn", "launchhn", "news", "portfolio", "sec", "remote"}


def _setup_logging(verbose: bool):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname).1s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _sources(arg: str | None) -> set[str]:
    if not arg or arg == "all":
        return set(ALL_SOURCES)
    s = {x.strip().lower() for x in arg.split(",")}
    bad = s - ALL_SOURCES
    if bad:
        sys.exit(f"unknown sources: {bad}; choose from {sorted(ALL_SOURCES)}")
    return s


def cmd_run(a):
    db = DB()
    stats = asyncio.run(pipeline.run_all(db, _sources(a.sources), a.limit, a.workers))
    _print_stats(stats["totals"])


def cmd_crawl(a):
    from . import sheets
    from .enrich import website
    db = DB()
    # Own loop instead of asyncio.run(): asyncio.run waits for every cancelled task on exit,
    # and a few stalled HTTP streams can make that wait forever.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        agg = loop.run_until_complete(
            pipeline.crawl_forever(db, _sources(a.sources), a.workers, hours=a.hours, stale_days=a.stale_days)
        )
        print("\n== this session ==")
        for k, v in agg.items():
            print(f"  {k:28} {v}")
    except KeyboardInterrupt:
        print("\nstopping... writing sheets")
        db.conn.commit()
        _, tc, nc = sheets.write_contacts(db)
        _, ti, ni = sheets.write_internships(db)
        print(f"contacts {tc} (+{nc}), internships {ti} (+{ni})")
    finally:
        website.shutdown_pool()
    _print_stats(db.stats())
    sys.stdout.flush()
    os._exit(0)  # leftover sockets/threads from cancelled requests must not keep the process alive


def cmd_discover(a):
    db = DB()

    async def go():
        f = Fetcher(workers=a.workers)
        try:
            return await pipeline.discover(db, f, _sources(a.sources))
        finally:
            await f.aclose()

    print(asyncio.run(go()))
    _print_stats(db.stats())


def cmd_enrich(a):
    db = DB()

    async def go():
        f = Fetcher(workers=a.workers)
        try:
            return await pipeline.enrich(db, f, limit=a.limit, stale_days=a.stale_days)
        finally:
            await f.aclose()

    print(asyncio.run(go()))
    _print_stats(db.stats())


def _print_stats(s: dict):
    print("\n== DB totals ==")
    for k, v in s.items():
        print(f"  {k:28} {v}")


def cmd_stats(a):
    db = DB()
    _print_stats(db.stats())
    print("\n== by source ==")
    for r in db.conn.execute("SELECT source, COUNT(*) n FROM companies GROUP BY source ORDER BY n DESC"):
        print(f"  {r['source'] or '?':12} {r['n']}")
    print("\n== by region ==")
    for r in db.conn.execute("SELECT region, COUNT(*) n FROM companies GROUP BY region ORDER BY n DESC"):
        print(f"  {r['region'] or '?':12} {r['n']}")
    print("\n== last runs ==")
    for r in db.conn.execute("SELECT started_at, finished_at FROM runs ORDER BY id DESC LIMIT 5"):
        print(f"  {r['started_at']} -> {r['finished_at']}")


def cmd_show(a):
    db = DB()
    like = f"%{a.query}%"
    rows = db.conn.execute("SELECT * FROM companies WHERE name LIKE ? OR domain LIKE ? ORDER BY last_seen DESC LIMIT 10", (like, like)).fetchall()
    for c in rows:
        print(f"\n# {c['name']}  [{c['domain']}]  region={c['region']} round={c['funding_round']} size={c['team_size']} intern={c['has_internship']}")
        print(f"  {c['description'] or ''}")
        print(f"  src={c['source']} {c['article_url'] or ''}")
        for p in db.conn.execute("SELECT * FROM people WHERE company_id=?", (c["id"],)):
            ems = [f"{e['email']}({e['confidence']})" for e in db.conn.execute("SELECT * FROM emails WHERE person_id=?", (p["id"],))]
            print(f"  - {p['name']:28} {p['title'] or '':40} {p['linkedin'] or ''} {' '.join(ems)}")
        for e in db.conn.execute("SELECT * FROM emails WHERE company_id=? AND person_id IS NULL", (c["id"],)):
            print(f"  @ {e['email']} ({e['kind']}, {e['confidence']}, {e['source']})")
        for j in db.conn.execute("SELECT * FROM jobs WHERE company_id=? ORDER BY is_intern DESC LIMIT 8", (c["id"],)):
            print(f"  {'[INTERN] ' if j['is_intern'] else ''}{j['title']}  {j['url']}")


def cmd_export(a):
    from . import sheets
    db = DB()
    path, total, added = sheets.write_contacts(db, a.min_confidence)
    print(f"contacts:    {total:5d} rows ({added} new) -> {path}")
    path, total, added = sheets.write_internships(db)
    print(f"internships: {total:5d} rows ({added} new) -> {path}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="radar", description="Find recently funded US/EU startups, their people and emails.")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="discover + enrich (the daily command)")
    p.add_argument("--sources", default="all", help="comma list of " + ",".join(sorted(ALL_SOURCES)) + " (default all)")
    p.add_argument("--limit", type=int, default=None, help="max companies to enrich this run")
    p.add_argument("--workers", type=int, default=settings.workers)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("crawl", help="run continuously: discover + enrich + export until Ctrl+C")
    p.add_argument("--sources", default="all", help="comma list of " + ",".join(sorted(ALL_SOURCES)))
    p.add_argument("--workers", type=int, default=settings.workers)
    p.add_argument("--hours", type=float, default=0, help="stop after N hours (0 = run until Ctrl+C)")
    p.add_argument("--stale-days", type=int, default=14, help="re-crawl a company after this many days")
    p.set_defaults(fn=cmd_crawl)

    p = sub.add_parser("discover", help="only pull new companies from sources")
    p.add_argument("--sources", default="all")
    p.add_argument("--workers", type=int, default=settings.workers)
    p.set_defaults(fn=cmd_discover)

    p = sub.add_parser("enrich", help="crawl company sites for people/emails/jobs")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--stale-days", type=int, default=14, help="re-enrich companies older than this")
    p.add_argument("--workers", type=int, default=settings.workers)
    p.set_defaults(fn=cmd_enrich)

    p = sub.add_parser("export", help="merge new rows into sheets/Startup_Contacts.csv and sheets/Intern_Applications.csv")
    p.add_argument("--min-confidence", choices=["found", "pattern", "guess"], default="pattern",
                   help="lowest email confidence for the contacts sheet (default pattern; guess risks bounces)")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("stats", help="DB counts")
    p.set_defaults(fn=cmd_stats)

    p = sub.add_parser("show", help="print everything known about a company")
    p.add_argument("query")
    p.set_defaults(fn=cmd_show)

    a = ap.parse_args(argv)
    _setup_logging(a.verbose)
    a.fn(a)


if __name__ == "__main__":
    main()
