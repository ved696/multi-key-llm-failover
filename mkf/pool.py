from __future__ import annotations

import re
import uuid
from dataclasses import replace
from typing import Any, List, Optional, Tuple

from .models import KINDS, STATUSES, KeyEntry
from .presets import get_preset


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _num(v: Any, default: int) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def normalize_entry(raw: Any, index: int = 0) -> KeyEntry:
    """Validate and fill defaults for any untrusted entry. Raises ValueError on bad input."""
    if not isinstance(raw, dict):
        raise ValueError("Entry must be an object")
    provider = _str(raw.get("provider")).strip() or "custom"
    preset = get_preset(provider)
    kind = raw.get("kind") if raw.get("kind") in KINDS else (preset["kind"] if preset else "openai-compatible")
    base_url = (_str(raw.get("baseUrl")) or (preset["baseUrl"] if preset else "")).strip()
    model = (_str(raw.get("model")) or (preset["model"] if preset else "")).strip()
    if not model:
        raise ValueError("Model is required")
    if kind != "mock" and not re.match(r"^https?://\S+$", base_url, re.I):
        raise ValueError("Base URL must start with http:// or https://")
    stats = raw.get("usageStats") if isinstance(raw.get("usageStats"), dict) else {}
    cooldown = raw.get("cooldownUntil")
    return KeyEntry(
        id=_str(raw.get("id")) or f"key_{uuid.uuid4().hex[:12]}",
        label=_str(raw.get("label")).strip() or f"{preset['name'] if preset else provider} / {model}",
        provider=provider,
        kind=kind,
        base_url=base_url,
        model=model,
        api_key=_str(raw.get("apiKey")).strip(),
        priority=_num(raw.get("priority"), index + 1),
        enabled=raw.get("enabled") is not False,
        status=raw.get("status") if raw.get("status") in STATUSES else "healthy",
        cooldown_until=int(cooldown) if isinstance(cooldown, (int, float)) and not isinstance(cooldown, bool) else None,
        last_error=_str(raw.get("lastError")) or None,
        requests=_num(stats.get("requests"), 0),
        estimated_tokens=_num(stats.get("estimatedTokens"), 0),
        failovers=_num(stats.get("failovers"), 0),
        source="env" if raw.get("source") == "env" else "browser",
    )


def parse_chat_request(body: Any) -> Tuple[List[dict], List[KeyEntry], Optional[int]]:
    """Returns (messages, pool, cooldown_ms). Raises ValueError with a user-facing message."""
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object.")
    raw_messages = body.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages or len(raw_messages) > 500:
        raise ValueError("messages must be a non-empty array (max 500).")
    messages: List[dict] = []
    for m in raw_messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            raise ValueError("Each message needs a role (user|assistant) and string content.")
        if m["content"].strip():
            messages.append({"role": m["role"], "content": m["content"]})
    if not messages or messages[-1]["role"] != "user":
        raise ValueError("The last message must be a non-empty user message.")
    raw_pool = body.get("pool")
    if not isinstance(raw_pool, list) or len(raw_pool) > 100:
        raise ValueError("pool must be an array (max 100 keys).")
    try:
        pool = [normalize_entry(r, i) for i, r in enumerate(raw_pool)]
    except ValueError as err:
        raise ValueError(f"Invalid pool entry: {err}") from None
    cd = body.get("cooldownMs")
    cooldown = None
    if isinstance(cd, (int, float)) and not isinstance(cd, bool):
        cooldown = int(min(max(cd, 1000), 86_400_000))
    return messages, pool, cooldown


def hydrate_env_keys(pool: List[KeyEntry], env_pool: List[KeyEntry]) -> List[KeyEntry]:
    """Fill server-held settings and secrets into entries flagged as env-sourced."""
    env = {k.id: k for k in env_pool}
    out = []
    for k in pool:
        if k.source != "env":
            out.append(k)
            continue
        e = env.get(k.id)
        out.append(replace(k, api_key="") if e is None else
                   replace(k, kind=e.kind, base_url=e.base_url, model=e.model, api_key=e.api_key))
    return out
