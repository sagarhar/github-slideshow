"""AI router: per-agent "provider:model" chain with fallback.

    resp = await ask("tally_accountant", prompt, system=..., json_mode=True)
    resp.data   # parsed JSON (json_mode)
    resp.model  # "gemini:gemini-2.0-flash" (last model actually used)

Providers: groq, gemini, openrouter, huggingface (cloud, need key) and ollama (local, skipped when not reachable).
Cloud prompts are masked (core.masking) when ai.mask_for_cloud is true. sensitive=True -> only ollama.
Tests monkeypatch `_call_provider(provider, model, payload) -> str` (async) and optionally `_ollama_up(url) -> bool`.
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from core.config import cfg
from core.db import now_iso
from core.masking import mask

PROVIDERS = ["groq", "gemini", "openrouter", "huggingface", "ollama"]
CLOUD = {"groq", "gemini", "openrouter", "huggingface"}
IMAGE_OK = {"gemini", "ollama", "openrouter"}
AUDIO_OK = {"gemini", "groq"}

GROQ_CHAT = "https://api.groq.com/openai/v1/chat/completions"
GROQ_AUDIO = "https://api.groq.com/openai/v1/audio/transcriptions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
HF_URL = "https://router.huggingface.co/v1/chat/completions"

DEFAULT_CHAIN = ["groq:llama-3.3-70b-versatile", "gemini:gemini-2.0-flash", "ollama:qwen2.5:7b"]
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"

# provider -> {"last_ok": iso|None, "last_error": str|None, "last_model": str|None}
_status: dict[str, dict[str, Any]] = {p: {"last_ok": None, "last_error": None, "last_model": None} for p in PROVIDERS}
_ollama_cache: dict[str, tuple[float, bool]] = {}


class AIUnavailable(Exception):
    """Whole chain failed or no provider configured."""


@dataclass
class AIResponse:
    text: str
    model: str            # "provider:model"
    provider: str
    data: Any | None = None


# ----------------------------------------------------------------------------- helpers

def parse_json_loose(text: str) -> Any:
    """Parse JSON from LLM output: strips ```json fences, else finds first {...} or [...]. Raises ValueError."""
    if text is None:
        raise ValueError("empty")
    if not isinstance(text, str):
        return text
    s = text.strip()
    fence = re.search(r"```(?:json|JSON)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        pass
    dec = json.JSONDecoder()
    starts = [i for i, ch in enumerate(s) if ch in "{["]
    for i in starts:
        try:
            obj, _ = dec.raw_decode(s[i:])
            return obj
        except ValueError:
            continue
    raise ValueError("no JSON found in AI output")


def _key(provider: str) -> str:
    return (cfg(f"ai.keys.{provider}", "") or "").strip()


def _ollama_url() -> str:
    return (cfg("ai.ollama_url", "http://localhost:11434") or "http://localhost:11434").rstrip("/")


def _configured(provider: str) -> bool:
    if provider == "ollama":
        return bool(cfg("ai.ollama_url"))
    return bool(_key(provider))


def _split(item: str) -> tuple[str, str]:
    provider, _, model = str(item).partition(":")
    return provider.strip().lower(), model.strip()


def _ok(provider: str, model: str) -> None:
    st = _status.setdefault(provider, {})
    st.update(last_ok=now_iso(), last_error=None, last_model=model)


def _err(provider: str, msg: str) -> None:
    st = _status.setdefault(provider, {})
    st["last_error"] = f"{now_iso()} {msg}"[:300]


def providers_status() -> list[dict]:
    out = []
    for p in PROVIDERS:
        st = _status.get(p, {})
        out.append({"provider": p, "configured": _configured(p), "last_ok": st.get("last_ok"),
                    "last_error": st.get("last_error"), "last_model": st.get("last_model")})
    return out


