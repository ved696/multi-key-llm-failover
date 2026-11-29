from __future__ import annotations

import re
from typing import Iterable

_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"gsk_[A-Za-z0-9]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{8,}", re.I),
]
_KEYVALUE = re.compile(r"""(api[_-]?key["']?\s*[:=]\s*["']?)[^"'\s,}]{6,}""", re.I)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Strip known secrets and common key shapes before text is shown or logged."""
    out = text
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "[redacted]")
    for p in _PATTERNS:
        out = p.sub("[redacted]", out)
    return _KEYVALUE.sub(lambda m: m.group(1) + "[redacted]", out)


def mask_key(key: str) -> str:
    if not key:
        return ""
    return "••••" if len(key) <= 8 else f"{key[:3]}••••{key[-4:]}"
