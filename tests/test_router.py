import unittest
from dataclasses import replace

from mkf import providers
from mkf.models import UpstreamError, now_ms
from mkf.pool import normalize_entry, parse_chat_request
from mkf.redact import redact
from mkf.router import check_key, classify_failure, run_with_failover

providers.MOCK_TOKEN_DELAY_S = 0.0


def mk(label, model, priority):
    return normalize_entry({"provider": "mock", "label": label, "model": model, "apiKey": "secret-key-123", "priority": priority})


def collect(pool, messages=None, stream=None):
    return list(run_with_failover(pool, messages or [{"role": "user", "content": "hi"}], stream=stream))


class ClassifyTests(unittest.TestCase):
    def test_429_uses_retry_after_then_default(self):
        c = classify_failure(UpstreamError("HTTP 429", status=429, retry_after_ms=30_000))
        self.assertEqual((c.kind, c.status, c.cooldown_ms), ("rate_limit", "cooldown", 30_000))
        self.assertEqual(classify_failure(UpstreamError("x", status=429), 45_000).cooldown_ms, 45_000)

    def test_quota_is_exhausted(self):
        self.assertEqual(classify_failure(UpstreamError("x", status=429, body="insufficient_quota")).status, "exhausted")
        self.assertEqual(classify_failure(UpstreamError("x", status=402)).status, "exhausted")
        self.assertEqual(classify_failure(UpstreamError("credit balance is too low", status=400)).status, "exhausted")

    def test_transient_errors_cool_down(self):
        for status in (408, 500, 502, 503, 504, 529):
            self.assertEqual(classify_failure(UpstreamError("x", status=status)).status, "cooldown")
        self.assertEqual(classify_failure(UpstreamError("x", timeout=True)).kind, "timeout")
        self.assertEqual(classify_failure(UpstreamError("x", network=True)).kind, "transient")

    def test_401_and_400_are_surfaced_errors(self):
        a = classify_failure(UpstreamError("HTTP 401", status=401))
        b = classify_failure(UpstreamError("HTTP 400", status=400))
        self.assertEqual((a.kind, a.status), ("auth", "error"))
        self.assertIn("API key", a.message)
        self.assertEqual((b.kind, b.status), ("bad_request", "error"))


class ModelMessageTests(unittest.TestCase):
    def test_retired_model_gets_a_plain_instruction(self):
        err = UpstreamError("HTTP 404: This model models/gemini-2.5-flash is no longer available", status=404, body="model no longer available")
        c = classify_failure(err)
        self.assertEqual((c.kind, c.status), ("bad_request", "error"))
        self.assertIn("Find models", c.message)


