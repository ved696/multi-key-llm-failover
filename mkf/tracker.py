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
