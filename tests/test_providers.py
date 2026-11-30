"""Exercises the real HTTP/SSE adapters against a local fake upstream that speaks the OpenAI and Anthropic wire formats."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mkf.models import UpstreamError
from mkf.pool import normalize_entry
from mkf.router import run_with_failover
from mkf.providers import list_models, stream_anthropic, stream_openai_compatible

SEEN = []


def sse(*events):
    return "".join(f"data: {e}\n\n" if not e.startswith("event:") else e for e in events).encode()


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body=b"", headers=None, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        SEEN.append({"path": self.path, "auth": self.headers.get("Authorization"), "xkey": self.headers.get("x-api-key")})
        if self.path.startswith("/ok/models"):
            self.reply(200, json.dumps({"data": [{"id": "models/gemini-3.8-flash"}, {"id": "models/text-embedding-004"},
                                                  {"id": "gpt-4o-mini"}, {"id": "whisper-1"}]}).encode())
        elif self.path.startswith("/a-ok/v1/models"):
            self.reply(200, json.dumps({"data": [{"id": "claude-haiku-5-5"}, {"id": "claude-sonnet-5-5"}]}).encode())
        elif self.path.startswith("/badkey/models"):
            self.reply(401, b'{"error":{"message":"Invalid key"}}')
        else:
            self.reply(404, b"{}")

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"path": self.path, "auth": self.headers.get("Authorization"), "xkey": self.headers.get("x-api-key"),
                     "ua": self.headers.get("User-Agent"), "payload": payload})
        scenario = self.path.split("/")[1]
        if scenario == "ok":
            chunk = lambda t: json.dumps({"choices": [{"delta": {"content": t}}]})
            self.reply(200, sse(chunk("Hel"), chunk("lo"), json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}), "[DONE]"), ctype="text/event-stream")
        elif scenario == "limit":
            self.reply(429, b'{"error":{"message":"Rate limit reached for tokens per minute"}}', {"Retry-After": "7"})
        elif scenario == "quota":
            self.reply(429, b'{"error":{"message":"You exceeded your current quota, check billing","type":"insufficient_quota"}}')
        elif scenario == "badkey":
            self.reply(401, b'{"error":{"message":"Incorrect API key provided: sk-live-SECRETSECRET"}}')
        elif scenario == "cut":
            chunk = json.dumps({"choices": [{"delta": {"content": "partial"}}]})
            self.reply(200, sse(chunk), ctype="text/event-stream")  # closes without finish_reason or [DONE]
        elif scenario == "inerr":
            self.reply(200, sse(json.dumps({"error": {"message": "Resource exhausted", "code": 429}})), ctype="text/event-stream")
        elif scenario == "a-ok":
            ev = lambda o: f"event: {o['type']}\ndata: {json.dumps(o)}\n\n"
            body = (ev({"type": "message_start"}) + ev({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi "}}) +
                    ev({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "there"}}) + ev({"type": "message_stop"})).encode()
            self.reply(200, body, ctype="text/event-stream")
        elif scenario == "a-overload":
            body = f"event: error\ndata: {json.dumps({'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'Overloaded'}})}\n\n".encode()
            self.reply(200, body, ctype="text/event-stream")
        elif scenario == "a-credit":
            self.reply(400, b'{"type":"error","error":{"type":"invalid_request_error","message":"Your credit balance is too low to access the API"}}')
        else:
            self.reply(404, b"{}")


def entry(scenario, kind="openai-compatible", label=None, priority=1):
    return normalize_entry({"provider": "custom" if kind != "anthropic" else "custom-anthropic", "kind": kind, "label": label or scenario,
                            "model": "m", "apiKey": "sk-live-SECRETSECRET", "priority": priority,
                            "baseUrl": f"http://127.0.0.1:{PORT}/{scenario}"})


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global PORT
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        PORT = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def err(self, fn, key):
        with self.assertRaises(UpstreamError) as ctx:
            list(fn(key, [{"role": "user", "content": "hi"}]))
        return ctx.exception

    def test_openai_stream_and_request_shape(self):
        SEEN.clear()
        out = "".join(stream_openai_compatible(entry("ok"), [{"role": "user", "content": "hi"}]))
        self.assertEqual(out, "Hello")
        self.assertEqual(SEEN[0]["path"], "/ok/chat/completions")
        self.assertEqual(SEEN[0]["auth"], "Bearer sk-live-SECRETSECRET")
        self.assertTrue(SEEN[0]["payload"]["stream"])
        self.assertTrue(SEEN[0]["ua"].startswith("MultiKeyFailover"))

    def test_429_carries_retry_after(self):
        e = self.err(stream_openai_compatible, entry("limit"))
        self.assertEqual((e.status, e.retry_after_ms), (429, 7000))

    def test_truncated_stream_is_a_network_error(self):
        gen = stream_openai_compatible(entry("cut"), [{"role": "user", "content": "hi"}])
        self.assertEqual(next(gen), "partial")
        with self.assertRaises(UpstreamError) as ctx:
            next(gen)
        self.assertTrue(ctx.exception.network)

    def test_in_stream_error_event_maps_to_status(self):
        self.assertEqual(self.err(stream_openai_compatible, entry("inerr")).status, 429)

    def test_connection_refused_is_network_error(self):
        dead = normalize_entry({"provider": "custom", "model": "m", "apiKey": "k", "baseUrl": "http://127.0.0.1:1"})
        self.assertTrue(self.err(stream_openai_compatible, dead).network)

    def test_anthropic_stream_headers_and_errors(self):
        SEEN.clear()
        self.assertEqual("".join(stream_anthropic(entry("a-ok", "anthropic"), [{"role": "user", "content": "hi"}])), "Hi there")
        self.assertEqual(SEEN[0]["path"], "/a-ok/v1/messages")
        self.assertEqual(SEEN[0]["xkey"], "sk-live-SECRETSECRET")
        self.assertEqual(self.err(stream_anthropic, entry("a-overload", "anthropic")).status, 529)

    def test_list_models_openai_style_filters_and_strips_prefix(self):
        SEEN.clear()
        models = list_models(entry("ok"))
        self.assertEqual(models, ["gemini-3.8-flash", "gpt-4o-mini"])  # prefix stripped, embedding/whisper hidden
        self.assertEqual(SEEN[0]["auth"], "Bearer sk-live-SECRETSECRET")

    def test_list_models_anthropic_and_errors(self):
        SEEN.clear()
        self.assertEqual(list_models(entry("a-ok", "anthropic")), ["claude-haiku-5-5", "claude-sonnet-5-5"])
        self.assertEqual(SEEN[0]["xkey"], "sk-live-SECRETSECRET")
        with self.assertRaises(UpstreamError) as ctx:
            list_models(entry("badkey"))
        self.assertEqual(ctx.exception.status, 401)

    def test_full_failover_over_real_http_never_leaks_the_key(self):
        pool = [entry("limit", label="Limited", priority=1), entry("quota", label="Quota", priority=2),
                entry("badkey", label="BadKey", priority=3), entry("a-credit", "anthropic", "NoCredit", 4),
                entry("cut", label="Cut", priority=5), entry("ok", label="Good", priority=6)]
        events = list(run_with_failover(pool, [{"role": "user", "content": "hi"}]))
        kinds = [(e["note"]["label"], e["note"]["kind"]) for e in events if e["type"] == "failover"]
        self.assertEqual(kinds, [("Limited", "rate_limit"), ("Quota", "quota"), ("BadKey", "auth"), ("NoCredit", "quota"), ("Cut", "transient")])
        self.assertIn("reset", [e["type"] for e in events])
        self.assertEqual("".join(e["text"] for e in events[[e["type"] for e in events].index("reset"):] if e["type"] == "delta"), "Hello")
        self.assertEqual(events[-1], {"type": "done", "keyId": pool[5].id, "label": "Good", "provider": "custom", "model": "m"})
        self.assertNotIn("SECRETSECRET", json.dumps(events))
        statuses = {e["patch"]["id"]: e["patch"]["status"] for e in events if e["type"] == "pool"}
        self.assertEqual([statuses[p.id] for p in pool], ["cooldown", "exhausted", "error", "exhausted", "cooldown", "healthy"])


if __name__ == "__main__":
    unittest.main()
