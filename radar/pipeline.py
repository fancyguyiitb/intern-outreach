"""Orchestration: discover -> resolve domains -> enrich (site, GitHub, ATS) -> emails. All async, N workers."""
from __future__ import annotations

import asyncio
import logging
import time

from .config import settings
from .db import DB
from .enrich import ats as ats_mod
from .enrich import emails as em
from .enrich import website
from .enrich.github import GitHub
from .http import Fetcher
from .resolve import resolve_domain
from .sources import hn, launchhn, news, portfolio, remote, sec, yc
from .util import classify_email, detect_region, domain_of, is_media_domain

log = logging.getLogger("radar.pipeline")


def _save(db: DB, c: dict) -> bool:
    """Upsert one discovered company plus any inline people/emails. Returns True if it is new."""
    if c.get("domain") and is_media_domain(c["domain"]):
        c["domain"] = None
        c["website"] = None
    max_before = db.conn.execute("SELECT COALESCE(MAX(id), 0) FROM companies").fetchone()[0]
    cid = db.upsert_company(c)
    for e in c.get("emails") or []:
        db.upsert_email(cid, e, classify_email(e), "found", c["source"])
    for p in c.get("people") or []:
        db.upsert_person(cid, {**p, "source_url": c.get("article_url")})
    for j in c.get("jobs") or []:  # sources that list postings directly (remote boards)
        db.upsert_job(cid, j)
    if c.get("has_internship"):
        db.conn.execute("UPDATE companies SET has_internship=1 WHERE id=?", (cid,))
        db.conn.commit()
    return cid > max_before


async def discover(db: DB, f: Fetcher, sources: set[str]) -> dict:
    """Run every source concurrently and save each one's companies as soon as it finishes, so
    enrichment workers can start while slower sources (and domain lookups) are still running."""
    makers = {
        "yc": lambda: yc.discover(f), "hn": lambda: hn.discover(f), "news": lambda: news.discover(f),
        "sec": lambda: sec.discover(f), "launchhn": lambda: launchhn.discover(f), "portfolio": lambda: portfolio.discover(f, db),
        "remote": lambda: remote.discover(f),
    }
    stats = {"discovered": 0, "new_companies": 0, "resolved_domains": 0}
    resolve_sem = asyncio.Semaphore(8)

    async def resolve_and_save(c: dict):
        # skip names we already know (resolved before, or tried and failed): no repeat lookups each round
        known = db.conn.execute("SELECT domain FROM companies WHERE lower(name)=lower(?)", (c["name"],)).fetchone()
        if known is None:
            async with resolve_sem:
                d = await resolve_domain(f, c["name"])
            if d and not is_media_domain(d):
                c.update(domain=d, website=c.get("website") or f"https://{d}", domain_resolved=1)
                c["region"] = c.get("region") or detect_region(None, d)
                stats["resolved_domains"] += 1
        stats["new_companies"] += int(_save(db, c))

    async def run_source(name: str):
        try:
            found = await makers[name]()
        except Exception as e:
            log.error("source %s failed: %r", name, e)
            return
        stats["discovered"] += len(found)
        need = []
        for i, c in enumerate(found):
            if c.get("domain") or not c.get("name"):
                stats["new_companies"] += int(_save(db, c))
            else:
                need.append(c)
            if i % 200 == 0:
                await asyncio.sleep(0)  # let enrichment workers run during big saves
        await asyncio.gather(*[resolve_and_save(c) for c in need])

    await asyncio.gather(*[run_source(n) for n in makers if n in sources])
    return stats


