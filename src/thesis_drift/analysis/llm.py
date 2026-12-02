"""OpenAI client: strict JSON-schema calls with timeout and bounded validation retries (ANALYTICAL_SPEC §9).

The API key is read from OPENAI_API_KEY, else from the last non-empty line of token.txt in the working
directory. It is never logged, printed or included in exception messages.

Billing exhaustion (OpenAI error code insufficient_quota) is not retryable: it sets QUOTA_EXHAUSTED and every
later call in the process fails immediately without contacting the API. Transient rate limits and connection
errors get bounded backoff. The SDK's own retries are disabled so every HTTP request is counted here.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("thesis_drift.llm")

DEFAULT_MODEL = "gpt-5.5"
TIMEOUT_S = 90
MAX_RETRIES = 2


class LLMError(RuntimeError):
    pass


class QuotaExhausted(LLMError):
    """The account has no credits (insufficient_quota). Stop all further calls in this process."""


QUOTA_EXHAUSTED = threading.Event()
BACKOFF_S = (5, 15)


def _is_quota(e: Exception) -> bool:
    codes = {getattr(e, "code", None)}
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        codes.add(body.get("code"))
        if isinstance(body.get("error"), dict):
            codes.add(body["error"].get("code"))
    return "insufficient_quota" in codes or "no credits remaining" in str(e).lower()


def _is_transient(e: Exception) -> bool:
    name = type(e).__name__
    status = getattr(e, "status_code", None)
    return name in ("RateLimitError", "APIConnectionError", "APITimeoutError") or (status is not None and status >= 500)


_usage_lock = threading.Lock()
USAGE = {"calls": 0, "failed_calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0,
         "reasoning_tokens": 0}
# USD per 1M tokens (input, cached input, output incl. reasoning); OpenAI gpt-5.5 model page, 2026-11-12.
PRICES = {"gpt-5.5": (5.00, 0.50, 30.00)}


def _record_usage(resp) -> None:
    u = getattr(resp, "usage", None)
    with _usage_lock:
        USAGE["calls"] += 1
        if u is None:
            return
        USAGE["prompt_tokens"] += getattr(u, "prompt_tokens", 0) or 0
        USAGE["completion_tokens"] += getattr(u, "completion_tokens", 0) or 0
        pdet = getattr(u, "prompt_tokens_details", None)
        USAGE["cached_tokens"] += (getattr(pdet, "cached_tokens", 0) or 0) if pdet else 0
        det = getattr(u, "completion_tokens_details", None)
        USAGE["reasoning_tokens"] += (getattr(det, "reasoning_tokens", 0) or 0) if det else 0


def usage_summary() -> str:
    with _usage_lock:
        u = dict(USAGE)
    price = PRICES.get(model_name())
    cost = ""
    if price:
        fresh = u["prompt_tokens"] - u["cached_tokens"]
        usd = (fresh * price[0] + u["cached_tokens"] * price[1] + u["completion_tokens"] * price[2]) / 1e6
        cost = f"; estimated cost ${usd:.2f}"
    return (f"model {model_name()}: {u['calls']} successful API calls, {u['failed_calls']} failed; "
            f"{u['prompt_tokens']} input tokens ({u['cached_tokens']} cached), {u['completion_tokens']} output "
            f"tokens (of which {u['reasoning_tokens']} reasoning){cost}")


def model_name() -> str:
    return os.environ.get("THESIS_DRIFT_MODEL", DEFAULT_MODEL)


def _api_key() -> str | None:
    key = os.environ.get("OPENAI_API_KEY")
    if key:
        return key.strip()
    p = Path("token.txt")
    if p.exists():
        lines = [ln.strip() for ln in p.read_text().splitlines() if ln.strip()]
        return lines[-1] if lines else None
    return None


def make_client():
    key = _api_key()
    if not key:
        raise LLMError("no OpenAI API key configured (OPENAI_API_KEY or token.txt)")
    from openai import OpenAI
    return OpenAI(api_key=key, timeout=TIMEOUT_S, max_retries=0)


def _scrub(msg: str) -> str:
    key = _api_key()
    if key and key in msg:
        msg = msg.replace(key, "[redacted]")
    return msg


def call_json(client, system: str, user: str, schema: dict, schema_name: str,
              check: Callable[[dict], list[str]] | None = None, retries: int = MAX_RETRIES) -> dict:
    """Call the model with a strict JSON schema. `check` returns rejection errors; those trigger a retry
    with the errors sent back. Raises LLMError after the retries are exhausted."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last_err = "unknown"
    for attempt in range(retries + 1):
        if QUOTA_EXHAUSTED.is_set():
            raise QuotaExhausted("OpenAI credits exhausted earlier in this run; call not attempted")
        try:
            resp = client.chat.completions.create(
                model=model_name(),
                messages=messages,
                response_format={"type": "json_schema",
                                 "json_schema": {"name": schema_name, "strict": True, "schema": schema}},
            )
            _record_usage(resp)
            content = resp.choices[0].message.content or ""
            data = json.loads(content)
        except json.JSONDecodeError as e:
            last_err = f"output was not valid JSON: {e}"
            content = None
        except Exception as e:  # network, API, timeout
            last_err = _scrub(f"{type(e).__name__}: {e}")
            with _usage_lock:
                USAGE["failed_calls"] += 1
            log.warning("LLM call failed (attempt %d): %s", attempt + 1, last_err)
            if _is_quota(e):
                QUOTA_EXHAUSTED.set()
                raise QuotaExhausted(f"insufficient_quota: {last_err[:200]}")
            if _is_transient(e) and attempt < retries:
                time.sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
            continue
        else:
            errors = check(data) if check else []
            if not errors:
                return data
            last_err = "; ".join(errors)
        log.info("LLM output rejected (attempt %d): %s", attempt + 1, last_err[:500])
        if content is not None:
            messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content":
                         "Your previous answer was rejected for these reasons. Fix them and answer again with the "
                         "full JSON object.\n- " + last_err.replace("; ", "\n- ")})
    raise LLMError(f"model output unusable after {retries + 1} attempts: {last_err[:300]}")


def strip_for_openai(schema: dict) -> dict:
    """Copy of a JSON schema without keywords OpenAI strict mode may reject ($schema, $id, title, format)."""
    drop = {"$schema", "$id", "title", "format"}
    if isinstance(schema, dict):
        return {k: strip_for_openai(v) for k, v in schema.items() if k not in drop}
    if isinstance(schema, list):
        return [strip_for_openai(v) for v in schema]
    return schema
