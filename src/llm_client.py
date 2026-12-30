"""Unified LLM client — Google AI Studio free tier (primary) + OpenRouter free (fallback).

Free-tier limits (Google AI Studio, 2026-12, per model):
    gemini-3.5-flash-lite / gemini-3.1-flash-lite — 15 RPM, 250K TPM, 500 RPD
    gemma-4-31b-it                               — 30 RPM,  16K TPM, 14400 RPD (лише короткі промпти)
OpenRouter free — 1000 req/day (резерв, коли Gemini вичерпав квоту або віддає 5xx).

Usage:
    from .llm_client import llm_completion, llm_completion_raw

    result = llm_completion(prompt, system_prompt=...)  # dict
    text = llm_completion_raw(prompt, system_prompt=...)  # str
"""
import datetime
import json
import re
import time
import logging
import threading

import requests

from .config import LLM_API_KEY, LLM_MODEL, GEMINI_API_KEY, GEMINI_MODELS

log = logging.getLogger(__name__)

# --- Gemini free-tier limits per model ---
GEMINI_LIMITS = {
    "gemini-3.5-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500, "max_prompt_tokens": None},
    "gemini-3.1-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500, "max_prompt_tokens": None},
    "gemma-4-31b-it": {"rpm": 30, "tpm": 16_000, "rpd": 14_400, "max_prompt_tokens": 12_000},
}
SAFETY = 0.9  # запас 10% від ліміту

class _RateLimiter:
    """Simple sliding window rate limiter (thread-safe)."""
    def __init__(self, max_per_minute: int):
        self.max_per_minute = max_per_minute
        self.window = 60
        self.timestamps: list[float] = []
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.time()
            self.timestamps = [t for t in self.timestamps if now - t < self.window]
            if len(self.timestamps) >= self.max_per_minute:
                oldest = self.timestamps[0]
                sleep_for = self.window - (now - oldest) + 0.5
                if sleep_for > 0:
                    log.info("Rate limit: sleeping %.1fs", sleep_for)
                    time.sleep(sleep_for)
            self.timestamps.append(time.time())


_openrouter_limiter = _RateLimiter(max_per_minute=10)


class _ModelQuota:
    """RPM + TPM + RPD для однієї моделі Gemini (потокобезпечно, на процес)."""

    def __init__(self, model: str, lim: dict):
        self.model = model
        self.rpm = max(1, int(lim["rpm"] * SAFETY))
        self.tpm = int(lim["tpm"] * SAFETY)
        self.rpd = int(lim["rpd"] * SAFETY)
        self.max_prompt_tokens = lim["max_prompt_tokens"]
        self.lock = threading.Lock()
        self.day = ""
        self.used_today = 0
        self.timestamps: list[float] = []        # виклики за останню хвилину (RPM)
        self.token_events: list[list] = []       # [ts, tokens] за останню хвилину (TPM)

    def _reset_day(self):
        today = datetime.date.today().isoformat()
        if self.day != today:
            self.day = today
            self.used_today = 0

    def fits(self, est_tokens: int) -> bool:
        """Чи підходить модель для такого промпту (Gemma не тягне довгі)."""
        if self.max_prompt_tokens and est_tokens > self.max_prompt_tokens:
            return False
        with self.lock:
            self._reset_day()
            return self.used_today < self.rpd

    def acquire(self, est_tokens: int) -> bool:
        """Дочекатись RPM/TPM і зарезервувати слот. False — денна квота вичерпана."""
        with self.lock:
            self._reset_day()
            if self.used_today >= self.rpd:
                log.warning("Gemini %s: денна квота вичерпана (%d/%d)", self.model, self.used_today, self.rpd)
                return False
            while True:
                now = time.time()
                self.timestamps = [t for t in self.timestamps if now - t < 60]
                self.token_events = [e for e in self.token_events if now - e[0] < 60]
                rpm_wait = 0.0
                if len(self.timestamps) >= self.rpm:
                    rpm_wait = 60 - (now - self.timestamps[0]) + 0.5
                tpm_wait = 0.0
                used = sum(e[1] for e in self.token_events)
                if self.token_events and used + est_tokens > self.tpm:
                    tpm_wait = 60 - (now - self.token_events[0][0]) + 0.5
                wait = max(rpm_wait, tpm_wait)
                if wait <= 0:
                    break
                log.info("Gemini %s: пауза %.1fs (RPM %d/%d, TPM %d/%d, промпт ~%d)",
                         self.model, wait, len(self.timestamps), self.rpm, used, self.tpm, est_tokens)
                time.sleep(min(wait, 60))
            self.used_today += 1
            now = time.time()
            self.timestamps.append(now)
            self.token_events.append([now, est_tokens])
            return True

    def record_tokens(self, actual_tokens: int):
        """Замінити оцінку останнього виклику на фактичний totalTokenCount."""
        if not actual_tokens:
            return
        with self.lock:
            if self.token_events:
                self.token_events[-1][1] = int(actual_tokens)