async def enrich_one(db: DB, f: Fetcher, gh: GitHub, row) -> dict:
    cid, site = row["id"], row["website"]
    domain = row["domain"] or domain_of(site)
    out = {"people": 0, "emails_found": 0, "emails_inferred": 0, "jobs": 0, "ok": False}
    try:
        info = await website.crawl(f, site, expect_name=row["name"] if row["domain_resolved"] else None)
    except Exception as e:
        log.debug("crawl failed %s: %r", site, e)
        info = {"ok": False}
    if not info.get("ok"):
        db.mark_enriched(cid, status=info.get("reason") or "unreachable")
        return out
    out["ok"] = True
    for fd in info.get("fund_domains") or ():
        db.add_frontier(f"https://{fd}", "fund_home", site)
    # jobs / ATS first: a big open-roles count means this is not a small startup
    slug = (domain or "").split(".")[0] if (info.get("careers_urls") or info.get("ats")) else None
    ats_key, jobs = await ats_mod.jobs_for(f, info.get("ats") or [], slug_guess=slug)
    if len(jobs) > settings.max_open_jobs:
        db.mark_enriched(cid, status="too_big", ats=ats_key or row["ats"])
        out["too_big"] = True
        return out
    people = list(info.get("people") or [])
    # GitHub public members
    org = info.get("github_org")
    if org:
        try:
            people.extend(gp for gp in await gh.org_people(org) if gp)
        except Exception as e:
            log.debug("github %s: %r", org, e)
    pids: dict[str, int] = {}
    for p in people:
        pid = db.upsert_person(cid, p)
        if pid:
            pids[p["name"].lower()] = pid
            out["people"] += 1
            if p.get("email"):
                db.upsert_email(cid, p["email"], classify_email(p["email"]), "found", "github", person_id=pid)
                out["emails_found"] += 1
    # emails from site
    site_emails = info.get("emails") or []
    for e in site_emails:
        kind = classify_email(e)
        match = em.match_email_to_person(e, people, domain) if domain else None
        pid = pids.get(match["name"].lower()) if match else None
        if db.upsert_email(cid, e, kind, "found", "website", person_id=pid):
            out["emails_found"] += 1
    for j in jobs:
        if db.upsert_job(cid, j):
            out["jobs"] += 1
    has_intern = info.get("has_internship") or any(j["is_intern"] for j in jobs)
    # inferred emails for people without one
    if domain and people:
        mx = await em.has_mx(domain)
        if mx:
            pattern = em.infer_pattern(people, site_emails, domain)
            have = {r["person_id"] for r in db.emails_for(cid) if r["person_id"]}
            for p in people:
                pid = pids.get(p["name"].lower())
                if not pid or pid in have or p.get("external"):
                    continue
                for e, conf in em.candidates(p, domain, pattern):
                    if db.upsert_email(cid, e, "personal", conf, "inferred", person_id=pid, mx_ok=1):
                        out["emails_inferred"] += 1
    db.mark_enriched(
        cid,
        status="enriched",
        github_org=org or row["github_org"],
        ats=ats_key or row["ats"],
        careers_url=(info.get("careers_urls") or [None])[0] or row["careers_url"],
        has_internship=int(bool(has_intern or row["has_internship"])),
    )
    return out


async def enrich(db: DB, f: Fetcher, limit: int | None = None, stale_days: int = 14) -> dict:
    rows = db.companies_to_enrich(limit=limit, stale_days=stale_days)
    gh = GitHub(f)
    agg = {"companies": len(rows), "reachable": 0, "people": 0, "emails_found": 0, "emails_inferred": 0, "jobs": 0}
    sem = asyncio.Semaphore(settings.workers)
    done = 0
    t0 = time.time()

    async def one(row):
        nonlocal done
        async with sem:
            r = await enrich_one(db, f, gh, row)
        done += 1
        agg["reachable"] += int(r["ok"])
        agg["too_big"] = agg.get("too_big", 0) + int(bool(r.get("too_big")))
        for k in ("people", "emails_found", "emails_inferred", "jobs"):
            agg[k] += r[k]
        if done % 25 == 0 or done == len(rows):
            log.info("enriched %d/%d  people=%d emails_found=%d inferred=%d jobs=%d  (%.0fs)",
                     done, len(rows), agg["people"], agg["emails_found"], agg["emails_inferred"], agg["jobs"], time.time() - t0)

    await asyncio.gather(*[one(r) for r in rows])
    return agg


