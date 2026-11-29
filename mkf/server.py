"""Local HTTP server: serves the UI and the /api endpoints. Binds to 127.0.0.1 only."""
from __future__ import annotations

import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from . import __version__
from .config import Settings
from .models import KeyEntry
from .pool import hydrate_env_keys, normalize_entry, parse_chat_request
from .redact import redact
from .router import check_key, run_with_failover

APP_ID = "multi-key-llm-failover"
MAX_BODY_BYTES = 5 * 1024 * 1024
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
STATIC_FILES = {"index.html", "style.css", "lib.js", "app.js"}


def static_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", ".")) / "mkf" / "static"
    return Path(__file__).resolve().parent / "static"


class Handler(BaseHTTPRequestHandler):
    server_version = "MultiKeyFailover/" + __version__
    server: "AppServer"  # type: ignore[assignment]

    def log_message(self, *args) -> None:  # keeps stdout/stderr clean; bodies (with keys) are never logged
        pass

    # ------------------------------------------------------------- helpers
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        self.end_headers()
        self.wfile.write(body)

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")

    def _json(self, status: int, data: object) -> None:
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        name = host.rsplit(":", 1)[0].strip("[]") if not host.startswith("[") else host.split("]")[0].strip("[")
        return name.lower() in LOCAL_HOSTS

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.hostname in LOCAL_HOSTS and parsed.port == self.server.server_address[1]

    def _read_json(self) -> object:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY_BYTES:
            raise ValueError("Request body is missing or too large.")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "Forbidden host."})
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._json(200, {"app": APP_ID, "version": __version__})
        if path == "/api/pool/env":
            keys = [k.to_dict(include_secret=False) for k in self.server.settings.env_pool]
            return self._json(200, {"keys": keys, "warnings": self.server.settings.warnings})
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        name = "index.html" if path == "/" else path.removeprefix("/static/") if path.startswith("/static/") else ""
        if name not in STATIC_FILES:
            return self._json(404, {"error": "Not found."})
        file = static_dir() / name
        if not file.is_file():
            return self._json(404, {"error": "Not found."})
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._send(200, file.read_bytes(), f"{ctype}; charset=utf-8")

    # --------------------------------------------------------------- POST
    def do_POST(self) -> None:
        # Host + Origin + JSON content-type checks stop other websites from driving this local API.
        if not self._host_ok() or not self._origin_ok():
            return self._json(403, {"error": "Forbidden origin."})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(415, {"error": "Content-Type must be application/json."})
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"error": "Request body must be valid JSON."})
        if path == "/api/chat":
            return self._chat(body)
        if path == "/api/test":
            return self._test(body)
        self._json(404, {"error": "Not found."})

    def _chat(self, body: object) -> None:
        settings: Settings = self.server.settings
        try:
            messages, pool, cooldown = parse_chat_request(body)
        except ValueError as err:
            return self._json(400, {"error": str(err)})
        pool = hydrate_env_keys(pool, settings.env_pool)
        secrets = [k.api_key for k in pool]

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self._common_headers()
        self.end_headers()

        events = run_with_failover(pool, messages, cooldown or settings.default_cooldown_ms)
        try:
            for event in events:
                self.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass  # browser closed the request (Stop / New chat): the finally below closes the upstream
        except Exception as err:
            try:
                msg = redact(str(err) or "Unexpected server error", secrets)
                self.wfile.write((json.dumps({"type": "error", "message": msg}) + "\n").encode("utf-8"))
            except OSError:
                pass
        finally:
            events.close()

    def _test(self, body: object) -> None:
        try:
            raw = body.get("entry") if isinstance(body, dict) else None
            entry: Optional[KeyEntry] = hydrate_env_keys([normalize_entry(raw)], self.server.settings.env_pool)[0]
        except ValueError as err:
            return self._json(400, {"ok": False, "message": str(err)})
        if not entry.api_key:
            return self._json(400, {"ok": False, "message": "API key is missing for this entry."})
        self._json(200, check_key(entry))


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, settings: Settings):
        super().__init__(address, Handler)
        self.settings = settings


def make_server(host: str, port: int, settings: Settings) -> AppServer:
    return AppServer((host, port), settings)
