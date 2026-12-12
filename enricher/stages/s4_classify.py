"""Stage 4: one LLM call per company -> is_indian, type, size, funding, stack, signals -> company_score.
Low confidence -> one retry with the escalation model. Then -> people (if the score passes)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..context import Context
from ..db import dumps, loads, now_iso
from ..llm import prompts
from ..llm.schemas import CompanyClassification
from ..net.fetcher import days_ago
from ..queue import Job
from .common import company_extra, get_company, reject_company, set_extra, update_company

log = logging.getLogger("enricher.classify")


def build_input(ctx: Context, c: dict, openings: list[dict]) -> str:
    extra = company_extra(c)
    notes = extra.get("notes", {})
    pages = extra.get("page_text", {})
    parts = [f"COMPANY: {c['name']}  DOMAIN: {c['domain']}"]
    src = ", ".join(sorted({s.get("source", "") for s in loads(c.get("sources"), [])}))
    parts.append(f"FOUND VIA: {src}")
    if notes:
        parts.append("NOTES: " + "; ".join(f"{k}={v}" for k, v in notes.items() if v not in (None, "", [])))
    if openings:
        locs = sorted({(o.get("location") or "").strip() for o in openings if o.get("location")})[:12]
        parts.append(f"JOB LOCATIONS: {', '.join(locs)}")
        parts.append("OPEN ROLES: " + "; ".join(o["title"] for o in openings[:15]))
    if pages.get("home"):
        parts.append("HOMEPAGE TEXT:\n" + pages["home"])
    if pages.get("careers"):
        parts.append("CAREERS PAGE TEXT:\n" + pages["careers"][:1200])
    return ctx.llm.trim("\n\n".join(parts))


def company_score(ctx: Context, cls: CompanyClassification, c: dict, best_role_match: float) -> float:
    w = ctx.settings.scoring.weights
    prefs = ctx.profile.company_types
    if cls.company_type in prefs:
        type_pref = 1.0 - prefs.index(cls.company_type) / max(1, len(prefs))
    else:
        type_pref = 0.3
    notes = company_extra(c).get("notes", {})
    recency = 0.3
    d = notes.get("date")
    age = days_ago(d) if d else None
    if age is not None:
        recency = 1.0 if age < 60 else 0.8 if age < 180 else 0.5 if age < 365 else 0.3
    elif notes.get("stage") == "yc" or notes.get("batch"):
        recency = 0.6
    elif notes.get("one_line", "").startswith("Hiring"):
        recency = 0.7
    terms = ctx.stack_terms()
    tags = {t.lower() for t in cls.stack_tags}
    overlap = len(tags & terms) / max(3, min(len(tags), 6)) if tags else 0.0
    overlap = min(1.0, overlap)
    remote_intern = 0.0
    if cls.remote_friendly:
        remote_intern += 0.5
    if cls.takes_interns_signal:
        remote_intern += 0.5
    score = (w.type_preference * type_pref + w.funding_recency * recency + w.stack_overlap * overlap +
             w.remote_intern * remote_intern + w.best_role_match * best_role_match)
    return round(min(1.0, score), 3)


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    openings = [dict(r) for r in await ctx.db.fetchall(
        "SELECT title, location, role_match, is_internship FROM openings WHERE company_id=? ORDER BY role_match DESC NULLS LAST LIMIT 40", (c["id"],))]
    best_match = max((o["role_match"] or 0.0 for o in openings), default=0.0)
    text = build_input(ctx, c, openings)
    cls, meta = await ctx.llm.complete(CompanyClassification, system=prompts.CLASSIFY, user=text, task="classify",
                                       version=prompts.VERSIONS["classify"], stage="classify", entity_id=c["id"], max_output_tokens=900)
    if cls.confidence < 0.6 and ctx.settings.llm.escalation_model != meta.model:
        cls, meta = await ctx.llm.complete(CompanyClassification, system=prompts.CLASSIFY, user=text, task="classify",
                                           version=prompts.VERSIONS["classify"], stage="classify", entity_id=c["id"],
                                           model=ctx.settings.llm.escalation_model, max_output_tokens=900)
    extra = company_extra(c)
    wanted = bool(extra.get("wanted"))
    india_only = bool(extra.get("india_only_source"))
    is_indian = cls.is_indian and cls.confidence >= 0.5
    if not is_indian and india_only and not (cls.is_indian is False and cls.confidence >= 0.7):
        # an India-only source (funding news, Internshala) vouches for India when the model is unsure;
        # a confident "not Indian" usually means the domain was resolved to the wrong company -> reject
        is_indian = True
        cls.india_evidence.append("listed by an India-only source")
    score = company_score(ctx, cls, c, best_match)
    fields = dict(
        is_indian=1 if is_indian else 0, india_evidence=dumps(cls.india_evidence[:8]), company_type=cls.company_type,
        size_hint=cls.size_hint, funding_stage=cls.funding_stage or extra.get("notes", {}).get("stage"),
        remote_friendly=None if cls.remote_friendly is None else int(cls.remote_friendly), takes_interns=int(cls.takes_interns_signal),
        stack_tags=dumps(cls.stack_tags[:15]), company_score=score, classified_at=now_iso(),
    )
    extra["one_line"] = cls.one_line
    extra["classify_confidence"] = cls.confidence
    extra["classify_model"] = meta.model
    extra.pop("page_text", None)  # no longer needed; keeps the row small
    await set_extra(ctx, c["id"], extra)
    if wanted and not is_indian:
        is_indian = True
        fields["is_indian"] = 1
        cls.india_evidence.append("in my contacts sheet (wanted)")
        fields["india_evidence"] = dumps(cls.india_evidence[:8])
    if wanted:
        await update_company(ctx, c["id"], status="classified", **fields)
        ctx.bump("classify.wanted")
        await ctx.queue.enqueue("people", "company", c["id"], priority=max(8, int(score * 10)))
        return
    if not is_indian:
        await update_company(ctx, c["id"], **fields)
        await reject_company(ctx, c["id"], "not_indian")
        ctx.bump("classify.not_indian")
        return
    has_match = best_match >= 0.5
    if not has_match and not ctx.profile.include_no_opening_companies:
        await update_company(ctx, c["id"], status="classified", **fields)
        ctx.bump("classify.no_matching_opening")
        return
    if score < ctx.settings.scoring.min_company_score:
        await update_company(ctx, c["id"], status="classified", **fields)
        ctx.bump("classify.low_score")
        return
    await update_company(ctx, c["id"], status="classified", **fields)
    ctx.bump("classify.passed")
    await ctx.queue.enqueue("people", "company", c["id"], priority=int(score * 10))
