import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from mkf import providers
from mkf.config import load_settings, parse_dotenv
from mkf.server import make_server

providers.MOCK_TOKEN_DELAY_S = 0.0

POOL = [
    {"label": "A", "provider": "mock", "model": "mock-429", "apiKey": "x", "priority": 1},
    {"label": "B", "provider": "mock", "model": "mock-ok", "apiKey": "x", "priority": 2},
]


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = {"LLM_POOL_JSON": json.dumps([
            {"label": "First", "provider": "mock", "model": "mock-429", "apiKey": "server-secret-1", "priority": 1},
            {"label": "Second", "provider": "mock", "model": "mock-ok", "apiKey": "server-secret-2", "priority": 2},
        ]), "LLM_GATEWAY_API_KEY": "test-gateway-secret"}
        cls.server = make_server("127.0.0.1", 0, load_settings(Path(cls.tmp.name), env), Path(cls.tmp.name) / "usage.sqlite3")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def post(self, path, body, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=h, method="POST")
        return urllib.request.urlopen(req, timeout=10)

    def test_serves_ui_and_health(self):
        self.assertIn(b"<title>", urllib.request.urlopen(self.base + "/").read())
        for f in ("style.css", "lib.js", "app.js"):
            self.assertEqual(urllib.request.urlopen(f"{self.base}/static/{f}").status, 200)
        self.assertEqual(json.load(urllib.request.urlopen(self.base + "/api/health"))["app"], "multi-key-llm-failover")

    def test_streams_failover_events(self):
        res = self.post("/api/chat", {"messages": [{"role": "user", "content": "hi"}], "pool": POOL})
        events = [json.loads(line) for line in res.read().decode().splitlines()]
        self.assertEqual([e["type"] for e in events if e["type"] in ("failover", "done")], ["failover", "done"])
        self.assertEqual(events[-1]["label"], "B")

    def test_analytics_persists_success_and_failover_usage(self):
        res = self.post("/api/chat", {"messages": [{"role": "user", "content": "hi"}], "pool": POOL})
        res.read()
        calls = json.load(urllib.request.urlopen(self.base + "/api/analytics"))["calls"]
        row = calls[0]
        self.assertEqual((row["status"], row["provider"], row["attempts"]), ("success", "mock", 2))
        self.assertGreater(row["inputTokens"], 0)
        self.assertGreater(row["outputTokens"], 0)
        self.assertEqual(len(row["failovers"]), 1)
        self.assertTrue(row["clientApp"].startswith("Python-urllib/"))

    def test_env_keys_are_masked_but_usable(self):
        keys = json.load(urllib.request.urlopen(self.base + "/api/pool/env"))["keys"]
        self.assertEqual(keys[0]["apiKey"], "")
        self.assertNotIn("server-secret-1", json.dumps(keys))
        pool = [{**next(k for k in keys if k["model"] == "mock-ok")}]  # as the browser stores it: no secret
        res = self.post("/api/chat", {"messages": [{"role": "user", "content": "hi"}], "pool": pool})
        self.assertEqual(json.loads(res.read().decode().splitlines()[-1])["type"], "done")

    def test_models_endpoint(self):
        res = json.load(self.post("/api/models", {"entry": {**POOL[1], "provider": "mock", "model": "mock-ok"}}))
        self.assertTrue(res["ok"])
        self.assertIn("mock-ok", res["models"])
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/api/models", {"entry": {"provider": "mock", "model": "mock-ok"}})  # no key
        self.assertEqual(ctx.exception.code, 400)

    def test_key_test_endpoint(self):
        res = json.load(self.post("/api/test", {"entry": POOL[1]}))
        self.assertTrue(res["ok"])

    def test_openai_compatible_gateway_auth_models_and_chat(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(urllib.request.Request(self.base + "/v1/models"))
        self.assertEqual(ctx.exception.code, 401)
        headers = {"Authorization": "Bearer test-gateway-secret"}
        models = json.load(urllib.request.urlopen(urllib.request.Request(self.base + "/v1/models", headers=headers)))
        self.assertEqual(models["data"][0]["id"], "auto")
        reply = json.load(self.post("/v1/chat/completions", {
            "model": "auto", "messages": [{"role": "system", "content": "Be brief"},
                                                {"role": "user", "content": "hello"}], "stream": False
        }, headers))
        self.assertIn("Hello from", reply["choices"][0]["message"]["content"])
        self.assertGreater(reply["usage"]["total_tokens"], 0)
        calls = json.load(urllib.request.urlopen(self.base + "/api/analytics"))["calls"]
        self.assertTrue(any(call["status"] == "success" and call["attempts"] == 2 for call in calls))

    def test_openai_compatible_streaming_chat(self):
        res = self.post("/v1/chat/completions", {
            "model": "auto", "messages": [{"role": "user", "content": "hello"}], "stream": True
        }, {"Authorization": "Bearer test-gateway-secret"})
        stream = res.read().decode()
        self.assertIn("chat.completion.chunk", stream)
        self.assertIn("[DONE]", stream)

    def test_gateway_model_catalog_can_block_and_reenable_models(self):
        headers = {"Authorization": "Bearer test-gateway-secret"}
        refreshed = json.load(self.post("/api/models/refresh", {}))
        self.assertIn("mock-ok", {m["id"] for m in refreshed["models"]})

        blocked = json.load(self.post("/api/models/access", {"model": "mock-ok", "enabled": False}))
        self.assertFalse(next(m for m in blocked["models"] if m["id"] == "mock-ok")["enabled"])
        models = json.load(urllib.request.urlopen(urllib.request.Request(self.base + "/v1/models", headers=headers)))
        self.assertNotIn("mock-ok", {m["id"] for m in models["data"]})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/v1/chat/completions", {"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]}, headers)
        self.assertEqual(ctx.exception.code, 404)

        self.post("/api/models/access", {"model": "mock-ok", "enabled": True})
        models = json.load(urllib.request.urlopen(urllib.request.Request(self.base + "/v1/models", headers=headers)))
        self.assertIn("mock-ok", {m["id"] for m in models["data"]})
        reply = json.load(self.post("/v1/chat/completions", {
            "model": "mock-ok", "messages": [{"role": "user", "content": "use another model"}]
        }, headers))
        self.assertIn("Hello from", reply["choices"][0]["message"]["content"])

    def test_browser_added_key_is_available_to_the_local_gateway(self):
        headers = {"Authorization": "Bearer test-gateway-secret"}
        entry = {"id": "browser-mock-key", "label": "App-added test key", "provider": "mock",
                 "model": "mock-ok", "apiKey": "browser-local-secret", "priority": 1}
        try:
            self.post("/api/gateway/pool", {"keys": [entry]})
            self.post("/api/models/refresh", {})
            models = json.load(urllib.request.urlopen(urllib.request.Request(self.base + "/v1/models", headers=headers)))
            self.assertIn("mock-ok", {m["id"] for m in models["data"]})
            reply = json.load(self.post("/v1/chat/completions", {
                "model": "mock-ok", "messages": [{"role": "user", "content": "hello"}]
            }, headers))
            self.assertIn("Hello from", reply["choices"][0]["message"]["content"])
        finally:
            self.post("/api/gateway/pool", {"keys": []})

    def test_rejects_foreign_origin_wrong_host_and_bad_input(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/api/chat", {"messages": [], "pool": []}, {"Origin": "https://evil.example"})
        self.assertEqual(ctx.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("/api/chat", {"messages": [], "pool": []})
        self.assertEqual(ctx.exception.code, 400)
        req = urllib.request.Request(self.base + "/api/chat", data=b"{}", headers={"Content-Type": "text/plain"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 415)
        req = urllib.request.Request(self.base + "/api/health", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 403)

    def test_dotenv_parsing(self):
        parsed = parse_dotenv("# c\nA=1\nLLM_POOL_JSON='[{\"x\":1}]'\nB=\"two\"")
        self.assertEqual(parsed, {"A": "1", "LLM_POOL_JSON": '[{"x":1}]', "B": "two"})


if __name__ == "__main__":
    unittest.main()