_quotas = {m: _ModelQuota(m, GEMINI_LIMITS.get(m, {"rpm": 15, "tpm": 250_000, "rpd": 500, "max_prompt_tokens": None}))
           for m in GEMINI_MODELS}

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def _estimate_tokens(prompt: str, system_prompt: str, max_tokens: int) -> int:
    """Груба оцінка: ~2.5 симв/токен для української + запас на відповідь."""
    return int((len(prompt or "") + len(system_prompt or "")) / 2.5) + min(max_tokens, 4000)


# --- Gemini ---

def _gemini_extract_text(candidate):
    parts = candidate.get("content", {}).get("parts", [])
    return "".join(p["text"] for p in parts if "text" in p and not p.get("thought"))


def _convert_messages_to_gemini_contents(messages: list[dict]) -> list[dict]:
    """Convert OpenRouter-style messages to Gemini contents format."""
    contents = []
    for msg in messages:
        role = msg.get("role", "user")
        text = msg.get("content", "")
        gemini_role = "model" if role == "assistant" else "user"
        contents.append({"role": gemini_role, "parts": [{"text": text}]})
    return contents


def _build_gemini_contents(system_prompt, user_prompt):
    contents = []
    if system_prompt:
        contents.append({"role": "user", "parts": [{"text": system_prompt}]})
        contents.append({"role": "model", "parts": [{"text": "OK, understood."}]})
    contents.append({"role": "user", "parts": [{"text": user_prompt}]})
    return contents