class FailoverTests(unittest.TestCase):
    def test_rate_limited_key_hands_over(self):
        events = collect([mk("A", "mock-429", 1), mk("B", "mock-ok", 2)])
        fo = next(e for e in events if e["type"] == "failover")
        self.assertEqual((fo["note"]["label"], fo["note"]["kind"], fo["hasNext"]), ("A", "rate_limit", True))
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["label"], "B")
        patch_a = next(e["patch"] for e in events if e["type"] == "pool" and e["patch"]["status"] == "cooldown")
        self.assertIsNotNone(patch_a["cooldownUntil"])

    def test_chain_key1_to_keyN(self):
        events = collect([mk("A", "mock-quota", 1), mk("B", "mock-401", 2), mk("C", "mock-ok", 3)])
        self.assertEqual([e["note"]["kind"] for e in events if e["type"] == "failover"], ["quota", "auth"])
        self.assertEqual(events[-1]["label"], "C")

    def test_mid_stream_failure_resets_partial_text(self):
        events = collect([mk("A", "mock-midstream", 1), mk("B", "mock-ok", 2)])
        types = [e["type"] for e in events]
        self.assertGreater(types.index("reset"), types.index("delta"))
        self.assertLess(types.index("reset"), len(types) - 1 - types[::-1].index("delta"))
        final = "".join(e["text"] for e in events[types.index("reset"):] if e["type"] == "delta")
        self.assertIn("Hello from **B**", final)

    def test_disabled_and_cooling_keys_are_skipped(self):
        a = replace(mk("A", "mock-ok", 1), enabled=False)
        b = replace(mk("B", "mock-ok", 2), status="cooldown", cooldown_until=now_ms() + 60_000)
        events = collect([a, b, mk("C", "mock-ok", 3)])
        self.assertEqual(len([e for e in events if e["type"] == "attempt"]), 1)
        self.assertEqual(events[-1]["label"], "C")

    def test_all_failed_returns_clear_error(self):
        events = collect([mk("A", "mock-429", 1), mk("B", "mock-400", 2)])
        self.assertEqual(events[-1]["type"], "error")
        self.assertNotIn("secret-key-123", events[-1]["message"])

    def test_expired_cooldown_becomes_healthy_again(self):
        a = replace(mk("A", "mock-ok", 1), status="cooldown", cooldown_until=now_ms() - 1)
        self.assertEqual(collect([a, mk("B", "mock-ok", 2)])[-1]["label"], "A")

    def test_closing_the_generator_closes_the_upstream(self):
        closed = []

        def slow(key, messages):
            try:
                yield "a"
                yield "b"
            finally:
                closed.append(key.label)

        gen = run_with_failover([mk("A", "mock-ok", 1)], [{"role": "user", "content": "x"}], stream=slow)
        next(gen); next(gen)  # attempt, first delta
        gen.close()
        self.assertEqual(closed, ["A"])


class ContinuityTests(unittest.TestCase):
    def test_conversation_survives_key_changes(self):
        seen = []

        def scripted(script):
            def stream(key, messages):
                seen.append((key.label, [m["content"] for m in messages]))
                outcome = script[key.label]
                if isinstance(outcome, Exception):
                    raise outcome
                yield outcome
            return stream

        def turn(pool, history, script):
            events = collect(pool, list(history), scripted(script))
            text = "".join(e["text"] for e in events if e["type"] == "delta")
            patches = {e["patch"]["id"]: e["patch"] for e in events if e["type"] == "pool"}
            nxt = [replace(k, status=patches[k.id]["status"], cooldown_until=patches[k.id]["cooldownUntil"]) if k.id in patches else k for k in pool]
            return text, nxt

        pool = [mk("K1", "m", 1), mk("K2", "m", 2), mk("K3", "m", 3)]
        history = [{"role": "user", "content": "My name is Ada."}]
        text, pool = turn(pool, history, {"K1": "Hi Ada.", "K2": "x", "K3": "y"})
        history += [{"role": "assistant", "content": text}, {"role": "user", "content": "What is my name?"}]
        text, pool = turn(pool, history, {"K1": UpstreamError("429", status=429, retry_after_ms=60_000), "K2": "Ada.", "K3": "y"})
        history += [{"role": "assistant", "content": text}, {"role": "user", "content": "Repeat both of my earlier messages."}]
        text, pool = turn(pool, history, {"K1": "no", "K2": UpstreamError("402", status=402), "K3": "done"})

        self.assertEqual(text, "done")
        last = [s for s in seen if len(s[1]) == 5]
        self.assertEqual([s[0] for s in last], ["K2", "K3"])  # K1 skipped while cooling down
        self.assertEqual(last[1][1], ["My name is Ada.", "Hi Ada.", "What is my name?", "Ada.", "Repeat both of my earlier messages."])


class HelperTests(unittest.TestCase):
    def test_check_key(self):
        self.assertTrue(check_key(mk("A", "mock-ok", 1))["ok"])
        bad = check_key(mk("B", "mock-401", 1))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["patch"]["status"], "error")

    def test_redact(self):
        out = redact("bad key sk-abcdef1234567890 and secret-key-123", ["secret-key-123"])
        self.assertNotIn("abcdef", out)
        self.assertNotIn("secret-key", out)

    def test_request_validation(self):
        pool = [{"provider": "mock", "model": "mock-ok", "apiKey": "k"}]
        msgs, entries, cd = parse_chat_request({"messages": [{"role": "user", "content": "hi"}], "pool": pool, "cooldownMs": 5})
        self.assertEqual((len(msgs), len(entries), cd), (1, 1, 1000))
        for bad in ({}, {"messages": [], "pool": pool},
                    {"messages": [{"role": "assistant", "content": "x"}], "pool": pool},
                    {"messages": [{"role": "user", "content": "x"}], "pool": [{"provider": "custom", "model": "m", "baseUrl": "ftp://x"}]}):
            with self.assertRaises(ValueError):
                parse_chat_request(bad)


