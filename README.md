# Multi-Key LLM Failover Chat (Python)

One chat window, many API keys. Add 5 to 10+ keys across OpenAI-compatible endpoints, OpenRouter, Groq, Gemini, Anthropic or your own base URL. When a key is rate-limited, out of quota or temporarily failing, the app switches to the next healthy key and **continues the same conversation with the full history**.

Pure Python 3.9+ (standard library; `certifi` only for HTTPS certificates). No Node.js, no build step, and it packages into a single executable with PyInstaller.

## Run it

```bash
python app.py            # opens http://127.0.0.1:8765
```

Options: `--port 9000`, `--no-browser`. The port is fixed on purpose: browsers store your keys and chat per address, so changing the port shows an empty app.

1. Click **Try the demo pool** to see failover with no real keys, or **Add API keys**.
2. In the key manager: add, bulk add, reorder (Up/Down), enable/disable, **Test**, edit, delete.
3. Chat. Each answer shows which key answered, and a banner when a failover happened.

## Build a standalone executable

PyInstaller builds for the OS it runs on, so build once per platform (Windows `.exe`, macOS, Linux).

```bash
pip install -r requirements-dev.txt
python build.py          # -> dist/MultiKeyFailover  (.exe on Windows)
```

The result is one file (about 8 MB on Linux). Double-click it or run it from a terminal; a console window shows the URL and closing it quits the app. Optional server-side keys go in a `.env.local` file **next to the executable**. The included GitHub workflow builds all three platforms and uploads them as artifacts.

## How failover works

```
browser ── POST /api/chat { messages, pool, cooldownMs } ──► run_with_failover()   (mkf/router.py)
                                                              │
   pick the first enabled key, by priority, that is healthy (or whose cooldown expired)
   and not yet tried this turn
        │
        ├─ stream OK ─────────────► mark healthy, emit `done`
        └─ failure ► classify ► mark key ► emit `failover`
                      (text already sent? emit `reset` first)
                      └──► next key, same full message history
   │
   ◄── newline-delimited JSON: attempt · delta · reset · failover · pool · done · error
```

The server is stateless: the browser owns the pool and chat (localStorage) and sends the pool with each request; the server returns status patches (cooldowns, usage) that the browser saves.

### Failure policy

| Condition | Key status | Behaviour |
|---|---|---|
| `429` | `cooldown` | `Retry-After` if sent, else your cooldown setting (default 60s). Quota wording with no `Retry-After` counts as `exhausted`. |
| `402`, or billing/credit/quota wording (also on `400`/`403`) | `exhausted` | Skipped until you reset, re-enable or edit it. |
| `408`, `5xx`, timeouts, dropped connections | `cooldown` | Short 15s cooldown (45s connect/idle timeout). |
| `401`, `403` | `error` | Invalid key: clear diagnostic in the banner and key manager. |
| `400`, `404`, `413`, `422` | `error` | "Check model name and base URL" diagnostic; never skipped silently. |

**Mid-stream failures:** if a key dies after producing text, the partial text is discarded (`reset` event) and the next key answers from scratch with the same history, so the thread never shows two answers spliced together. Pressing **Stop** is not counted as a key failure.

## Adding many keys

**Bulk add** takes one key per line (comma or `|` separated):

```
# provider, model, apiKey[, label[, baseUrl]]
groq, llama-3.3-70b-versatile, gsk_xxx, Groq 1
groq, llama-3.1-8b-instant, gsk_yyy, Groq 2
openrouter, openai/gpt-4o-mini, sk-or-xxx
gemini, , AIza..., Gemini Flash
custom, my-model, key123, My server, https://my-host/v1
```

An empty model uses the preset default. **Export JSON** has an *Exclude API keys* option (on by default); entries imported without a key arrive disabled until you add one.

### Server-side keys (`.env.local`)

Copy `.env.example` to `.env.local` (project folder, or next to the executable) and fill `LLM_POOL_JSON`. Those keys appear in the key manager (reorder, toggle, test) but the secret never leaves the server.

## Supported providers

