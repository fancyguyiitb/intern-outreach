"""Minimal OpenAI Chat Completions client (JSON replies). No SDK needed."""
from __future__ import annotations

import json
import logging

import httpx

from . import config

log = logging.getLogger("applier.llm")
URL = "https://api.openai.com/v1/chat/completions"
_working_model: str | None = None


def available() -> bool:
    return bool(config.OPENAI_API_KEY)


def ask_json(system: str, user: str, timeout: float = 120) -> dict:
    """Send one prompt, get a JSON object back. Falls back through models if the configured one is unknown."""
    global _working_model
    if not available():
        raise RuntimeError("OPENAI_API_KEY is not set in .env")
    models = [_working_model] if _working_model else [config.OPENAI_MODEL] + [m for m in config.OPENAI_FALLBACK_MODELS if m != config.OPENAI_MODEL]
    last_err = None
    for model in models:
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        try:
            r = httpx.post(URL, json=body, timeout=timeout, headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"})
        except httpx.HTTPError as e:
            last_err = e
            continue
        if r.status_code == 404 or (r.status_code == 400 and "model" in r.text.lower() and "does not exist" in r.text.lower()):
            last_err = RuntimeError(f"model {model} unavailable")
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"OpenAI error {r.status_code}: {r.text[:300]}")
        _working_model = model
        content = r.json()["choices"][0]["message"]["content"]
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            start, end = content.find("{"), content.rfind("}")
            return json.loads(content[start : end + 1])
    raise RuntimeError(f"no OpenAI model worked: {last_err}")
