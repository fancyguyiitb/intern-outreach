"""Minimal OpenAI Chat Completions client (JSON replies). No SDK needed.

Every call is traced to LangSmith when LANGSMITH_API_KEY is set in .env: one "llm" run per request with
the model name and token usage, so LangSmith shows the cost per call, per trace and per project.
Prompt and reply text are hidden by default (they contain contacts' names and emails); set
LANGSMITH_LOG_CONTENT=true to log them in full.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import nullcontext

import httpx

from . import config

log = logging.getLogger("applier.llm")
URL = "https://api.openai.com/v1/chat/completions"
_working_model: str | None = None
# one pooled, thread-safe client: keeps TLS connections alive across calls (faster than a new one each time)
_http = httpx.Client(timeout=120, limits=httpx.Limits(max_connections=16, max_keepalive_connections=8))

# ----------------------------- LangSmith ----------------------------- #
# Pasting LANGSMITH_API_KEY into .env is enough: tracing switches on unless LANGSMITH_TRACING=false.
if os.getenv("LANGSMITH_API_KEY") and os.getenv("LANGSMITH_TRACING", "").strip().lower() not in ("false", "0", "no"):
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ.setdefault("LANGSMITH_PROJECT", "intern-outreach")
LOG_CONTENT = os.getenv("LANGSMITH_LOG_CONTENT", "false").strip().lower() in ("1", "true", "yes")


def _hide(text: object) -> str:
    return f"<{len(str(text))} chars hidden: set LANGSMITH_LOG_CONTENT=true to log text>"


def _trace_inputs(inputs: dict) -> dict:
    body = dict(inputs.get("body") or {})
    if not LOG_CONTENT:
        body["messages"] = [{"role": m.get("role"), "content": _hide(m.get("content", ""))} for m in body.get("messages", [])]
    return {"messages": body.get("messages", []), "model": body.get("model"), "response_format": body.get("response_format")}


def _trace_outputs(outputs: dict) -> dict:
    out = dict(outputs or {})
    if not LOG_CONTENT and out.get("choices"):
        out["choices"] = [
            {**c, "message": {**c.get("message", {}), "content": _hide(c.get("message", {}).get("content", ""))}}
            for c in out["choices"]
        ]
    return out


try:
    from langsmith import traceable as _traceable
except ImportError:  # langsmith not installed: no tracing, everything else works
    _traceable = None


def _usage_metadata(usage: dict) -> dict:
    """OpenAI usage -> LangSmith usage_metadata (what its cost calculation reads)."""
    meta = {
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
    }
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if cached:
        meta["input_token_details"] = {"cache_read": cached}
    if reasoning:
        meta["output_token_details"] = {"reasoning": reasoning}
    return meta


class ModelUnavailable(RuntimeError):
    pass


def _chat(body: dict, timeout: float) -> dict:
    """One Chat Completions request. Returns the OpenAI response plus usage_metadata for LangSmith."""
    r = _http.post(URL, json=body, timeout=timeout, headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"})
    if r.status_code == 404 or (r.status_code == 400 and "model" in r.text.lower() and "does not exist" in r.text.lower()):
        raise ModelUnavailable(f"model {body['model']} unavailable")
    if r.status_code >= 400:
        raise RuntimeError(f"OpenAI error {r.status_code}: {r.text[:300]}")
    data = r.json()
    data["usage_metadata"] = _usage_metadata(data.get("usage") or {})
    return data


if _traceable is not None:
    _chat = _traceable(  # type: ignore[assignment]
        run_type="llm", name="openai.chat", process_inputs=_trace_inputs, process_outputs=_trace_outputs,
    )(_chat)


def span(name: str, tags: list[str] | None = None, **metadata):
    """Parent span around one or more calls (e.g. 'write_email'), so LangSmith groups cost by purpose.
    Only the metadata (style, kind, ...) is recorded, never the content. No-op without LangSmith."""
    if _traceable is None or os.getenv("LANGSMITH_TRACING", "").lower() != "true":
        return nullcontext()
    from langsmith import trace

    return trace(name, run_type="chain", metadata=metadata, tags=tags or [])


def available() -> bool:
    return bool(config.OPENAI_API_KEY)


def ask_json(system: str, user: str, timeout: float = 120) -> dict:
    """Send one prompt, get a JSON object back. Falls back through models if the configured one is unknown."""
    global _working_model
    if not available():
        raise RuntimeError("OPENAI_API_KEY is not set in .env")
    models = [_working_model] if _working_model else [config.OPENAI_MODEL] + [m for m in config.OPENAI_FALLBACK_MODELS if m != config.OPENAI_MODEL]
    last_err: Exception | None = None
    for model in models:
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        extra = {"langsmith_extra": {"metadata": {"ls_provider": "openai", "ls_model_name": model}}} if _traceable else {}
        try:
            data = _chat(body, timeout, **extra)
        except ModelUnavailable as e:
            last_err = e
            continue
        except httpx.HTTPError as e:
            last_err = e
            continue
        _working_model = model
        content = data["choices"][0]["message"]["content"]
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            start, end = content.find("{"), content.rfind("}")
            return json.loads(content[start : end + 1])
    raise RuntimeError(f"no OpenAI model worked: {last_err}")