| Preset | Protocol | Default base URL |
|---|---|---|
| OpenAI | OpenAI-compatible | `https://api.openai.com/v1` |
| OpenRouter | OpenAI-compatible | `https://openrouter.ai/api/v1` |
| Groq | OpenAI-compatible | `https://api.groq.com/openai/v1` |
| Google Gemini | OpenAI-compatible | `https://generativelanguage.googleapis.com/v1beta/openai` |
| DeepSeek, Mistral | OpenAI-compatible | see `mkf/presets.py` |
| Anthropic | Messages API | `https://api.anthropic.com` |
| Custom | OpenAI- or Anthropic-compatible | any URL (Ollama, vLLM, LM Studio, LiteLLM, ...) |
| Mock | offline, for testing | none |

Model names change often; edit them per key.

## Testing failover (simulating a 429)

**UI:** Key pool → *Load demo pool*, then chat. Demo 1 returns `429`, Demo 2 a quota error, Demo 3 drops mid-stream, Demo 4 answers. *Reset cooldowns and statuses* runs it again.

**curl** (no real keys):

```bash
curl -N -X POST http://127.0.0.1:8765/api/chat -H 'Content-Type: application/json' -d '{
  "messages": [{"role":"user","content":"hi"}],
  "pool": [
    {"label":"A","provider":"mock","model":"mock-429","apiKey":"x","priority":1},
    {"label":"B","provider":"mock","model":"mock-ok","apiKey":"x","priority":2}
  ]
}'
```

Mock models: `mock-ok`, `mock-429`, `mock-quota`, `mock-500`, `mock-401`, `mock-400`, `mock-timeout`, `mock-midstream`.

**Automated tests:**

```bash
python -m unittest discover -s tests -v     # router, adapters (fake HTTP upstream), server, security checks
node --test tests/ui/lib.test.js            # optional: UI helpers (Node 18+, no dependencies)
```

## Project structure

```
app.py                  launcher / PyInstaller entry point
build.py                builds the executable
mkf/
  router.py             key pool engine: classification, cooldowns, ordering, run_with_failover, check_key
  providers.py          unified adapters: OpenAI-compatible, Anthropic, mock (SSE parsing, timeouts)
  pool.py  config.py    validation/normalisation, .env.local loading
  server.py             local HTTP server (UI + /api/chat, /api/test, /api/pool/env)
  redact.py  models.py  presets.py
  static/               index.html, style.css, lib.js (pure helpers), app.js (UI)
tests/                  unittest suite (+ tests/ui for Node)
```

## Security notes

- The server binds to `127.0.0.1` only and rejects requests with a foreign `Host` or `Origin` header, and POSTs that are not `application/json`, so other websites cannot drive your local keys.
- Keys live in browser `localStorage` (plain text, like any browser-stored secret) and in request bodies to this local app. Do not expose it on a network without adding authentication.
- Keys are never logged: request logging is disabled and upstream error text goes through `redact()` before reaching the UI.
- The app forwards to whatever base URL a key specifies, which is intended for local use.

## Known limitations

- Token counts are estimates (about 4 characters per token), not provider-reported usage.
- Long conversations are never trimmed; if the history outgrows one model's context window that key returns `400` and the chain moves on.
- Pressing Stop is noticed on the next chunk or timeout, so a silent upstream can keep the connection open for a few seconds.
- Streaming is text only (no images/tool calls).

## Extending

- **New protocol:** add a generator `stream_x(key, messages)` to `mkf/providers.py` that yields text and raises `UpstreamError`, register it in `get_provider`, and add the kind to `KINDS` in `mkf/models.py` and `lib.js`.
- **New preset:** add a line to `PRESETS` in `mkf/presets.py` and `mkf/static/lib.js`.
- **Failure rules:** edit `classify_failure` in `mkf/router.py` and add a test.

## Contributing

1. Fork and create a branch.
2. Make your change and add or update tests.
3. Run `python -m unittest discover -s tests` (and `node --test tests/ui/lib.test.js` if you touched `static/`).
4. Open a pull request describing the behaviour change.

## License

MIT