if __name__ == "__main__":
    unittest.main()


class AutoModelTests(unittest.TestCase):
    def test_pick_model_prefers_newest_fast_model(self):
        from mkf.providers import pick_model
        gemini = ["gemini-2.5-flash", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.8-flash-lite",
                  "gemini-3.8-pro", "gemini-3.8-flash-preview-09", "gemini-live-3.9-flash"]
        self.assertEqual(pick_model("gemini", gemini, "gemini-3.8-flash"), "gemini-3.8-flash")
        self.assertEqual(pick_model("anthropic", ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"], "x"), "claude-haiku-5-5")
        self.assertEqual(pick_model("groq", ["whisper", "llama-3.3-70b-versatile", "other"], "llama-3.3-70b-versatile"), "llama-3.3-70b-versatile")
        self.assertEqual(pick_model("groq", ["a", "b"], "missing"), "a")
        self.assertEqual(pick_model("custom", [], "dflt"), "dflt")

    def test_retired_model_is_repaired_mid_chat(self):
        calls = []

        def stream(key, messages):
            calls.append(key.model)
            if key.model == "gemini-2.5-flash":
                raise UpstreamError("HTTP 404: This model is no longer available", status=404, body="model no longer available")
            yield "hello"

        key = normalize_entry({"provider": "gemini", "label": "G", "model": "gemini-2.5-flash", "apiKey": "AQ.secretsecret"})
        events = list(run_with_failover([key], [{"role": "user", "content": "hi"}], stream=stream,
                                        models_fn=lambda k: ["gemini-2.5-flash", "gemini-3.8-flash"]))
        types = [e["type"] for e in events]
        self.assertNotIn("failover", types)
        self.assertEqual(events[types.index("repair")]["newModel"], "gemini-3.8-flash")
        patch = next(e["patch"] for e in events if e["type"] == "pool")
        self.assertEqual((patch["model"], patch["status"]), ("gemini-3.8-flash", "healthy"))
        self.assertEqual(calls, ["gemini-2.5-flash", "gemini-3.8-flash"])
        self.assertEqual(events[-1]["type"], "done")

    def test_repair_is_tried_once_then_falls_over(self):
        def stream(key, messages):
            raise UpstreamError("HTTP 404: model not found", status=404, body="model not found")
            yield ""

        a = normalize_entry({"provider": "gemini", "label": "A", "model": "old", "apiKey": "AQ.aaaaaaaa", "priority": 1})
        b = mk("B", "mock-ok", 2)
        events = list(run_with_failover([a, b], [{"role": "user", "content": "hi"}],
                                        stream=lambda k, m: stream(k, m) if k.provider == "gemini" else providers.stream_mock(k, m),
                                        models_fn=lambda k: ["old", "gemini-3.8-flash"]))
        self.assertEqual([e["type"] for e in events].count("repair"), 1)
        self.assertEqual(events[-1]["label"], "B")  # still fails over to the next key

    def test_check_key_repairs_and_shows_reply(self):
        def stream(key, messages):
            if key.model == "old":
                raise UpstreamError("HTTP 404: model gone", status=404, body="model gone")
            yield "OK"

        key = normalize_entry({"provider": "gemini", "model": "old", "apiKey": "AQ.bbbbbbbb"})
        res = check_key(key, stream=stream, models_fn=lambda k: ["old", "gemini-3.8-flash"])
        self.assertTrue(res["ok"])
        self.assertEqual((res["reply"], res["patch"]["model"]), ("OK", "gemini-3.8-flash"))
        self.assertIn("Switched", res["message"])
