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