async def _ollama_up(url: str) -> bool:
    """Reachability check (2s connect timeout), cached 30s."""
    now = time.monotonic()
    hit = _ollama_cache.get(url)
    if hit and now - hit[0] < 30:
        return hit[1]
    ok = False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=2.0)) as c:
            r = await c.get(url + "/api/tags")
            ok = r.status_code < 500
    except Exception:
        ok = False
    _ollama_cache[url] = (now, ok)
    return ok


# ----------------------------------------------------------------------------- provider calls

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _openai_messages(payload: dict, with_images: bool) -> list[dict]:
    msgs = []
    if payload.get("system"):
        msgs.append({"role": "system", "content": payload["system"]})
    images = payload.get("images") or []
    if with_images and images:
        content: list[dict] = [{"type": "text", "text": payload.get("prompt", "")}]
        for data, mime in images:
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{_b64(data)}"}})
        msgs.append({"role": "user", "content": content})
    else:
        msgs.append({"role": "user", "content": payload.get("prompt", "")})
    return msgs


async def _openai_compatible(url: str, key: str, model: str, payload: dict, extra_headers: dict | None = None) -> str:
    body: dict[str, Any] = {"model": model, "messages": _openai_messages(payload, True), "temperature": 0.1}
    if payload.get("json_mode"):
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}", **(extra_headers or {})}
    async with httpx.AsyncClient(timeout=payload.get("timeout", 60)) as c:
        r = await c.post(url, json=body, headers=headers)
        if r.status_code == 400 and "response_format" in body:   # some models reject json mode
            body.pop("response_format")
            r = await c.post(url, json=body, headers=headers)
        r.raise_for_status()
        j = r.json()
    return j["choices"][0]["message"]["content"] or ""


async def _groq(model: str, payload: dict) -> str:
    key = _key("groq")
    audio = payload.get("audio")
    if audio or "whisper" in model:
        if not audio:
            raise ValueError("whisper model needs audio")
        data, mime = audio
        ext = (mime.split("/")[-1].split(";")[0] or "ogg").replace("mpeg", "mp3")
        wmodel = model if "whisper" in model else "whisper-large-v3"
        async with httpx.AsyncClient(timeout=payload.get("timeout", 60)) as c:
            r = await c.post(GROQ_AUDIO, headers={"Authorization": f"Bearer {key}"},
                             data={"model": wmodel, "response_format": "json"},
                             files={"file": (f"audio.{ext}", data, mime)})
            r.raise_for_status()
            return r.json().get("text", "")
    return await _openai_compatible(GROQ_CHAT, key, model, payload)


async def _gemini(model: str, payload: dict) -> str:
    parts: list[dict] = [{"text": payload.get("prompt", "")}]
    for data, mime in payload.get("images") or []:
        parts.append({"inline_data": {"mime_type": mime, "data": _b64(data)}})
    if payload.get("audio"):
        data, mime = payload["audio"]
        parts.append({"inline_data": {"mime_type": mime, "data": _b64(data)}})
    body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}],
                            "generationConfig": {"temperature": 0.1}}
    if payload.get("system"):
        body["systemInstruction"] = {"parts": [{"text": payload["system"]}]}
    if payload.get("json_mode"):
        body["generationConfig"]["responseMimeType"] = "application/json"
    url = GEMINI_URL.format(model=model) + "?key=" + _key("gemini")
    async with httpx.AsyncClient(timeout=payload.get("timeout", 60)) as c:
        r = await c.post(url, json=body)
        r.raise_for_status()
        j = r.json()
    cands = j.get("candidates") or []
    if not cands:
        raise ValueError(f"gemini: no candidates ({j.get('promptFeedback')})")
    return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))


async def _ollama(model: str, payload: dict) -> str:
    msgs = []
    if payload.get("system"):
        msgs.append({"role": "system", "content": payload["system"]})
    user: dict[str, Any] = {"role": "user", "content": payload.get("prompt", "")}
    if payload.get("images"):
        user["images"] = [_b64(d) for d, _ in payload["images"]]
    msgs.append(user)
    body: dict[str, Any] = {"model": model, "messages": msgs, "stream": False, "options": {"temperature": 0.1}}
    if payload.get("json_mode"):
        body["format"] = "json"
    async with httpx.AsyncClient(timeout=httpx.Timeout(payload.get("timeout", 60), connect=2.0)) as c:
        r = await c.post(_ollama_url() + "/api/chat", json=body)
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")