async def crawl_forever(db: DB, sources: set[str], workers: int, hours: float = 0, stale_days: int = 14) -> dict:
    """Keep discovering and enriching until stopped (Ctrl+C) or `hours` elapse.

    One discovery task refreshes all sources every CRAWL_DISCOVER_EVERY_MIN; `workers` enrichment
    workers pull companies from a queue; the sheets are re-exported every CRAWL_EXPORT_EVERY_MIN.
    """
    from . import sheets

    f = Fetcher(workers=workers)
    gh = GitHub(f)
    queue: asyncio.Queue[int] = asyncio.Queue()
    inflight: set[int] = set()
    agg = {"enriched": 0, "reachable": 0, "too_big": 0, "people": 0, "emails_found": 0, "emails_inferred": 0, "jobs": 0,
           "discover_rounds": 0, "new_companies": 0}
    t0 = time.time()
    deadline = t0 + hours * 3600 if hours else None

    def refill() -> int:
        n = 0
        for r in db.companies_to_enrich(limit=workers * 10, stale_days=stale_days):
            if r["id"] not in inflight:
                inflight.add(r["id"])
                queue.put_nowait(r["id"])
                n += 1
        return n

    def export():
        try:
            _, total_c, new_c = sheets.write_contacts(db)
            _, total_i, new_i = sheets.write_internships(db)
            log.info("sheets: contacts %d (+%d), internships %d (+%d)", total_c, new_c, total_i, new_i)
        except Exception as e:
            log.error("export failed: %r", e)

    async def discoverer():
        while True:
            try:
                s = await discover(db, f, sources)
                agg["discover_rounds"] += 1
                agg["new_companies"] += s["new_companies"]
                log.info("discover round %d: %s", agg["discover_rounds"], s)
            except Exception as e:
                log.error("discover failed: %r", e)
            refill()
            await asyncio.sleep(settings.crawl_discover_every)

    async def worker():
        while True:
            cid = await queue.get()
            try:
                row = db.conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
                if row is not None:
                    r = await enrich_one(db, f, gh, row)
                    agg["enriched"] += 1
                    agg["reachable"] += int(r["ok"])
                    agg["too_big"] += int(bool(r.get("too_big")))
                    for k in ("people", "emails_found", "emails_inferred", "jobs"):
                        agg[k] += r[k]
            except Exception as e:
                log.debug("worker error on %s: %r", cid, e)
            finally:
                inflight.discard(cid)
                queue.task_done()

    async def refiller():
        idle_logged = False
        while True:
            if queue.qsize() < workers:
                added = refill()
                if not added and queue.empty() and not inflight and not idle_logged:
                    log.info("queue empty: every known company is fresh; waiting for the next discovery round")
                    idle_logged = True
                elif added:
                    idle_logged = False
            await asyncio.sleep(5)

    async def exporter():
        while True:
            await asyncio.sleep(settings.crawl_export_every)
            export()

    async def reporter():
        last_req = 0
        while True:
            await asyncio.sleep(60)
            mins = (time.time() - t0) / 60
            log.info("[%.0f min] enriched=%d (+%d people, %d emails found, %d inferred, %d jobs, %d too big) queue=%d inflight=%d req/min=%d",
                     mins, agg["enriched"], agg["people"], agg["emails_found"], agg["emails_inferred"], agg["jobs"],
                     agg["too_big"], queue.qsize(), len(inflight), f.requests - last_req)
            last_req = f.requests
            if deadline and time.time() > deadline:
                log.info("time limit reached, stopping")
                return

    log.info("crawling with %d workers; Ctrl+C to stop (sheets are written on exit)", workers)
    tasks = [asyncio.create_task(discoverer()), asyncio.create_task(refiller()), asyncio.create_task(exporter())]
    tasks += [asyncio.create_task(worker()) for _ in range(workers)]
    rep = asyncio.create_task(reporter())
    try:
        await rep
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        export()  # first, so a slow shutdown can never lose the sheets
        for t in tasks:
            t.cancel()
        await asyncio.wait(tasks, timeout=5)  # some cancelled HTTP streams never finish closing
        try:
            await asyncio.wait_for(f.aclose(), 5)
        except Exception:
            pass
        website.shutdown_pool()
    return agg


async def run_all(db: DB, sources: set[str], enrich_limit: int | None, workers: int | None = None) -> dict:
    f = Fetcher(workers=workers)
    run_id = db.start_run()
    try:
        s1 = await discover(db, f, sources)
        log.info("discover: %s", s1)
        s2 = await enrich(db, f, limit=enrich_limit)
        log.info("enrich: %s", s2)
        stats = {"discover": s1, "enrich": s2, "requests": f.requests, "errors": f.errors, "totals": db.stats()}
    finally:
        await f.aclose()
    db.finish_run(run_id, stats)
    return stats
