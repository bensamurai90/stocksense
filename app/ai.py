"""Server-side AI explanations through OpenRouter's chat completions API.

Why server-side: an API key in browser JavaScript can be read by any visitor.
The browser only ever receives finished text; prompts are built here from our
own data, so the key can't be used as a general-purpose chatbot.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any

from . import config
from .cache import ttl_cache

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You explain Indian and global market data to beginner retail investors. "
    "Write in plain, friendly language. Use only the data in the user's message; you have no news, "
    "filings or live information beyond it. Never recommend buying or selling. "
    "If asked about anything unrelated to the stock or market data given, say you can only help with that."
)


class AIUnavailableError(Exception):
    """The server has no API key configured."""


class AIError(Exception):
    """The AI call failed; the message is safe to show to users."""


class RateLimitedError(Exception):
    """Too many AI requests."""


# ---------------------------------------------------------------------------
# Spending guards
# ---------------------------------------------------------------------------


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            if len(self._hits) > 10_000:  # forget idle visitors so memory stays bounded
                for k in [k for k, v in self._hits.items() if not v]:
                    del self._hits[k]
            return True


per_visitor = SlidingWindowLimiter(config.AI_RATE_PER_IP, 600)
upstream_calls = SlidingWindowLimiter(config.AI_GLOBAL_PER_HOUR, 3600)


def check_visitor(ip: str) -> None:
    if not per_visitor.allow(ip):
        raise RateLimitedError("Too many AI requests from your connection. Try again in a few minutes.")


# ---------------------------------------------------------------------------
# OpenRouter call
# ---------------------------------------------------------------------------


def configured() -> bool:
    return bool(config.OPENROUTER_API_KEY)


def _extract_text(data: dict[str, Any]) -> tuple[str, str | None]:
    choice = (data.get("choices") or [{}])[0]
    if choice.get("error"):
        raise AIError(f"The AI provider returned an error: {choice['error'].get('message', 'unknown')}")
    content = (choice.get("message") or {}).get("content") or ""
    if isinstance(content, list):  # some providers return content parts
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return content.strip(), choice.get("finish_reason")


def _post(body: dict[str, Any]) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "X-OpenRouter-Title": "SamjhoMarket",
    }
    if config.SITE_URL:
        headers["HTTP-Referer"] = config.SITE_URL
    req = urllib.request.Request(config.OPENROUTER_URL, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=config.AI_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode())


def _error_message(err: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(err.read().decode())
        return str((payload.get("error") or {}).get("message") or payload)[:300]
    except Exception:
        return f"HTTP {err.code}"


REASONING_OFF = {"effort": "none"}
# Only used if a model refuses to switch reasoning off. Nemotron ignored this budget in
# production (it spent the whole max_tokens thinking), so nothing asks for it by choice.
REASONING_LIGHT = {"max_tokens": 700, "exclude": True}
TRUNCATED_NOTE = "\n\n*(This answer was cut short. Ask again for the rest.)*"


def trim_to_last_sentence(text: str) -> str:
    """Cut a truncated answer back to its last complete sentence or line."""
    best = -1
    for end in (". ", ".\n", "! ", "?\n", "? ", "!\n", ")\n"):
        best = max(best, text.rfind(end))
    if text.rstrip().endswith((".", "!", "?")):
        best = max(best, len(text.rstrip()) - 1)
    if best < len(text) * 0.4:  # nothing sensible to cut back to
        return text.rstrip()
    return text[: best + 1].rstrip()


def _complete_uncached(prompt: str, max_tokens: int, reasoning: dict[str, Any]) -> str:
    if not configured():
        raise AIUnavailableError("AI explanations aren't set up on this server yet.")
    if not upstream_calls.allow("global"):
        raise RateLimitedError("The site has reached its hourly limit for AI explanations. Try again later.")

    body: dict[str, Any] = {
        "model": config.OPENROUTER_MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.3,
        # Reasoning tokens count against max_tokens, so callers that enable it pass a bigger budget.
        "reasoning": dict(reasoning),
    }
    for attempt in (1, 2):
        try:
            data = _post(body)
        except urllib.error.HTTPError as err:
            msg = _error_message(err)
            # If the model rejects the reasoning setting, retry once with the other one.
            if attempt == 1 and err.code == 400 and "reason" in msg.lower():
                fallback = REASONING_LIGHT if body["reasoning"] == REASONING_OFF else REASONING_OFF
                log.info("Model rejected reasoning=%s (%s); retrying with %s", body["reasoning"], msg, fallback)
                body["reasoning"] = dict(fallback)
                continue
            log.warning("OpenRouter HTTP %s: %s", err.code, msg)
            if err.code in (401, 403):
                raise AIError("The AI service rejected this server's API key.") from None
            if err.code == 402:
                raise AIError("The AI account is out of credits.") from None
            if err.code == 429:
                raise AIError("The AI service is busy right now. Try again in a minute.") from None
            raise AIError("The AI service returned an error. Try again in a minute.") from None
        except (urllib.error.URLError, TimeoutError) as err:
            log.warning("OpenRouter unreachable: %s", err)
            raise AIError("The AI service didn't respond. Try again in a minute.") from None

        text, finish = _extract_text(data)
        usage = data.get("usage") or {}
        log.info(
            "OpenRouter answer: finish_reason=%s completion_tokens=%s reasoning_tokens=%s",
            finish,
            usage.get("completion_tokens"),
            (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        )
        if text and finish != "length":
            return text
        log.warning(
            "OpenRouter answer %s (finish_reason=%s, reasoning=%s)",
            "cut off" if text else "empty",
            finish,
            body["reasoning"],
        )
        # Hit the length limit: ask once more with reasoning off and more room,
        # rather than show half an answer.
        if attempt == 1 and finish == "length":
            body["reasoning"] = dict(REASONING_OFF)
            body["max_tokens"] = int(max_tokens * 1.5)
            continue
        if text:  # still cut off after the retry: end at the last full sentence and say so
            return trim_to_last_sentence(text) + TRUNCATED_NOTE
        raise AIError("The AI returned an empty answer. Try again.")
    raise AIError("The AI service returned an error. Try again in a minute.")


@ttl_cache(config.CACHE_TTL_AI, maxsize=512)
def complete(prompt: str, max_tokens: int = config.AI_MAX_TOKENS) -> str:
    """Answer for a prompt. Identical prompts within CACHE_TTL_AI reuse the answer (errors are not cached)."""
    return _complete_uncached(prompt, max_tokens, REASONING_OFF)
