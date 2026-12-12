"""LLM client with failover. Every call returns a schema-validated pydantic object, whichever model answers.

Providers are tried in order (settings llm.providers, or llm.routes.<task> for one task):
  openai      the paid primary: Responses API + Structured Outputs, budget-capped, LangSmith-traced
  others      any OpenAI-compatible endpoint (Ollama on this laptop by default; Groq / Gemini / OpenRouter
              etc. when you add a key): chat.completions with a JSON schema (or JSON mode + the schema in the
              prompt), validated with the same pydantic model, one repair retry.
A provider that times out, rate-limits, runs out of credit, fails auth or hits our budget cap is marked down
for a while (shared through the meta table, so every agent skips it) and the call moves to the next one.
Results are cached per model in llm_cache."""
from __future__ import annotations

import asyncio
import hashlib
import json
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


class ProviderDown(Exception):
    """This provider cannot serve now (quota, auth, timeout, connection, budget); try the next one."""

    def __init__(self, provider: str, reason: str, minutes: float):
        super().__init__(f"{provider}: {reason}")
        self.provider, self.reason, self.minutes = provider, reason, minutes


class LLM:
    def __init__(self, settings: Settings, db: Database, budget: Budget):
        self.settings = settings
        self.db = db
        self.budget = budget
        self._client = None
        self.calls = 0
        self.cache_hits = 0
        self._effort_for: dict[str, str] = {}
        self._compat: dict[str, object] = {}       # provider name -> AsyncOpenAI client
        self._sems: dict[str, asyncio.Semaphore] = {}
        self.used: dict[str, int] = {}             # provider -> calls answered (this process)

    def _get_client(self):
        if self._client is not None:
            return self._client
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            raise ProviderDown("openai", "OPENAI_API_KEY is not set in .env", 60 * 24)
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
        """Answer with the first provider in this task's route that is up. Raises LLMTransient when every
        provider is down (the job retries later), LLMError when the input itself cannot be answered."""
        route = self.settings.llm.routes.get(task) or [p.name for p in self.settings.llm.providers]
        errors: list[str] = []
        for name in route:
            prov = self.settings.llm.provider(name)
            if prov is None or not prov.enabled or not prov.usable():
                continue
            if await self._is_down(name):
                errors.append(f"{name}: down")
                continue
            try:
                if name == "openai":
                    out, res = await self._openai(schema, system=system, user=user, task=task, version=version, stage=stage,
                                                  entity_id=entity_id, model=model, max_output_tokens=max_output_tokens)
                else:
                    out, res = await self._compat_call(prov, schema, system=system, user=user, task=task, version=version,
                                                       stage=stage, max_output_tokens=max_output_tokens)
                self.used[name] = self.used.get(name, 0) + 1
                return out, res
            except ProviderDown as exc:
                await self._mark_down(name, exc.reason, exc.minutes)
                errors.append(str(exc))
            except LLMTransient as exc:
                await self._mark_down(name, str(exc), self.settings.llm.down_minutes_transient)
                errors.append(f"{name}: {exc}")
        raise LLMTransient("no LLM available for " + task + ": " + "; ".join(errors)[:600])

    # -- provider health, shared by every agent through the meta table -----------------------------------
    async def _is_down(self, name: str) -> bool:
        until = await self.db.get_meta(f"llm:down:{name}")
        return bool(until and until > now_iso())

    async def _mark_down(self, name: str, reason: str, minutes: float) -> None:
        from datetime import timedelta

        from ..db import utcnow

        until = (utcnow() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        await self.db.set_meta(f"llm:down:{name}", until)
        await self.db.set_meta(f"llm:down_reason:{name}", reason[:300])
        log.warning("LLM provider %s is down until %s (%s); falling back", name, until, reason[:160])

    # -- OpenAI-compatible providers (Ollama, Groq, Gemini, OpenRouter, ...) -------------------------------
    def _compat_client(self, prov):
        c = self._compat.get(prov.name)
        if c is None:
            from openai import AsyncOpenAI

            key = os.getenv(prov.api_key_env, "").strip() if prov.api_key_env else ""
            c = AsyncOpenAI(base_url=prov.base_url, api_key=key or "none", max_retries=0, timeout=prov.timeout_s)
            self._compat[prov.name] = c
            self._sems[prov.name] = asyncio.Semaphore(max(1, prov.max_concurrent))
        return c

    async def _compat_call(self, prov, schema: Type[T], *, system: str, user: str, task: str, version: str, stage: str,
                           max_output_tokens: int | None) -> tuple[T, LLMResult]:
        import openai
        from openai.lib._pydantic import to_strict_json_schema

        key = self._key(prov.model, version, schema, system, user)
        row = await self.db.fetchone("SELECT response_json FROM llm_cache WHERE key=?", (key,))
        if row:
            try:
                out = schema.model_validate_json(row["response_json"])
                self.cache_hits += 1
                return out, LLMResult(out, prov.model, True, 0, 0, 0.0)
            except ValidationError:
                pass
        client = self._compat_client(prov)
        json_schema = to_strict_json_schema(schema)
        sys_text = system
        if prov.structured == "json_schema":
            fmt = {"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": json_schema, "strict": True}}
        else:  # json_object: JSON mode plus the schema spelled out in the instructions
            fmt = {"type": "json_object"}
            sys_text = system + "\n\nReply with ONLY a JSON object that follows this JSON Schema exactly:\n" + json.dumps(json_schema)
        user_text = user
        last = ""
        for attempt in range(2):
            try:
                async with self._sems[prov.name]:
                    resp = await client.chat.completions.create(
                        model=prov.model, messages=[{"role": "system", "content": sys_text}, {"role": "user", "content": user_text}],
                        response_format=fmt, temperature=0, max_tokens=max_output_tokens or self.settings.llm.max_output_tokens)
            except (openai.APIConnectionError, openai.APITimeoutError) as exc:
                raise ProviderDown(prov.name, f"{type(exc).__name__}: {exc}", self.settings.llm.down_minutes_transient) from exc
            except openai.RateLimitError as exc:
                raise ProviderDown(prov.name, f"rate limited / out of quota: {exc}", self.settings.llm.down_minutes_quota) from exc
            except (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError) as exc:
                raise ProviderDown(prov.name, f"{type(exc).__name__}: {exc}", self.settings.llm.down_minutes_quota) from exc
            except openai.InternalServerError as exc:
                raise ProviderDown(prov.name, f"server error: {exc}", self.settings.llm.down_minutes_transient) from exc
            except openai.BadRequestError as exc:
                if prov.structured == "json_schema" and "response_format" in str(exc).lower():
                    log.info("%s rejected json_schema; using JSON mode from now on", prov.name)
                    prov.structured = "json_object"
                    return await self._compat_call(prov, schema, system=system, user=user, task=task, version=version,
                                                   stage=stage, max_output_tokens=max_output_tokens)
                raise LLMError(f"{prov.name} rejected the request: {exc}") from exc
            self.calls += 1
            usage = getattr(resp, "usage", None)
            inp = int(getattr(usage, "prompt_tokens", 0) or 0)
            outp = int(getattr(usage, "completion_tokens", 0) or 0)
            await self.budget.record(f"llm:{prov.name}", inp + outp, 0.0, stage, f"{prov.model} {task}")
            text = (resp.choices[0].message.content or "").strip() if resp.choices else ""
            text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            try:
                out = schema.model_validate_json(text)
            except ValidationError as exc:
                last = f"output did not match the schema ({exc.error_count()} field error(s))"
                user_text = user + "\n\nYour previous answer was invalid (" + last + "). Answer again with JSON that follows the schema exactly."
                continue
            await self.db.execute("INSERT OR REPLACE INTO llm_cache(key,model,response_json,created_at) VALUES(?,?,?,?)",
                                  (key, prov.model, out.model_dump_json(), now_iso()))
            return out, LLMResult(out, prov.model, False, inp, outp, 0.0)
        raise LLMError(f"{task} via {prov.name}: {last} after repair retry")

    async def _openai(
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
        try:
            await self.budget.check("openai", self._cost(model, est_in, mot))
        except BudgetExceeded as exc:
            # our own cap: OpenAI is "out of credit" until the day/month rolls over
            raise ProviderDown("openai", str(exc), self.settings.llm.down_minutes_budget) from exc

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

    def _raise_mapped(self, exc: Exception):
        import openai

        cfg = self.settings.llm
        if isinstance(exc, openai.RateLimitError):
            body = str(exc).lower()
            if "insufficient_quota" in body or "billing" in body or "quota" in body:
                raise ProviderDown("openai", f"out of credit: {exc}", cfg.down_minutes_quota) from exc
            raise ProviderDown("openai", f"rate limited: {exc}", cfg.down_minutes_transient) from exc
        if isinstance(exc, (openai.APITimeoutError, openai.APIConnectionError, openai.InternalServerError)):
            raise ProviderDown("openai", f"{type(exc).__name__}: {exc}", cfg.down_minutes_transient) from exc
        if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
            raise ProviderDown("openai", f"key rejected: {exc}", cfg.down_minutes_quota) from exc
        if isinstance(exc, openai.BadRequestError):
            raise LLMError(f"OpenAI rejected the request: {exc}") from exc
        raise LLMTransient(f"{type(exc).__name__}: {exc}") from exc

    def trim(self, text: str, max_tokens: int | None = None) -> str:
        n = (max_tokens or self.settings.llm.max_input_tokens) * 4
        text = text or ""
        return text if len(text) <= n else text[:n]
