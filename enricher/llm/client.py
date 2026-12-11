"""OpenAI client: Structured Outputs for every call, cache in llm_cache, budget check before each
call, LangSmith tracing, one repair retry on invalid output, escalation model on request."""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

from ..budget import Budget, BudgetExceeded
from ..config import Settings
from ..db import Database, now_iso

log = logging.getLogger("enricher.llm")
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Permanent failure for this input (invalid output twice, refusal, no API key)."""


class LLMTransient(Exception):
    """Rate limit / server error: the job should retry later."""


@dataclass
class LLMResult:
    output: BaseModel
    model: str
    cached: bool
    input_tokens: int
    output_tokens: int
    cost_usd: float


class LLM:
    def __init__(self, settings: Settings, db: Database, budget: Budget):
        self.settings = settings
        self.db = db
        self.budget = budget
        self._client = None
        self.calls = 0
        self.cache_hits = 0
        self._effort_for: dict[str, str] = {}

    def _get_client(self):
        if self._client is not None:
            return self._client
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            raise LLMError("OPENAI_API_KEY is not set in .env")
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=key, max_retries=2, timeout=90)
        if os.getenv("LANGSMITH_API_KEY", "").strip():
            os.environ.setdefault("LANGSMITH_TRACING", "true")
            os.environ.setdefault("LANGSMITH_PROJECT", "contact-enricher")
            try:
                from langsmith.wrappers import wrap_openai

                client = wrap_openai(client)
            except Exception as exc:  # tracing is optional
                log.warning("LangSmith wrapper unavailable: %s", exc)
        self._client = client
        return client

    @staticmethod
    def _key(model: str, version: str, schema: Type[BaseModel], system: str, user: str) -> str:
        h = hashlib.sha256()
        for part in (model, version, schema.__name__, system, user):
            h.update(part.encode("utf-8", "replace"))
            h.update(b"\x00")
        return h.hexdigest()

    @staticmethod
    def estimate_tokens(text: str) -> int:
        return max(1, len(text) // 4)

    def _cost(self, model: str, inp: int, out: int) -> float:
        p = self.settings.price(model)
        return inp * p.input / 1_000_000 + out * p.output / 1_000_000

    async def complete(
        self, schema: Type[T], *, system: str, user: str, task: str, version: str, stage: str,
        entity_id: int | None = None, model: str | None = None, max_output_tokens: int | None = None,
    ) -> tuple[T, LLMResult]:
        model = model or self.settings.llm.default_model
        mot = max_output_tokens or self.settings.llm.max_output_tokens
        key = self._key(model, version, schema, system, user)
        row = await self.db.fetchone("SELECT response_json FROM llm_cache WHERE key=?", (key,))
        if row:
            try:
                out = schema.model_validate_json(row["response_json"])
                self.cache_hits += 1
                return out, LLMResult(out, model, True, 0, 0, 0.0)
            except ValidationError:
                pass  # schema changed without a version bump; re-ask

        est_in = self.estimate_tokens(system) + self.estimate_tokens(user) + 400
        await self.budget.check("openai", self._cost(model, est_in, mot))

        client = self._get_client()
        meta = {"stage": stage, "task": task, "entity_id": str(entity_id or "")}
        total_in = total_out = 0
        last_error = ""
        user_text = user
        for attempt in range(2):
            try:
                resp = await self._call(client, model, system, user_text, schema, mot, meta)
            except BudgetExceeded:
                raise
            except ValidationError as exc:
                # the SDK parsed the JSON but it did not fit the schema: pay (estimate), then one repair retry
                self.calls += 1
                await self.budget.record("openai", est_in + mot, self._cost(model, est_in, mot), stage, f"{model} {task} invalid-output")
                last_error = f"output did not match the schema ({exc.error_count()} field error(s))"
                user_text = user + "\n\nYour previous answer was invalid (" + last_error + "). Answer again, following the schema exactly."
                continue
            except Exception as exc:
                self._raise_mapped(exc)
            usage = getattr(resp, "usage", None)
            inp = int(getattr(usage, "input_tokens", 0) or 0)
            outp = int(getattr(usage, "output_tokens", 0) or 0)
            total_in += inp
            total_out += outp
            self.calls += 1
            cost = self._cost(model, inp, outp)
            await self.budget.record("openai", inp + outp, cost, stage, f"{model} {task}")
            parsed = getattr(resp, "output_parsed", None)
            status = getattr(resp, "status", "completed")
            if parsed is not None and status == "completed":
                await self.db.execute(
                    "INSERT OR REPLACE INTO llm_cache(key,model,response_json,created_at) VALUES(?,?,?,?)",
                    (key, model, parsed.model_dump_json(), now_iso()),
                )
                return parsed, LLMResult(parsed, model, False, total_in, total_out, self._cost(model, total_in, total_out))
            if status == "incomplete":
                last_error = "output truncated (max_output_tokens)"
                mot = min(mot * 2, 8000)
            else:
                last_error = "output did not match the schema"
                user_text = user + "\n\nYour previous answer was invalid (" + last_error + "). Answer again, following the schema exactly."
        raise LLMError(f"{task}: {last_error} after repair retry")

    _EFFORT_LADDER = ("none", "minimal", "low", "medium")

    async def _call(self, client, model, system, user, schema, mot, meta):
        """Call with the configured reasoning effort; if the model rejects that value, pick the lowest
        value it names as supported (gpt-5.4 wants 'none', gpt-5 wants 'minimal')."""
        import re

        effort = self._effort_for.get(model, self.settings.llm.reasoning_effort)
        kwargs = dict(model=model, instructions=system, input=user, text_format=schema,
                      max_output_tokens=mot, store=False, metadata=meta)
        try:
            if effort == "":
                return await client.responses.parse(**kwargs)
            return await client.responses.parse(reasoning={"effort": effort}, **kwargs)
        except Exception as exc:
            msg = str(exc)
            if "reasoning" not in msg.lower() and "effort" not in msg.lower() and "Unsupported value" not in msg:
                raise
            m = re.search(r"Supported values are:\s*(.+?)\.", msg)
            supported = [v.strip(" '\"") for v in m.group(1).replace(" and ", ",").split(",")] if m else []
            fallback = next((e for e in self._EFFORT_LADDER if e in supported), None) or (supported[0] if supported else None)
            if fallback is None or fallback == effort:
                log.info("model %s rejected reasoning effort %r; retrying without a reasoning parameter", model, effort)
                self._effort_for[model] = ""
                return await client.responses.parse(**kwargs)
            log.info("model %s rejected reasoning effort %r; using %r from now on", model, effort, fallback)
            self._effort_for[model] = fallback
            return await client.responses.parse(reasoning={"effort": fallback}, **kwargs)

    @staticmethod
    def _raise_mapped(exc: Exception):
        import openai

        if isinstance(exc, (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError, openai.InternalServerError)):
            raise LLMTransient(f"{type(exc).__name__}: {exc}") from exc
        if isinstance(exc, openai.AuthenticationError):
            raise LLMError(f"OpenAI authentication failed: {exc}") from exc
        if isinstance(exc, openai.BadRequestError):
            raise LLMError(f"OpenAI rejected the request: {exc}") from exc
        raise LLMTransient(f"{type(exc).__name__}: {exc}") from exc

    def trim(self, text: str, max_tokens: int | None = None) -> str:
        n = (max_tokens or self.settings.llm.max_input_tokens) * 4
        text = text or ""
        return text if len(text) <= n else text[:n]
