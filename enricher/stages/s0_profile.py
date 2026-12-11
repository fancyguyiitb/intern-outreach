"""Resume PDF -> skills_profile.json (one LLM call with the profile model). Run via `enricher profile build`."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..context import Context
from ..llm import prompts
from ..llm.schemas import SkillsProfile

log = logging.getLogger("enricher.profile")


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


async def build_skills_profile(ctx: Context, resume_pdf: Path) -> dict:
    text = pdf_text(resume_pdf)
    if len(text.strip()) < 200:
        raise ValueError(f"could not read enough text from {resume_pdf} (scanned PDF?)")
    out, meta = await ctx.llm.complete(
        SkillsProfile, system=prompts.SKILLS_PROFILE, user=ctx.llm.trim(text, 6000), task="skills_profile",
        version=prompts.VERSIONS["skills_profile"], stage="profile", model=ctx.settings.llm.profile_model, max_output_tokens=2500,
    )
    data = out.model_dump()
    data["_source"] = resume_pdf.name
    ctx.settings.data_dir.mkdir(parents=True, exist_ok=True)
    ctx.settings.skills_profile_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    ctx.skills = data
    log.info("skills profile written to %s (cost $%.4f)", ctx.settings.skills_profile_path, meta.cost_usd)
    return data
