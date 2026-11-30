# Multi-Key LLM Failover Chat (Python)

An original local-first desktop app for chatting with several model providers, switching keys when a provider fails, and tracking usage on this PC. When a key is rate-limited, out of quota or temporarily failing, the app switches to the next healthy key and **continues the same conversation with the full history**.

Pure Python 3.9+ (standard library; `certifi` only for HTTPS certificates). No Node.js, no build step, and it packages into a single executable with PyInstaller.

## Install the app

Download the installer for your operating system from [the latest release](https://github.com/ved696/multi-key-llm-failover/releases/latest):

- **Windows:** Run `MultiKeyFailover-Setup-windows-x64.exe`. It installs the app, adds it to the Start menu and Settings → Apps → Installed apps, and can optionally add a desktop shortcut. Windows may show a SmartScreen warning because the installer is not code-signed.
- **macOS:** Open `MultiKeyFailover-macos.pkg` and follow the installer. The app is installed in `/Applications` and appears in Launchpad. Because the installer and app are not signed or notarized, macOS may require Control-click → Open for the installer and again for the app.
- **Debian or Ubuntu Linux:** Install `MultiKeyFailover-linux-amd64.deb` by opening it in the Software app or running `sudo apt install ./MultiKeyFailover-linux-amd64.deb`. It registers the package and adds the app to the Applications menu. The app opens in your browser on Linux.

Windows and macOS open the app in its own window; closing the window quits it. Your keys, chats, and usage data stay on this computer between launches.

Your keys and chats stay saved between launches. Use **Chats** to reopen earlier conversations; **New chat** starts a separate thread without clearing them. If the app window cannot open (for example the Microsoft WebView2 runtime is missing), it opens in your browser instead and shows a **Quit** button.

## Run it from source (any OS)

```bash
pip install -r requirements.txt
python app.py              # app window on Windows, browser elsewhere
python app.py --browser    # force the browser
```

Options: `--port 9000`, `--no-browser` (server only). The port is fixed on purpose: the app keeps your keys and chat per address, so changing the port shows an empty app.

## Adding keys: just paste them

1. Click **Add API keys** and paste your key (or several, one per line). The app recognises the provider from the key itself (Google Gemini including the newer `AQ.` keys, OpenAI, Anthropic, Groq, OpenRouter, xAI, Cerebras), asks that provider which models the key can use, and picks a good current one. You never type a URL or a model name.
2. Keys that several providers share (a plain `sk-...`) are never guessed, so a key is never sent to the wrong company. Open **Options** and choose the provider.
3. If a provider retires a model later, the app notices, picks a current model automatically and carries on; the answer shows a short notice.
4. **Test** on a key shows the model's actual reply. **Delete all keys** clears the list. **Try the demo pool** adds fake keys (once) to see failover without real credentials.
5. Key manager extras: bulk add, reorder (Up/Down), enable/disable, edit (with *Find models*), import/export JSON.
6. Chat. Each answer shows which key answered, and a banner when a failover happened.

## Build the app yourself

PyInstaller builds for the OS it runs on, so build once per platform.

```bash
pip install -r requirements-dev.txt
python build.py          # Windows: .exe; macOS: .app; Linux: executable
```

The included GitHub workflow runs automated tests on pushes and pull requests. A version-tag push builds installable packages for Windows, Linux, and macOS.

### Publish a GitHub release

From the project folder, after you have made and saved your changes:

```bash
git add .
git commit -m "Describe the change"
git push origin main
git tag v1.3.7
git push origin v1.3.7
```

Use the next unused version tag each time (for example, `v1.3.8` after `v1.3.7`). Pushing the tag starts GitHub Actions. Once its **Build and publish desktop installers** run succeeds, GitHub automatically publishes these files on the Releases page:

- `MultiKeyFailover-Setup-windows-x64.exe` installs the app and registers it in Windows Installed apps.
- `MultiKeyFailover-linux-amd64.deb` installs the app and adds it to the Linux Applications menu.
- `MultiKeyFailover-macos.pkg` installs the app in `/Applications`; `MultiKeyFailover-macos.dmg` is a drag-to-Applications option.

The workflow builds each platform on its own GitHub runner, runs the Python test suite, creates native installers, and attaches the downloads to the tagged GitHub Release. No manual artifact download or release attachment is needed.

## Connect another app through the local API

The app exposes an OpenAI-compatible API at `http://127.0.0.1:8765/v1`. Create `.env.local` next to the app by copying `.env.example`, replace the provider key examples with your own, and set `LLM_GATEWAY_API_KEY` to a long private value. In the other app, use that URL as its OpenAI base URL and the gateway key as its API key. Use a model shown by `GET /v1/models`; use `auto` to let the pool try all enabled server-side keys in priority order. Chat requests support streaming and non-streaming replies. Streaming responses are buffered until one provider finishes so a mid-response failover never splices two answers. The endpoint is bound to this PC only, requires the gateway bearer key, and records request totals and estimated token usage in local analytics.

Browser-added keys and conversations are kept in that browser's local storage. While the app is running, browser-added keys are synced to its loopback-only gateway so connected local clients can use them; keys in `.env.local` are also available to connected clients. Usage values are estimates when providers do not report token metadata.

Open **API models** in the app to refresh the model catalog available to browser-added keys and keys in `.env.local`. Turn a model off to block it from `GET /v1/models` and reject gateway requests for that model; turn it back on to restore access. The catalog and block list are stored on this PC alongside analytics.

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

The browser owns the pool and chat (localStorage) and sends the pool with each request; the server returns status patches (cooldowns, usage) that the browser saves. Request history for the Analytics screen is stored locally in `%APPDATA%\\MultiKeyFailover\\usage.sqlite3` on Windows (or the platform config folder). It records request time, provider/model, outcome, latency, failovers, client app, and estimated input/output tokens. No prompt or response text is stored. Token values are estimates (about four characters per token), because provider usage metadata is not consistently available in streamed responses.

### Failure policy

| Condition | Key status | Behaviour |
|---|---|---|
| `429` | `cooldown` | `Retry-After` if sent, else your cooldown setting (default 60s). Quota wording with no `Retry-After` counts as `exhausted`. |
| `402`, or billing/credit/quota wording (also on `400`/`403`) | `exhausted` | Skipped until you reset, re-enable or edit it. |
| `408`, `5xx`, timeouts, dropped connections | `cooldown` | Short 15s cooldown (120s connect/idle timeout; model lookup timeout is 45s). |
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

Model names change often, so the app never relies on a fixed one: **Find models** asks the provider which models your key can use. If a model is retired later, the error says so in plain words and tells you to pick a new one.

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
node --test tests/ui/lib.test.js tests/ui/chat-history.test.js  # UI helpers and chat retention (Node 18+, no dependencies)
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

Copyright (c) 2026 Vedant Jadhav
