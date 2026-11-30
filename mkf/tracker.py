"""Local, per-install request history for the analytics screen."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List


class Tracker:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT, started_at INTEGER NOT NULL,
                latency_ms INTEGER NOT NULL, status TEXT NOT NULL, client_ip TEXT NOT NULL,
                client_app TEXT NOT NULL, model TEXT NOT NULL, provider TEXT NOT NULL,
                attempts INTEGER NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                ttfb_ms INTEGER NOT NULL, failovers TEXT NOT NULL, error TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS api_models (
                key_id TEXT NOT NULL, model TEXT NOT NULL, PRIMARY KEY (key_id, model))""")
            db.execute("""CREATE TABLE IF NOT EXISTS blocked_api_models (
                model TEXT PRIMARY KEY)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, row: Dict[str, Any]) -> None:
        with self.lock, self._connect() as db:
            db.execute("""INSERT INTO calls
                (started_at,latency_ms,status,client_ip,client_app,model,provider,attempts,input_tokens,output_tokens,ttfb_ms,failovers,error)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                row["startedAt"], row["latencyMs"], row["status"], row["clientIp"], row["clientApp"],
                row["model"], row["provider"], row["attempts"], row["inputTokens"], row["outputTokens"],
                row["ttfbMs"], json.dumps(row["failovers"]), row["error"]))

    def recent(self, limit: int = 5000) -> List[dict]:
        with self.lock, self._connect() as db:
            rows = db.execute("SELECT * FROM calls ORDER BY started_at DESC, id DESC LIMIT ?", (max(1, min(limit, 10000)),)).fetchall()
        return [{"id": r["id"], "startedAt": r["started_at"], "latencyMs": r["latency_ms"], "status": r["status"],
                 "clientIp": r["client_ip"], "clientApp": r["client_app"], "model": r["model"], "provider": r["provider"],
                 "attempts": r["attempts"], "inputTokens": r["input_tokens"], "outputTokens": r["output_tokens"],
                 "ttfbMs": r["ttfb_ms"], "failovers": json.loads(r["failovers"]), "error": r["error"]} for r in rows]

    def ensure_api_models(self, keys: List[Any]) -> None:
        """Keep configured model choices available until the provider catalog is refreshed."""
        key_ids = [k.id for k in keys]
        with self.lock, self._connect() as db:
            if key_ids:
                marks = ",".join("?" for _ in key_ids)
                db.execute(f"DELETE FROM api_models WHERE key_id NOT IN ({marks})", key_ids)
            else:
                db.execute("DELETE FROM api_models")
            db.executemany("INSERT OR IGNORE INTO api_models (key_id, model) VALUES (?, ?)",
                           [(k.id, k.model) for k in keys if k.model])

    def replace_api_models(self, key_models: Dict[str, List[str]]) -> None:
        with self.lock, self._connect() as db:
            ids = list(key_models)
            if ids:
                marks = ",".join("?" for _ in ids)
                db.execute(f"DELETE FROM api_models WHERE key_id IN ({marks})", ids)
            db.executemany("INSERT OR IGNORE INTO api_models (key_id, model) VALUES (?, ?)",
                           [(key_id, model) for key_id, models in key_models.items() for model in models[:2000]
                            if model and len(model) <= 300])

    def api_model_rows(self, keys: List[Any]) -> List[dict]:
        by_id = {k.id: k for k in keys}
        with self.lock, self._connect() as db:
            rows = db.execute("SELECT key_id, model FROM api_models ORDER BY model, key_id").fetchall()
            blocked = {r["model"] for r in db.execute("SELECT model FROM blocked_api_models").fetchall()}
        grouped: Dict[str, dict] = {}
        for row in rows:
            key = by_id.get(row["key_id"])
            if not key or not key.api_key:
                continue
            item = grouped.setdefault(row["model"], {"id": row["model"], "providers": set(), "keyIds": set(), "keyCount": 0, "available": False})
            item["providers"].add(key.provider)
            item["keyIds"].add(key.id)
            item["keyCount"] += 1
            item["available"] = item["available"] or key.enabled
        return [{**item, "providers": sorted(item["providers"]), "keyIds": sorted(item["keyIds"]), "enabled": model not in blocked}
                for model, item in sorted(grouped.items())]

    def api_model_key_ids(self, model: str) -> List[str]:
        with self.lock, self._connect() as db:
            if db.execute("SELECT 1 FROM blocked_api_models WHERE model = ?", (model,)).fetchone():
                return []
            rows = db.execute("SELECT key_id FROM api_models WHERE model = ?", (model,)).fetchall()
        return [r["key_id"] for r in rows]

    def blocked_api_models(self) -> set:
        with self.lock, self._connect() as db:
            rows = db.execute("SELECT model FROM blocked_api_models").fetchall()
        return {r["model"] for r in rows}

    def set_api_model_enabled(self, model: str, enabled: bool) -> None:
        with self.lock, self._connect() as db:
            if enabled:
                db.execute("DELETE FROM blocked_api_models WHERE model = ?", (model,))
            else:
                db.execute("INSERT OR IGNORE INTO blocked_api_models (model) VALUES (?)", (model,))


def request_row(messages, events, started, client_ip="127.0.0.1", client_app="", cancelled=False):
    from .router import estimate_tokens
    attempts = [e for e in events if e.get("type") == "attempt"]
    done = next((e for e in reversed(events) if e.get("type") == "done"), None)
    errors = [e for e in events if e.get("type") == "error"]
    fails = [e["note"] for e in events if e.get("type") == "failover"]
    output = ""; ttfb = 0
    for e in events:
        if e.get("type") == "delta":
            if not ttfb: ttfb = int((time.time() - started) * 1000)
            output += e.get("text", "")
        elif e.get("type") == "reset":
            output = ""; ttfb = 0
    last = done or (attempts[-1] if attempts else {})
    status = "success" if done else "cancelled" if cancelled else "error"
    return {"startedAt": int(started * 1000), "latencyMs": int((time.time() - started) * 1000), "status": status,
            "clientIp": client_ip, "clientApp": client_app[:160], "model": last.get("model", ""),
            "provider": last.get("provider", "unknown"), "attempts": len(attempts),
            "inputTokens": estimate_tokens("\n".join(m.get("content", "") for m in messages)),
            "outputTokens": estimate_tokens(output), "ttfbMs": ttfb, "failovers": fails,
            "error": errors[-1].get("message", "")[:300] if errors else ("Request cancelled" if cancelled else "")}
