"""Key pool engine: ordering, failure classification, cooldowns and failover orchestration."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Callable, Dict, Iterator, List, Optional, Set

from .models import KeyEntry, UpstreamError, now_ms
from .providers import ProviderStream, get_provider
from .redact import redact

DEFAULT_COOLDOWN_MS = 60_000
TRANSIENT_COOLDOWN_MS = 15_000
MAX_COOLDOWN_MS = 24 * 60 * 60 * 1000

# Quota wording on a 429 without Retry-After means "out of budget", not "slow down".
QUOTA_RE = re.compile(
    r"insufficient[_\s-]?quota|exceeded your current quota|quota|credit|billing|payment|token limit|usage limit|out of (credits|tokens)|balance", re.I)
# Some providers (e.g. Anthropic) report an empty balance as HTTP 400/403.
BILLING_RE = re.compile(r"credit balance|insufficient|quota|billing|payment|out of credits", re.I)


# ----------------------------------------------------------------- pool helpers

def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def ordered_pool(pool: List[KeyEntry]) -> List[KeyEntry]:
    return sorted(pool, key=lambda k: k.priority)


def effective_status(key: KeyEntry, now: Optional[int] = None) -> str:
    """A cooldown whose deadline has passed counts as healthy again."""
    now = now_ms() if now is None else now
    if key.status == "cooldown" and (key.cooldown_until or 0) <= now:
        return "healthy"
    return key.status


def is_available(key: KeyEntry, now: Optional[int] = None) -> bool:
    return key.enabled and bool(key.api_key) and effective_status(key, now) == "healthy"


def next_candidate(pool: List[KeyEntry], tried: Set[str], now: Optional[int] = None) -> Optional[KeyEntry]:
    return next((k for k in ordered_pool(pool) if k.id not in tried and is_available(k, now)), None)


def earliest_retry_ms(pool: List[KeyEntry], now: Optional[int] = None) -> Optional[int]:
    now = now_ms() if now is None else now
    waits = [k.cooldown_until - now for k in pool
             if k.enabled and k.status == "cooldown" and (k.cooldown_until or 0) > now]
    return min(waits) if waits else None


def reset_statuses(pool: List[KeyEntry]) -> List[KeyEntry]:
    return [replace(k, status="healthy", cooldown_until=None, last_error=None) for k in pool]


# ------------------------------------------------------------ failure classification

@dataclass
class Classification:
    kind: str                  # rate_limit | quota | transient | timeout | auth | bad_request | unknown
    status: str                # resulting key status
    cooldown_ms: Optional[int]
    message: str
    http_status: Optional[int] = None


def classify_failure(err: BaseException, default_cooldown_ms: int = DEFAULT_COOLDOWN_MS,
                     secrets: Optional[List[str]] = None) -> Classification:
    """Policy:
    429                -> cooldown (Retry-After or default); exhausted when it reads as a quota error
    402 / billing text -> exhausted (needs manual reset)
    408, 5xx, timeouts, network drops -> short cooldown
    401 / 403          -> error (invalid key) with a diagnostic
    400 / 404 / 422    -> error (bad request, model or URL) with a diagnostic
    """
    secrets = secrets or []
    up = err if isinstance(err, UpstreamError) else None
    status = up.status if up else None
    raw = str(err)
    text = f"{up.body if up else ''} {raw}"

    def clamp(ms: int) -> int:
        return min(max(ms, 1000), MAX_COOLDOWN_MS)

    def result(kind: str, key_status: str, cooldown: Optional[int], message: str) -> Classification:
        return Classification(kind, key_status, cooldown, redact(message, secrets)[:300], status)

    if up and up.timeout:
        return result("timeout", "cooldown", TRANSIENT_COOLDOWN_MS, raw)
    if up and up.network:
        return result("transient", "cooldown", TRANSIENT_COOLDOWN_MS, raw)
    if status == 429:
        if up.retry_after_ms is None and QUOTA_RE.search(text):
            return result("quota", "exhausted", None, raw)
        return result("rate_limit", "cooldown", clamp(up.retry_after_ms if up.retry_after_ms is not None else default_cooldown_ms), raw)
    if status == 402:
        return result("quota", "exhausted", None, raw)
    if status is not None and (status == 408 or status >= 500):
        return result("transient", "cooldown", clamp(up.retry_after_ms or TRANSIENT_COOLDOWN_MS), raw)
    if status in (401, 403):
        if status == 403 and BILLING_RE.search(text):
            return result("quota", "exhausted", None, raw)
        return result("auth", "error", None, f"Authentication failed - check this API key. ({raw})")
    if status in (400, 404, 413, 422):
        if BILLING_RE.search(text):
            return result("quota", "exhausted", None, raw)
        return result("bad_request", "error", None, f"Request rejected - check the model name and base URL. ({raw})")
    return result("unknown", "error", None, raw)


def apply_failure(key: KeyEntry, c: Classification, now: int) -> KeyEntry:
    return replace(
        key, status=c.status,
        cooldown_until=None if c.cooldown_ms is None else now + c.cooldown_ms,
        last_error=c.message, requests=key.requests + 1, failovers=key.failovers + 1,
    )


# ------------------------------------------------------------------ orchestration

def _unavailable_message(pool: List[KeyEntry], failures: List[dict], now: int) -> str:
    if not any(k.enabled for k in pool):
        return "No enabled API keys. Open the key manager to add or enable a key."
    parts = []
    if failures:
        parts.append(f"All {len(failures)} attempted key(s) failed. Last error: {failures[-1]['message']}")
    else:
        parts.append("No healthy keys are available.")
    wait = earliest_retry_ms(pool, now)
    parts.append(f"The next key recovers in about {math.ceil(wait / 1000)}s." if wait is not None
                 else "Fix or reset keys marked exhausted or error in the key manager.")
    return " ".join(parts)


def run_with_failover(pool: List[KeyEntry], messages: List[Dict[str, str]],
                      cooldown_ms: int = DEFAULT_COOLDOWN_MS, stream: Optional[ProviderStream] = None,
                      now: Optional[Callable[[], int]] = None) -> Iterator[dict]:
    """Runs one chat turn against the pool in priority order and yields UI events.

    On a failure the key is marked (cooldown / exhausted / error), a `failover` event is emitted and the
    next key receives the SAME full message history. If a stream breaks after output started, a `reset`
    event tells the UI to discard the partial text so two answers are never spliced together.
    Closing this generator (user pressed Stop) closes the upstream connection and is not a key failure.
    """
    clock = now or now_ms
    work = [replace(k) for k in pool]
    tried: Set[str] = set()
    failures: List[dict] = []
    input_tokens = estimate_tokens("\n".join(m["content"] for m in messages))

    while True:
        key = next_candidate(work, tried, clock())
        if key is None:
            yield {"type": "error", "message": _unavailable_message(work, failures, clock())}
            return
        tried.add(key.id)
        index = next(i for i, k in enumerate(work) if k.id == key.id)
        yield {"type": "attempt", "keyId": key.id, "label": key.label, "provider": key.provider, "model": key.model}

        produced = ""
        inner = (stream or get_provider(key.kind))(key, messages)
        try:
            for chunk in inner:
                produced += chunk
                yield {"type": "delta", "text": chunk}
        except Exception as err:  # GeneratorExit (Stop) is a BaseException and passes through
            c = classify_failure(err, cooldown_ms, [key.api_key])
            updated = apply_failure(key, c, clock())
            updated.estimated_tokens += input_tokens + estimate_tokens(produced)
            work[index] = updated
            note = {"keyId": key.id, "label": key.label, "provider": key.provider, "model": key.model,
                    "kind": c.kind, "message": c.message}
            if c.http_status is not None:
                note["httpStatus"] = c.http_status
            failures.append(note)
            yield {"type": "pool", "patch": updated.patch()}
            if produced:
                yield {"type": "reset"}
            yield {"type": "failover", "note": note, "hasNext": next_candidate(work, tried, clock()) is not None}
            continue
        else:
            updated = replace(key, status="healthy", cooldown_until=None, last_error=None,
                              requests=key.requests + 1,
                              estimated_tokens=key.estimated_tokens + input_tokens + estimate_tokens(produced))
            work[index] = updated
            yield {"type": "pool", "patch": updated.patch()}
            yield {"type": "done", "keyId": key.id, "label": key.label, "provider": key.provider, "model": key.model}
            return
        finally:
            close = getattr(inner, "close", None)
            if close:
                close()


def check_key(entry: KeyEntry, stream: Optional[ProviderStream] = None,
             cooldown_ms: int = DEFAULT_COOLDOWN_MS) -> dict:
    """Sends a tiny prompt and stops after the first text chunk. Does not count toward usage."""
    import time
    started = time.time()
    inner = (stream or get_provider(entry.kind))(entry, [{"role": "user", "content": "Reply with the single word: OK"}])
    try:
        for chunk in inner:
            if chunk:
                break
        healthy = replace(entry, status="healthy", cooldown_until=None, last_error=None)
        return {"ok": True, "latencyMs": int((time.time() - started) * 1000), "message": "Key works.", "patch": healthy.patch()}
    except Exception as err:
        c = classify_failure(err, cooldown_ms, [entry.api_key])
        failed = apply_failure(entry, c, now_ms())
        failed.requests, failed.failovers = entry.requests, entry.failovers
        return {"ok": False, "latencyMs": int((time.time() - started) * 1000), "message": c.message, "patch": failed.patch()}
    finally:
        close = getattr(inner, "close", None)
        if close:
            close()
