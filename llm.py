"""Shared LLM plumbing: OpenAI-compatible Chat Completions over plain HTTPS (no SDK needed).

Claude is used through the official anthropic SDK in brain.py / game.py; this module
lets ELIX run on an OpenAI key (sk-proj-...) OR any OpenAI-compatible endpoint - Groq
(gsk_...), OpenRouter, Together, a local gateway - through the very same code path.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

import httpx

OPENAI_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
_models = [os.getenv("ELIX_OPENAI_MODEL", "gpt-4.1"), "gpt-4o", "gpt-5-mini", "gpt-4o-mini"]

# Groq: free, fast, OpenAI-compatible. These are the chat models this key can use; gpt-oss-120b is the
# smart one, 20b is quicker, qwen is a backup. Override with ELIX_GROQ_MODEL="a,b,c" (first that works wins).
GROQ_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
_groq_models = [m.strip() for m in os.getenv(
    "ELIX_GROQ_MODEL", "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b").split(",") if m.strip()]

# Cloudflare in front of Groq 403s the default python user-agent, so always send a browser-like one.
_UA = os.getenv("ELIX_HTTP_UA", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ElixAssistant/1.0")


def openai_key() -> str | None:
    k = os.getenv("OPENAI_API_KEY", "").strip()
    if not k or k.startswith("sk-admin"):
        return None
    # A custom endpoint (Groq, OpenRouter, Together, a local gateway...) uses its own key format (e.g. gsk_...),
    # so accept any key there. For the real OpenAI endpoint, still require an sk- key.
    if "api.openai.com" not in OPENAI_URL:
        return k
    return k if k.startswith("sk-") else None


def groq_key() -> str | None:
    return os.getenv("GROQ_API_KEY", "").strip() or None


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"][:1000],
                                              "parameters": t["input_schema"]}} for t in tools]


def _model_missing(status: int, text: str) -> bool:
    t = text.lower()
    return status in (400, 403, 404) and "model" in t and any(
        s in t for s in ("not exist", "not found", "access", "decommission", "deprecat", "unsupported"))


class _Limited(Exception):
    """Every model was rate-limited or refused the size; .wait = shortest suggested pause in seconds (or None)."""

    def __init__(self, text: str, wait: float | None):
        super().__init__(f"no model could take this request: {text[:300]}")
        self.wait = wait


MAX_WAIT = 20   # seconds we'll pause once for a rate limit before handing over to the next brain


def _retry_wait(headers, text: str) -> float | None:
    """How long the provider asks us to wait: Retry-After header, or 'try again in 1m7.5s' in the message."""
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    if m := re.search(r"try again in (?:(\d+)m(?!s))?(?:([\d.]+)(ms|s))?", text):
        if m.group(1) or m.group(2):
            return int(m.group(1) or 0) * 60 + float(m.group(2) or 0) / (1000 if m.group(3) == "ms" else 1)
    return None


def _refused(status: int, headers, text: str, model: str, models: list[str], waits: list[float]) -> None:
    """Note why a model refused so the caller can try the next one; raise if no other model would help."""
    if _model_missing(status, text):
        if model in models and len(models) > 1:
            models.remove(model)      # really gone: never try it again. A rate limit never reorders the list.
        return
    if status == 413:
        return                        # too big for this model's limit; waiting won't help, another model might
    if status == 429:
        if (w := _retry_wait(headers, text)) is not None:
            waits.append(w)
        return
    if status == 400 and re.search(r"tool_use_failed|tool call validation|failed to call a function", text, re.I):
        return                        # this model fumbled the tool call; another may manage it
    raise RuntimeError(f"LLM {status}: {text[:300]}")


async def openai_events(messages: list[dict], tools: list[dict] | None = None, *, url=None, key=None, models=None):
    """Stream a chat completion. Yields ("text", str) chunks, then ("calls", [{id,name,args}])."""
    for last_try in (False, True):
        try:
            async for ev in _events_once(messages, tools, url, key, models):
                yield ev
            return
        except _Limited as e:   # only raised before anything was streamed, so a retry can't repeat itself
            if last_try or e.wait is None or e.wait > MAX_WAIT:
                raise
            await asyncio.sleep(e.wait + 0.5)


async def _events_once(messages, tools, url, key, models):
    url = url or OPENAI_URL
    key = key or openai_key()
    models = models if models is not None else _models
    headers = {"Authorization": f"Bearer {key}", "User-Agent": _UA}
    last, waits = "", []
    for model in list(dict.fromkeys(models)):
        body = {"model": model, "messages": messages, "stream": True}
        if tools:
            body["tools"] = tools
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10)) as c:
            async with c.stream("POST", f"{url}/chat/completions", headers=headers, json=body) as r:
                if r.status_code != 200:
                    last = (await r.aread()).decode(errors="replace")
                    _refused(r.status_code, r.headers, last, model, models, waits)
                    continue  # fall to the next model (then the next brain)
                calls: dict[int, dict] = {}
                async for line in r.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("error"):
                        raise RuntimeError(f"LLM stream error: {str(chunk['error'])[:300]}")
                    if not chunk.get("choices"):
                        continue
                    delta = chunk["choices"][0].get("delta") or {}
                    if delta.get("content"):
                        yield ("text", delta["content"])
                    for tc in delta.get("tool_calls") or []:
                        call = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                        call["id"] = tc.get("id") or call["id"]
                        fn = tc.get("function") or {}
                        call["name"] += fn.get("name") or ""
                        call["args"] += fn.get("arguments") or ""
                yield ("calls", list(calls.values()))
                return
    raise _Limited(last, min(waits) if waits else None)


def openai_chat(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 1500,
                *, url=None, key=None, models=None) -> dict:
    """Blocking, non-streaming call. Returns the assistant message dict.
    max_tokens includes a reasoning model's hidden thinking, so very small values can come back empty."""
    url = url or OPENAI_URL
    key = key or openai_key()
    models = models if models is not None else _models
    headers = {"Authorization": f"Bearer {key}", "User-Agent": _UA}
    for last_try in (False, True):
        last, waits = "", []
        for model in list(dict.fromkeys(models)):
            body = {"model": model, "messages": messages, "max_completion_tokens": max_tokens}
            if tools:
                body["tools"] = tools
            r = httpx.post(f"{url}/chat/completions", headers=headers, json=body, timeout=90)
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]
            last = r.text
            _refused(r.status_code, r.headers, last, model, models, waits)
        wait = min(waits) if waits else None
        if last_try or wait is None or wait > MAX_WAIT:
            raise _Limited(last, wait)
        time.sleep(wait + 0.5)


def groq_events(messages: list[dict], tools: list[dict] | None = None):
    return openai_events(messages, tools, url=GROQ_URL, key=groq_key(), models=_groq_models)


def groq_chat(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 1500) -> dict:
    return openai_chat(messages, tools, max_tokens, url=GROQ_URL, key=groq_key(), models=_groq_models)


def image_part(b64_jpeg: str) -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}}
