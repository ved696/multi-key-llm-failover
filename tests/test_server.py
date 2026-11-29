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
        env = {"LLM_POOL_JSON": json.dumps([{"label": "Srv", "provider": "mock", "model": "mock-ok", "apiKey": "server-secret-1"}])}
        cls.server = make_server("127.0.0.1", 0, load_settings(Path(cls.tmp.name), env))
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

    def test_env_keys_are_masked_but_usable(self):
        keys = json.load(urllib.request.urlopen(self.base + "/api/pool/env"))["keys"]
        self.assertEqual(keys[0]["apiKey"], "")
        self.assertNotIn("server-secret-1", json.dumps(keys))
        pool = [{**keys[0]}]  # as the browser stores it: no secret
        res = self.post("/api/chat", {"messages": [{"role": "user", "content": "hi"}], "pool": pool})
        self.assertEqual(json.loads(res.read().decode().splitlines()[-1])["type"], "done")

    def test_key_test_endpoint(self):
        res = json.load(self.post("/api/test", {"entry": POOL[1]}))
        self.assertTrue(res["ok"])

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
