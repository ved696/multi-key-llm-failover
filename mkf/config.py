from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .models import KeyEntry
from .pool import normalize_entry

DEFAULT_COOLDOWN_MS = 60_000


def app_dir() -> Path:
    """Folder holding .env.local: next to the executable when frozen, otherwise the project root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Per-user folder for the desktop window's storage (keys and chats) and an optional .env.local."""
    base = os.environ.get("APPDATA") or os.path.join(str(Path.home()), ".config")
    # Keep the existing per-user store so upgrades retain local keys, chats and analytics.
    folder = Path(base) / "MultiKeyFailover"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def parse_dotenv(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


@dataclass
class Settings:
    env_pool: List[KeyEntry] = field(default_factory=list)
    default_cooldown_ms: int = DEFAULT_COOLDOWN_MS
    warnings: List[str] = field(default_factory=list)
    gateway_api_key: str = ""


def load_settings(directory: Optional[Path] = None, environ: Optional[Dict[str, str]] = None) -> Settings:
    """Priority: real environment variables, then .env.local, then .env (next to the app, then cwd)."""
    env = dict(os.environ if environ is None else environ)
    merged: Dict[str, str] = {}
    base = directory or app_dir()
    for folder in (Path.cwd(), base, data_dir()):
        for name in (".env", ".env.local"):
            path = folder / name
            if path.is_file():
                merged.update(parse_dotenv(path.read_text(encoding="utf-8", errors="replace")))
    merged.update(env)

    settings = Settings()
    settings.gateway_api_key = merged.get("LLM_GATEWAY_API_KEY", "").strip()
    try:
        seconds = float(merged.get("DEFAULT_COOLDOWN_SECONDS", ""))
        if seconds > 0:
            settings.default_cooldown_ms = int(seconds * 1000)
    except ValueError:
        pass

    raw = merged.get("LLM_POOL_JSON", "").strip()
    if raw:
        try:
            items = json.loads(raw)
            if not isinstance(items, list):
                raise ValueError("must be a JSON array")
            for i, item in enumerate(items):
                try:
                    entry = normalize_entry({**item, "id": f"env-{i + 1}"}, i)
                    entry.source = "env"
                    settings.env_pool.append(entry)
                except (ValueError, TypeError) as err:
                    settings.warnings.append(f"LLM_POOL_JSON entry {i + 1} ignored: {err}")
        except ValueError as err:
            settings.warnings.append(f"LLM_POOL_JSON ignored: {err}")
    return settings
