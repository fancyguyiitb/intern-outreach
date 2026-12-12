"""Shared row helpers for stages."""
from __future__ import annotations

from ..context import Context
from ..db import dumps, loads, now_iso


async def get_company(ctx: Context, company_id: int) -> dict | None:
    row = await ctx.db.fetchone("SELECT * FROM companies WHERE id=?", (company_id,))
    return dict(row) if row else None


async def update_company(ctx: Context, company_id: int, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    await ctx.db.execute(f"UPDATE companies SET {cols} WHERE id=?", (*fields.values(), company_id))


async def reject_company(ctx: Context, company_id: int, reason: str) -> None:
    await update_company(ctx, company_id, status="rejected", reject_reason=reason[:200])


def company_extra(company: dict) -> dict:
    return loads(company.get("extra"), {})


async def set_extra(ctx: Context, company_id: int, extra: dict) -> None:
    await update_company(ctx, company_id, extra=dumps(extra))


async def upsert_opening(ctx: Context, company_id: int, o: dict) -> int | None:
    """Insert or refresh one opening by URL. Returns the opening id."""
    url = (o.get("url") or "").strip()
    if not url or not o.get("title"):
        return None
    ts = now_iso()
    skills = dumps(o.get("skills") or [])
    row = await ctx.db.execute_returning(
        "INSERT INTO openings(company_id,title,location,is_remote,is_internship,url,posted_at,description_text,source,skills,stipend,"
        "first_seen,last_seen,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(url) DO UPDATE SET title=excluded.title, location=COALESCE(excluded.location, openings.location), "
        "is_remote=COALESCE(excluded.is_remote, openings.is_remote), is_internship=excluded.is_internship, "
        "posted_at=COALESCE(excluded.posted_at, openings.posted_at), description_text=COALESCE(excluded.description_text, openings.description_text), "
        "skills=CASE WHEN excluded.skills='[]' THEN openings.skills ELSE excluded.skills END, stipend=COALESCE(excluded.stipend, openings.stipend), "
        "last_seen=excluded.last_seen, updated_at=excluded.updated_at RETURNING id",
        (company_id, o["title"][:200], o.get("location"), _b(o.get("is_remote")), 1 if o.get("is_internship") else 0, url[:1000],
         o.get("posted_at"), (o.get("description") or o.get("description_text") or None), o.get("source"), skills, o.get("stipend"),
         ts, ts, ts, ts),
    )
    return row["id"] if row else None


def _b(v):
    return None if v is None else (1 if v else 0)


async def upsert_person(ctx: Context, company_id: int, full_name: str, title: str | None, bucket: str, source_url: str, *,
                        evidence: str = "", confidence: float = 0.7, origin: str = "site", sheet_email: str | None = None,
                        published_email: str | None = None) -> int | None:
    """One row per (company, first+last name): the same person found on the sheet, the team page and a
    news article is merged, keeping the best title and every address evidence. Needs a source_url."""
    from ..extract.names import parse_name

    name = parse_name(full_name or "")
    if not name.ok or not source_url:
        return None
    ts = now_iso()
    row = await ctx.db.fetchone(
        "SELECT * FROM people WHERE company_id=? AND lower(first_name)=? AND COALESCE(lower(last_name),'')=?",
        (company_id, name.first, name.last))
    if row:
        fields = {"updated_at": ts}
        if title and (not row["title"] or (row["role_bucket"] in (None, "other") and bucket != "other")):
            fields.update(title=title[:120], role_bucket=bucket)
        if sheet_email and not row["sheet_email"]:
            fields["sheet_email"] = sheet_email
        if published_email and not row["published_email"]:
            fields["published_email"] = published_email
        if confidence > (row["confidence"] or 0):
            fields["confidence"] = confidence
        cols = ", ".join(f"{k}=?" for k in fields)
        await ctx.db.execute(f"UPDATE people SET {cols} WHERE id=?", (*fields.values(), row["id"]))
        return row["id"]
    pid = await ctx.db.execute(
        "INSERT OR IGNORE INTO people(company_id,full_name,first_name,last_name,title,role_bucket,source_url,evidence,confidence,"
        "published_email,sheet_email,origin,fetched_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (company_id, full_name.strip()[:120], name.first, name.last, (title or "")[:120], bucket, source_url[:1000], (evidence or "")[:300],
         confidence, published_email, sheet_email, origin, ts, ts, ts))
    return pid or None
