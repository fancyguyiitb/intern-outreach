"""Stage 1: run one source adapter and upsert what it found.

job.entity_type='source', job.entity_id=SOURCE_IDS[name]. For each DiscoveredCompany:
companies upsert (by domain when known, else by normalised name) -> known_emails/people hints saved ->
opening stored -> next job: resolve_domain (no domain) or openings (domain known)."""
from __future__ import annotations

import logging
import re

from ..context import Context
from ..db import dumps, loads, now_iso
from ..extract.names import bucket_for_title, strip_accents
from ..net.denylist import registrable_domain
from ..queue import Job
from ..sources import SOURCE_IDS, DiscoveredCompany
from .common import upsert_opening, upsert_person

log = logging.getLogger("enricher.discover")
ID_TO_SOURCE = {v: k for k, v in SOURCE_IDS.items()}


def norm_name(name: str) -> str:
    s = strip_accents(name).lower()
    s = re.sub(r"\b(private|pvt\.?|limited|ltd\.?|llp|inc\.?|technologies|technology|solutions|india)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


async def run(ctx: Context, job: Job) -> None:
    source = ID_TO_SOURCE.get(job.entity_id)
    if not source:
        raise ValueError(f"unknown source id {job.entity_id}")
    items = await _discover(ctx, source)
    created = updated = 0
    skipped = 0
    for dc in items:
        if not dc.name or len(dc.name) < 2:
            continue
        if ctx.profile.name_excluded(dc.name) and dc.source not in ("seed_csv", "contacts_sheet"):
            skipped += 1
            continue
        cid, is_new = await upsert_company(ctx, dc)
        created += is_new
        updated += not is_new
    await ctx.db.set_meta(f"source:{source}:last_run", now_iso())
    await ctx.db.set_meta(f"source:{source}:last_count", str(len(items)))
    log.info("discover/%s: %d items -> %d new companies, %d updated, %d skipped by name", source, len(items), created, updated, skipped)


async def _discover(ctx: Context, source: str) -> list[DiscoveredCompany]:
    if source == "contacts_sheet":
        from ..sources.contacts_sheet import read_contacts_sheet, sheet_path

        path = sheet_path(ctx.settings)
        comps, report = read_contacts_sheet(path)
        await ctx.db.set_meta("source:contacts_sheet:report", dumps(report))
        if path.exists():
            await ctx.db.set_meta("source:contacts_sheet:mtime", str(path.stat().st_mtime))
        if report.get("error"):
            log.warning("contacts sheet: %s", report["error"])
        else:
            log.info("contacts sheet: %s", report)
        return comps
    if source == "seed_csv":
        from ..sources.seed_csv import mapping_path, read_seed, seed_path

        comps, report = read_seed(seed_path(ctx.settings), mapping_path(ctx.settings))
        await ctx.db.set_meta("source:seed_csv:report", dumps(report))
        if report.get("error"):
            log.warning("seed csv: %s", report["error"])
        if report.get("unmapped_columns"):
            log.info("seed csv: unmapped columns %s (mapping: %s)", report["unmapped_columns"], report["mapping"])
        return comps
    if source == "funding_news":
        from ..sources import funding_news

        out: list[DiscoveredCompany] = []
        for pub in ctx.settings.sources.funding_news:
            if pub in funding_news.LISTINGS:
                out += await funding_news.discover(ctx, pub)
        return out
    if source == "yc":
        from ..sources import yc

        return await yc.discover(ctx)
    if source == "hn_hiring":
        from ..sources import hn_hiring

        return await hn_hiring.discover(ctx)
    if source == "internshala":
        if "internshala" not in ctx.settings.jobboards.enabled:
            return []
        from ..sources.jobboards import internshala

        return await internshala.discover(ctx)
    if source == "naukri":
        if "naukri" not in ctx.settings.jobboards.enabled:
            return []
        from ..sources.jobboards import naukri

        return await naukri.discover(ctx)
    raise ValueError(source)


async def upsert_company(ctx: Context, dc: DiscoveredCompany) -> tuple[int, bool]:
    ts = now_iso()
    row = None
    if dc.domain:
        row = await ctx.db.fetchone("SELECT * FROM companies WHERE domain=?", (dc.domain,))
    if row is None:
        key = norm_name(dc.name)
        row = await ctx.db.fetchone("SELECT * FROM companies WHERE lower(name)=? OR name=?", (key, dc.name))
        if row is None and key:
            # tolerant match on normalised names
            for cand in await ctx.db.fetchall("SELECT * FROM companies WHERE name LIKE ?", (f"%{dc.name.split()[0]}%",)):
                if norm_name(cand["name"]) == key:
                    row = cand
                    break
    src_entry = {"source": dc.source, "url": dc.source_url, "seen_at": ts}
    is_new = row is None
    sheet = dc.source == "contacts_sheet"
    hints_for_extra = [] if sheet else dc.people_hints
    if is_new:
        extra = {"people_hints": hints_for_extra, "notes": dc.notes, "india_only_source": dc.india_only or sheet}
        if sheet:
            extra["wanted"] = True
        cid = await ctx.db.execute(
            "INSERT INTO companies(name,domain,website,status,sources,extra,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (dc.name.strip()[:200], dc.domain, dc.website, "resolved" if dc.domain else "new", dumps([src_entry]), dumps(extra), ts, ts),
        )
    else:
        cid = row["id"]
        sources = loads(row["sources"], [])
        if not any(s.get("source") == dc.source and s.get("url") == dc.source_url for s in sources):
            sources.append(src_entry)
        extra = loads(row["extra"], {})
        hints = extra.get("people_hints", [])
        for h in hints_for_extra:
            if not any(x.get("full_name", "").lower() == h["full_name"].lower() for x in hints):
                hints.append(h)
        extra["people_hints"] = hints
        notes = extra.get("notes", {})
        for k, v in dc.notes.items():
            if v not in (None, "", []) and not notes.get(k):
                notes[k] = v
        extra["notes"] = notes
        extra["india_only_source"] = extra.get("india_only_source") or dc.india_only or sheet
        if sheet:
            extra["wanted"] = True
        fields = {"sources": dumps(sources), "extra": dumps(extra), "updated_at": ts}
        status = row["status"]
        if status == "seed" and dc.source != "seed_csv":
            status = "resolved" if (row["domain"] or dc.domain) else "new"   # an evidence-only seed becomes a real target
            fields["status"] = status
        if sheet and status == "rejected" and (row["reject_reason"] or "") in ("not_indian", "no_domain"):
            status = "resolved" if (row["domain"] or dc.domain) else "new"   # wanted: undo earlier filters
            fields.update(status=status, reject_reason=None)
        if dc.domain and not row["domain"]:
            fields.update(domain=dc.domain, status="resolved" if status == "new" else status)
        if dc.website and not row["website"]:
            fields["website"] = dc.website
        cols = ", ".join(f"{k}=?" for k in fields)
        await ctx.db.execute(f"UPDATE companies SET {cols} WHERE id=?", (*fields.values(), cid))
    domain = dc.domain or (row["domain"] if row else None)
    # known emails -> pattern evidence (never contacts to export)
    for ke in dc.known_emails:
        dom = registrable_domain(ke["email"].rsplit("@", 1)[-1])
        await ctx.db.execute(
            "INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
            (ke["email"], dom, ke.get("full_name"), ke.get("kind"), dc.source, ke.get("source_url"), ts),
        )
        if ke.get("published") and ke.get("kind") == "personal" and ke.get("full_name") and domain and dom == domain:
            # a person who published their own work address (HN post): keep both the person and the address
            await _published_person(ctx, cid, ke, ts)
    if sheet and dc.domain:
        await ctx.db.execute("UPDATE companies SET email_domain=COALESCE(email_domain, ?) WHERE id=?", (dc.domain, cid))
    if sheet:
        for h in dc.people_hints:
            await upsert_person(ctx, cid, h["full_name"], h.get("title"), bucket_for_title(h.get("title")), h["source_url"],
                                evidence="listed in my contacts sheet", confidence=0.9, origin="sheet", sheet_email=h.get("sheet_email"))
    if dc.opening:
        await upsert_opening(ctx, cid, dc.opening)
    if dc.source == "seed_csv" and not ctx.settings.sources.seed_enqueue:
        if is_new:
            await ctx.db.execute("UPDATE companies SET status='seed', updated_at=? WHERE id=?", (ts, cid))
        return cid, is_new
    prio = 8 if sheet and domain else (5 if dc.opening or sheet else 0)
    if domain:
        await ctx.queue.enqueue("openings", "company", cid, priority=prio)
    else:
        await ctx.queue.enqueue("resolve_domain", "company", cid, priority=prio)
    return cid, is_new


async def _published_person(ctx: Context, cid: int, ke: dict, ts: str) -> None:
    from ..extract.names import bucket_for_title, parse_name

    name = parse_name(ke["full_name"])
    await ctx.db.execute(
        "INSERT INTO people(company_id,full_name,first_name,last_name,title,role_bucket,source_url,evidence,confidence,published_email,fetched_at,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company_id,full_name) DO UPDATE SET published_email=excluded.published_email, updated_at=excluded.updated_at",
        (cid, ke["full_name"][:120], name.first, name.last, "Hiring contact", bucket_for_title("Hiring contact"), ke.get("source_url") or "",
         "address published by the person", 0.9, ke["email"], ts, ts, ts),
    )
