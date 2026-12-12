"""Stage handlers: async def run(ctx, job). Each is idempotent and enqueues the next stage itself."""
from __future__ import annotations

from typing import Awaitable, Callable

from ..context import Context
from ..queue import Job

Handler = Callable[[Context, Job], Awaitable[None]]


def handlers() -> dict[str, Handler]:
    from . import s1_discover, s2_resolve_domain, s3_openings, s4_classify, s5_people, s6_patterns, s7_verify, s8_score_export

    return {
        "discover": s1_discover.run,
        "resolve_domain": s2_resolve_domain.run,
        "openings": s3_openings.run,
        "classify": s4_classify.run,
        "people": s5_people.run,
        "people_search": s5_people.run_search,
        "patterns": s6_patterns.run,
        "verify": s7_verify.run,
        "export": s8_score_export.run,
    }
