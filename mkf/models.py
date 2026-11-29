from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

KINDS = ("openai-compatible", "anthropic", "mock")
STATUSES = ("healthy", "cooldown", "exhausted", "error")


def now_ms() -> int:
    return int(time.time() * 1000)


class UpstreamError(Exception):
    """A provider failure. Adapters raise this; the router classifies it."""

    def __init__(self, message: str, *, status: Optional[int] = None, body: str = "",
                 retry_after_ms: Optional[int] = None, network: bool = False, timeout: bool = False):
        super().__init__(message)
        self.status = status
        self.body = body
        self.retry_after_ms = retry_after_ms
        self.network = network
        self.timeout = timeout


@dataclass
class KeyEntry:
    id: str
    label: str
    provider: str          # preset id such as "groq", or "custom"
    kind: str              # one of KINDS
    base_url: str
    model: str
    api_key: str
    priority: int = 1      # lower = tried first
    enabled: bool = True
    status: str = "healthy"
    cooldown_until: Optional[int] = None   # epoch ms
    last_error: Optional[str] = None
    requests: int = 0
    estimated_tokens: int = 0
    failovers: int = 0
    source: str = "browser"  # "env" keys keep their secret on the server

    def patch(self, include_model: bool = False) -> dict:
        """Status fields the browser merges back into its saved pool."""
        patch = {
            "id": self.id,
            "status": self.status,
            "cooldownUntil": self.cooldown_until,
            "lastError": self.last_error,
            "usageStats": {
                "requests": self.requests,
                "estimatedTokens": self.estimated_tokens,
                "failovers": self.failovers,
            },
        }
        if include_model:
            patch["model"] = self.model
        return patch

    def to_dict(self, include_secret: bool = True) -> dict:
        d = self.patch()
        d.update({
            "label": self.label, "provider": self.provider, "kind": self.kind,
            "baseUrl": self.base_url, "model": self.model,
            "apiKey": self.api_key if include_secret else "",
            "priority": self.priority, "enabled": self.enabled, "source": self.source,
        })
        return d
