"""Local HTTP server: serves the UI and the /api endpoints. Binds to 127.0.0.1 only."""
from __future__ import annotations

import hmac
import json
import mimetypes
import sys
import time
import uuid
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from . import __version__
from .config import Settings, data_dir
from .models import KeyEntry
from .pool import hydrate_env_keys, normalize_entry, parse_chat_request
from .redact import redact
from .presets import get_preset
from .providers import list_models, pick_model
from .router import check_key, classify_failure, estimate_tokens, run_with_failover
from .tracker import Tracker, request_row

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
            return self._json(200, {"app": APP_ID, "version": __version__, "native": self.server.native})
        if path == "/api/pool/env":
            keys = [k.to_dict(include_secret=False) for k in self.server.settings.env_pool]
            return self._json(200, {"keys": keys, "warnings": self.server.settings.warnings})
        if path == "/api/models/access":
            return self._json(200, {"models": self.server.tracker.api_model_rows(self.server.gateway_keys())})
        if path == "/api/analytics":
            return self._json(200, {"calls": self.server.tracker.recent()})
        if path == "/v1/models":
            if not self._gateway_authorized():
                return self._json(401, {"error": {"message": "Invalid or missing gateway API key.", "type": "authentication_error"}})
            keys = self.server.gateway_keys()
            available_keys = {k.id for k in keys if k.enabled and k.api_key}
            catalog = self.server.tracker.api_model_rows(keys)
            models = sorted({item["id"] for item in catalog if item["enabled"] and available_keys.intersection(item["keyIds"])})
            if models:
                models.insert(0, "auto")
            return self._json(200, {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "local-pool"} for m in models]})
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
        if path == "/api/models":
            return self._models(body)
        if path == "/api/models/refresh":
            return self._refresh_api_models()
        if path == "/api/models/access":
            return self._set_api_model_access(body)
        if path == "/api/gateway/pool":
            return self._sync_browser_gateway_pool(body)
        if path == "/api/focus" and self.server.on_focus:
            try:
                self.server.on_focus()
            except Exception:
                pass
            return self._json(200, {"ok": True})
        if path == "/api/quit" and self.server.on_quit:
            self._json(200, {"ok": True})
            return self.server.on_quit()
        if path == "/v1/chat/completions":
            return self._gateway_chat(body)
        self._json(404, {"error": "Not found."})

    def _gateway_authorized(self) -> bool:
        expected = self.server.settings.gateway_api_key
        supplied = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        return bool(expected and supplied and hmac.compare_digest(expected, supplied))

    def _gateway_chat(self, body: object) -> None:
        if not self._gateway_authorized():
            return self._json(401, {"error": {"message": "Invalid or missing gateway API key.", "type": "authentication_error"}})
        if not isinstance(body, dict):
            return self._json(400, {"error": {"message": "Request body must be a JSON object."}})
        model = body.get("model")
        raw_messages = body.get("messages")
        if not isinstance(model, str) or not model.strip() or not isinstance(raw_messages, list) or not raw_messages:
            return self._json(400, {"error": {"message": "model and a non-empty messages array are required."}})
        messages = []
        for message in raw_messages:
            if (not isinstance(message, dict) or message.get("role") not in ("system", "developer", "user", "assistant")
                    or not isinstance(message.get("content"), str)):
                return self._json(400, {"error": {"message": "Messages need a supported role and string content."}})
            messages.append({"role": message["role"], "content": message["content"]})
        if model == "auto":
            blocked = self.server.tracker.blocked_api_models()
            candidates = [k for k in self.server.gateway_keys() if k.enabled and k.api_key and k.model not in blocked]
        else:
            key_ids = set(self.server.tracker.api_model_key_ids(model))
            model_id = model
            if not key_ids:
                for key in self.server.gateway_keys():
                    if model == f"{key.provider}/{key.model}":
                        model_id = key.model
                        key_ids.update(self.server.tracker.api_model_key_ids(model_id))
            candidates, seen = [], set()
            for key in self.server.gateway_keys():
                identity = (key.provider, key.kind, key.base_url, key.api_key, model_id)
                if key.enabled and key.api_key and key.id in key_ids and identity not in seen:
                    candidates.append(replace(key, model=model_id))
                    seen.add(identity)
        if not candidates:
            return self._json(404, {"error": {"message": f"No enabled server key is configured for model '{model}'. Check /v1/models."}})
        stream = body.get("stream") is True
        started = time.time()
        events = run_with_failover(candidates, messages, self.server.settings.default_cooldown_ms)
        captured, output, final = [], "", None
        try:
            if stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self._common_headers()
                self.end_headers()
                completion_id = "chatcmpl-" + uuid.uuid4().hex
            for event in events:
                captured.append(event)
                if event.get("type") == "reset":
                    output = ""
                elif event.get("type") == "delta":
                    output += event.get("text", "")
                elif event.get("type") == "done":
                    final = event
                elif event.get("type") == "error":
                    final = event
            if stream:
                if final and final.get("type") == "done":
                    # Buffer until a provider succeeds: OpenAI SSE has no reset event for
                    # retracting partial text if the router has to fail over mid-response.
                    if output:
                        data = {"id": completion_id, "object": "chat.completion.chunk", "created": int(started),
                                "model": final.get("model", model), "choices": [{"index": 0, "delta": {"content": output}, "finish_reason": None}]}
                        self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode("utf-8"))
                    data = {"id": completion_id, "object": "chat.completion.chunk", "created": int(started),
                            "model": final.get("model", model), "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                    self.wfile.write(("data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n").encode("utf-8")); self.wfile.flush()
                else:
                    payload = {"error": {"message": (final or {}).get("message", "All configured keys failed."), "type": "server_error"}}
                    self.wfile.write(("data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n").encode("utf-8")); self.wfile.flush()
            elif final and final.get("type") == "done":
                tokens_in = estimate_tokens("\n".join(m["content"] for m in messages))
                tokens_out = estimate_tokens(output)
                self._json(200, {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(started),
                    "model": final.get("model", model), "choices": [{"index": 0, "message": {"role": "assistant", "content": output}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out, "total_tokens": tokens_in + tokens_out}})
            elif not stream:
                self._json(502, {"error": {"message": (final or {}).get("message", "All configured keys failed."), "type": "server_error"}})
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            events.close()
            try:
                self.server.tracker.add(request_row(messages, captured, started, self.client_address[0], self.headers.get("User-Agent", "")))
            except Exception:
                pass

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

        import time
        started = time.time()
        events = run_with_failover(pool, messages, cooldown or settings.default_cooldown_ms)
        captured = []
        cancelled = False
        try:
            for event in events:
                captured.append(event)
                self.wfile.write((json.dumps(event) + "\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            cancelled = not any(e.get("type") in ("done", "error") for e in captured)
            pass  # browser closed the request (Stop / New chat): the finally below closes the upstream
        except Exception as err:
            try:
                msg = redact(str(err) or "Unexpected server error", secrets)
                self.wfile.write((json.dumps({"type": "error", "message": msg}) + "\n").encode("utf-8"))
            except OSError:
                pass
        finally:
            events.close()
            try:
                self.server.tracker.add(request_row(messages, captured, started,
                    self.client_address[0], self.headers.get("User-Agent", ""), cancelled))
            except Exception:
                pass

    def _refresh_api_models(self) -> None:
        keys = self.server.gateway_keys()
        if not keys:
            return self._json(200, {"models": [], "warnings": ["Add an API key in the app or .env.local to manage API models."]})
        groups = {}
        for key in keys:
            groups.setdefault((key.provider, key.kind, key.base_url, key.api_key), []).append(key)
        catalog = {key.id: [key.model] for key in keys}
        warnings = []
        for group in groups.values():
            sample = group[0]
            try:
                models = sorted(set(list_models(sample)))
                if not models:
                    warnings.append(f"{sample.provider}: the provider returned no chat models.")
                    continue
                for key in group:
                    catalog[key.id] = models
            except Exception as err:
                warnings.append(f"{sample.provider}: {redact(str(err), [sample.api_key])}")
        self.server.tracker.replace_api_models(catalog)
        self._json(200, {"models": self.server.tracker.api_model_rows(keys), "warnings": warnings})

    def _set_api_model_access(self, body: object) -> None:
        if not isinstance(body, dict) or not isinstance(body.get("model"), str) or not isinstance(body.get("enabled"), bool):
            return self._json(400, {"error": "model and boolean enabled are required."})
        model = body["model"].strip()
        if not model or len(model) > 300:
            return self._json(400, {"error": "Model name must be between 1 and 300 characters."})
        keys = self.server.gateway_keys()
        known = {item["id"] for item in self.server.tracker.api_model_rows(keys)}
        if model not in known:
            return self._json(404, {"error": "That model is not in the configured API model list. Refresh the list first."})
        self.server.tracker.set_api_model_enabled(model, body["enabled"])
        self._json(200, {"ok": True, "models": self.server.tracker.api_model_rows(keys)})

    def _sync_browser_gateway_pool(self, body: object) -> None:
        raw_keys = body.get("keys") if isinstance(body, dict) else None
        if not isinstance(raw_keys, list) or len(raw_keys) > 100:
            return self._json(400, {"error": "keys must be an array with at most 100 entries."})
        entries = []
        for index, raw in enumerate(raw_keys):
            try:
                entry = normalize_entry(raw, index)
            except ValueError as err:
                return self._json(400, {"error": f"Invalid key entry: {err}"})
            if entry.api_key:
                entry.source = "browser"
                entries.append(entry)
        self.server.browser_gateway_pool = entries
        self.server.tracker.ensure_api_models(self.server.gateway_keys())
        self._json(200, {"ok": True, "count": len(entries)})

    def _models(self, body: object) -> None:
        try:
            raw = body.get("entry") if isinstance(body, dict) else None
            entry = hydrate_env_keys([normalize_entry(raw)], self.server.settings.env_pool)[0]
        except ValueError as err:
            return self._json(400, {"ok": False, "message": str(err)})
        if not entry.api_key:
            return self._json(400, {"ok": False, "message": "Paste your API key first."})
        try:
            models = list_models(entry)
            preset = get_preset(entry.provider)
            recommended = pick_model(entry.provider, models, preset["model"] if preset else entry.model)
            self._json(200, {"ok": True, "models": models, "recommended": recommended})
        except Exception as err:
            c = classify_failure(err, secrets=[entry.api_key])
            self._json(200, {"ok": False, "message": c.message, "kind": c.kind})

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

    def __init__(self, address, settings: Settings, tracker_path: Optional[Path] = None):
        super().__init__(address, Handler)
        self.settings = settings
        self.browser_gateway_pool: List[KeyEntry] = []
        self.tracker = Tracker(tracker_path or (data_dir() / "usage.sqlite3"))
        self.tracker.ensure_api_models(settings.env_pool)
        self.native = False     # True when running inside the desktop window
        self.on_quit = None     # set by the launcher in browser mode
        self.on_focus = None    # set by the launcher in window mode


    def gateway_keys(self) -> List[KeyEntry]:
        return self.settings.env_pool + self.browser_gateway_pool


def make_server(host: str, port: int, settings: Settings, tracker_path: Optional[Path] = None) -> AppServer:
    return AppServer((host, port), settings, tracker_path)