def _gemini_call(contents, model, api_key, max_tokens, temperature, timeout=120):
    """Google AI Studio generateContent. Returns (text, total_tokens)."""
    resp = requests.post(
        f"{GEMINI_BASE}/models/{model}:generateContent?key={api_key}",
        json={
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    text = _gemini_extract_text(data["candidates"][0])
    total = (data.get("usageMetadata") or {}).get("totalTokenCount")
    return text, total


# --- OpenRouter ---

def _openrouter_call(messages, model, api_key, max_tokens, temperature, timeout=120):
    """OpenRouter chat completions."""
    _openrouter_limiter.wait()
    resp = requests.post(
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/radacleaner",
            "X-Title": "Radacleaner",
        },
        json={"model": model, "messages": messages, "temperature": temperature, "max_output_tokens": max_tokens},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if "choices" not in data or not data["choices"]:
        raise RuntimeError(f"OpenRouter response missing 'choices': {str(data)[:300]}")
    return data["choices"][0]["message"]["content"]


def _parse_json(text):
    if not text:
        return None
    text = re.sub(r"```(?:json)?\s*", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]+\}", text)
        if m:
            return json.loads(m.group(0))
        return None


def _try_gemini(model, prompt, system_prompt, max_tokens, temperature, messages=None):
    """Один виклик Gemini з дотриманням квоти моделі. Returns text."""
    quota = _quotas.get(model)
    est = _estimate_tokens(prompt, system_prompt, max_tokens)
    if quota is None:
        quota = _quotas[model] = _ModelQuota(model, {"rpm": 15, "tpm": 250_000, "rpd": 500, "max_prompt_tokens": None})
    if not quota.fits(est):
        raise _SkipModel(f"{model}: промпт ~{est} ток. не влазить у TPM")
    if not quota.acquire(est):
        raise _SkipModel(f"{model}: денна квота вичерпана")

    log.info("LLM: trying gemini (%s)", model)
    contents = messages if messages else _build_gemini_contents(system_prompt, prompt)
    if contents and "parts" not in contents[0]:
        contents = _convert_messages_to_gemini_contents(contents)
    text, total = _gemini_call(contents, model, GEMINI_API_KEY, max_tokens, temperature)
    quota.record_tokens(total)
    return text


def _try_openrouter(prompt, system_prompt, max_tokens, temperature, model=None, messages=None):
    log.info("LLM: trying openrouter (%s)", model or LLM_MODEL)
    if messages:
        msgs = messages
    else:
        msgs = []
        if system_prompt:
            msgs.append({"role": "system", "content": system_prompt})
        msgs.append({"role": "user", "content": prompt})
    return _openrouter_call(msgs, model or LLM_MODEL, LLM_API_KEY, max_tokens, temperature)


class _SkipModel(Exception):
    """Модель недоступна для цього запиту (квота/розмір) — переходимо далі без ретраїв."""


def _complete(prompt, system_prompt, max_tokens, temperature, model=None, max_retries=3,
              messages=None, provider=None):
    """Спільна ланцюжкова логіка: Gemini-моделі за квотами → OpenRouter free."""
    attempts = []  # (kind, model_name)
    if provider == "openrouter":
        attempts = [("openrouter", model or LLM_MODEL)]
    elif provider and provider not in ("gemini",):
        attempts = [("gemini", provider)]
    else:
        if GEMINI_API_KEY:
            if model:
                attempts.append(("gemini", model))
            else:
                attempts += [("gemini", m) for m in GEMINI_MODELS]
        if LLM_API_KEY:
            attempts.append(("openrouter", model or LLM_MODEL))

    if not attempts:
        raise RuntimeError("No LLM API keys configured — set GEMINI_API_KEY or OPENROUTER_API_KEY in .env")

    last_exc = None
    for kind, name in attempts:
        if kind == "openrouter":
            if not LLM_API_KEY:
                continue
            for attempt in range(1, max_retries + 1):
                try:
                    return _try_openrouter(prompt, system_prompt, max_tokens, temperature, name, messages), name
                except requests.exceptions.HTTPError as e:
                    last_exc = e
                    status = getattr(e.response, "status_code", 0)
                    if status == 429:
                        wait = min(2 ** attempt * 3, 60)
                        try:
                            wait = max(wait, int(e.response.headers.get("retry-after", "0")))
                        except Exception:
                            pass
                        log.warning("LLM 429 from openrouter, retry %d/%d wait=%ds", attempt, max_retries, wait)
                        time.sleep(wait)
                        continue
                    if status >= 500:
                        log.warning("LLM %d from openrouter, retry %d/%d", status, attempt, max_retries)
                        time.sleep(2 ** attempt)
                        continue
                    log.error("LLM %d from openrouter, skipping: %s", status, str(e)[:200])
                    break
                except Exception as e:
                    last_exc = e
                    log.warning("LLM error from openrouter (attempt %d/%d): %s", attempt, max_retries, str(e)[:200])
                    time.sleep(2 ** attempt)
        else:
            if not GEMINI_API_KEY:
                continue
            for attempt in range(1, max_retries + 1):
                try:
                    return _try_gemini(name, prompt, system_prompt, max_tokens, temperature, messages), name
                except _SkipModel as e:
                    last_exc = e
                    log.info("LLM skip %s", e)
                    break
                except requests.exceptions.HTTPError as e:
                    last_exc = e
                    status = getattr(e.response, "status_code", 0)
                    if status == 429:
                        wait = min(2 ** attempt * 3, 30)
                        log.warning("LLM 429 from gemini %s, retry %d/%d wait=%ds", name, attempt, max_retries, wait)
                        time.sleep(wait)
                        continue
                    if status >= 500:
                        log.warning("LLM %d from gemini %s, retry %d/%d", status, name, attempt, max_retries)
                        time.sleep(2 ** attempt)
                        continue
                    log.error("LLM %d from gemini %s, skipping: %s", status, name, str(e)[:200])
                    break
                except Exception as e:
                    last_exc = e
                    log.warning("LLM error from gemini %s (attempt %d/%d): %s", name, attempt, max_retries, str(e)[:200])
                    time.sleep(2 ** attempt)

    raise last_exc or RuntimeError("All LLM providers failed")


def llm_completion(
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 4000,
    max_retries: int = 3,
    messages: list | None = None,
    provider: str | None = None,
) -> dict:
    """Unified LLM call with fallback. Returns parsed JSON."""
    text, used = _complete(prompt, system_prompt, max_tokens, temperature, model=model,
                           max_retries=max_retries, messages=messages, provider=provider)
    parsed = _parse_json(text)
    if parsed is not None:
        parsed.setdefault("model_used", used)
        return parsed
    log.warning("LLM response is not JSON: %s", (text or "")[:300])
    return {}


def llm_completion_raw(
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 4000,
    max_retries: int = 3,
    messages: list | None = None,
    provider: str | None = None,
) -> str:
    """Unified LLM call — returns raw text."""
    text, _ = _complete(prompt, system_prompt, max_tokens, temperature, model=model,
                        max_retries=max_retries, messages=messages, provider=provider)
    return text