async def _call_provider(provider: str, model: str, payload: dict) -> str:
    """payload = {system, prompt, json_mode, images, audio, timeout}. Returns raw text."""
    if provider == "groq":
        return await _groq(model, payload)
    if provider == "gemini":
        return await _gemini(model, payload)
    if provider == "openrouter":
        return await _openai_compatible(OPENROUTER_URL, _key("openrouter"), model, payload,
                                        {"HTTP-Referer": "http://localhost", "X-Title": "AI CA Office"})
    if provider == "huggingface":
        return await _openai_compatible(HF_URL, _key("huggingface"), model, payload)
    if provider == "ollama":
        return await _ollama(model, payload)
    raise ValueError(f"unknown provider {provider}")


# ----------------------------------------------------------------------------- main entry

def _excluded(provider: str, model: str, exclude: list[str]) -> bool:
    full = f"{provider}:{model}"
    for e in exclude:
        if not e:
            continue
        if e == full or e == model:
            return True
    return False


async def ask(agent: str, prompt: str, *, system: str = "", json_mode: bool = False,
              images: list[tuple[bytes, str]] | None = None,
              audio: tuple[bytes, str] | None = None,
              sensitive: bool = False,
              exclude_models: list[str] | None = None,
              timeout: float = 60) -> AIResponse:
    chain = list(cfg(f"ai.chains.{agent}") or cfg("ai.chains.office_manager") or DEFAULT_CHAIN)
    if sensitive and not any(_split(i)[0] == "ollama" for i in chain):
        chain.append(f"ollama:{cfg('ai.ollama_model', DEFAULT_OLLAMA_MODEL)}")
    exclude = list(exclude_models or [])
    errors: list[str] = []
    tried = 0
    for item in chain:
        provider, model = _split(item)
        if provider not in PROVIDERS or not model:
            errors.append(f"{item}: bad chain item")
            continue
        if sensitive and provider != "ollama":
            continue
        if _excluded(provider, model, exclude):
            continue
        if images and provider not in IMAGE_OK:
            continue
        if audio and provider not in AUDIO_OK:
            continue
        if not images and not audio and provider == "groq" and "whisper" in model:
            continue
        if provider == "ollama":
            if not await _ollama_up(_ollama_url()):
                _err(provider, "not reachable")
                errors.append(f"{item}: not reachable")
                continue
        elif not _key(provider):
            errors.append(f"{item}: no key")
            continue
        sys_txt, user_txt = system or "", prompt or ""
        if provider in CLOUD and cfg("ai.mask_for_cloud", True):
            sys_txt, user_txt = mask(sys_txt), mask(user_txt)
        payload = {"system": sys_txt, "prompt": user_txt, "json_mode": json_mode,
                   "images": images, "audio": audio, "timeout": timeout}
        tried += 1
        try:
            text = await _call_provider(provider, model, payload)
        except Exception as e:  # noqa: BLE001 - any provider failure -> next in chain
            msg = f"{type(e).__name__}: {e}"
            _err(provider, msg)
            errors.append(f"{item}: {msg}"[:200])
            continue
        data = None
        if json_mode:
            try:
                data = parse_json_loose(text)
            except ValueError as e:
                _err(provider, f"bad JSON: {e}")
                errors.append(f"{item}: bad JSON")
                continue
        _ok(provider, model)
        return AIResponse(text=text or "", model=f"{provider}:{model}", provider=provider, data=data)
    reason = "no AI provider configured/reachable" if tried == 0 else "all AI providers failed"
    raise AIUnavailable(f"{agent}: {reason}; " + "; ".join(errors[-5:]))
