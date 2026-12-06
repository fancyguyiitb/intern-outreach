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
from .sources import hn, news, sec, yc
from .util import classify_email, detect_region, domain_of, is_media_domain

log = logging.getLogger("radar.pipeline")


async def discover(db: DB, f: Fetcher, sources: set[str]) -> dict:
    tasks = {}
    if "yc" in sources:
        tasks["yc"] = yc.discover(f)
    if "hn" in sources:
        tasks["hn"] = hn.discover(f)
    if "news" in sources:
        tasks["news"] = news.discover(f)
    if "sec" in sources:
        tasks["sec"] = sec.discover(f)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    found: list[dict] = []
    for name, r in zip(tasks, results):
        if isinstance(r, Exception):
            log.error("source %s failed: %r", name, r)
            continue
        found.extend(r)

    # resolve missing domains concurrently (bounded)
    need = [c for c in found if not c.get("domain") and c.get("name")]
    sem = asyncio.Semaphore(8)

    async def _res(c):
        async with sem:
            d = await resolve_domain(f, c["name"])
            if d and not is_media_domain(d):
                c["domain"] = d
                c["website"] = c.get("website") or f"https://{d}"
                c["domain_resolved"] = 1
                if not c.get("region"):
                    c["region"] = detect_region(None, d)

    await asyncio.gather(*[_res(c) for c in need])

    stats = {"discovered": len(found), "new_companies": 0, "resolved_domains": sum(1 for c in need if c.get("domain"))}
    for c in found:
        if c.get("domain") and is_media_domain(c["domain"]):
            c["domain"] = None
            c["website"] = None
        before = db.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        cid = db.upsert_company(c)
        after = db.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        stats["new_companies"] += int(after > before)
        # inline extras some sources already carry
        for e in c.get("emails") or []:
            db.upsert_email(cid, e, classify_email(e), "found", c["source"])
        for p in c.get("people") or []:
            db.upsert_person(cid, {**p, "source_url": c.get("article_url")})
        if c.get("has_internship"):
            db.conn.execute("UPDATE companies SET has_internship=1 WHERE id=?", (cid,))
    db.conn.commit()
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
    # jobs / ATS
    slug = (domain or "").split(".")[0] if (info.get("careers_urls") or info.get("ats")) else None
    ats_key, jobs = await ats_mod.jobs_for(f, info.get("ats") or [], slug_guess=slug)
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
        for k in ("people", "emails_found", "emails_inferred", "jobs"):
            agg[k] += r[k]
        if done % 25 == 0 or done == len(rows):
            log.info("enriched %d/%d  people=%d emails_found=%d inferred=%d jobs=%d  (%.0fs)",
                     done, len(rows), agg["people"], agg["emails_found"], agg["emails_inferred"], agg["jobs"], time.time() - t0)

    await asyncio.gather(*[one(r) for r in rows])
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
