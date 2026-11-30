"""Unified provider adapters.

Every adapter is a generator ``stream(key, messages)`` that yields plain text chunks and raises
``UpstreamError`` on failure. Closing the generator closes the upstream connection.
"""
from __future__ import annotations

import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterator, List, Optional

from .models import KeyEntry, UpstreamError

# Applies to connecting and to each blocking read, so it doubles as an idle timeout.
# Give slower connections and providers more time to begin/respond before failing over.
REQUEST_TIMEOUT_S = 120
USER_AGENT = "MultiKeyFailover/1.0"
MOCK_TOKEN_DELAY_S = 0.035

ProviderStream = Callable[[KeyEntry, List[Dict[str, str]]], Iterator[str]]
_ssl_context: Optional[ssl.SSLContext] = None


def _context() -> ssl.SSLContext:
    global _ssl_context
    if _ssl_context is None:
        try:
            import certifi  # bundled by PyInstaller; avoids missing system CA stores
            _ssl_context = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _ssl_context = ssl.create_default_context()
    return _ssl_context


def _extract_message(body: str) -> str:
    try:
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, str):
            return err
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return err["message"]
        if isinstance(data, dict) and isinstance(data.get("message"), str):
            return data["message"]
    except ValueError:
        pass
    return body[:200]


def _parse_retry_after(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        return max(0, int(float(value) * 1000))
    except ValueError:
        return None


def _network_error(err: BaseException) -> UpstreamError:
    reason = getattr(err, "reason", err)
    if isinstance(err, (socket.timeout, TimeoutError)) or isinstance(reason, (socket.timeout, TimeoutError)):
        return UpstreamError("Request timed out", timeout=True)
    return UpstreamError(f"Network error: {reason}", network=True)


def _http_error(err: urllib.error.HTTPError) -> UpstreamError:
    try:
        body = err.read(1500).decode("utf-8", "replace")
    except Exception:
        body = ""
    return UpstreamError(
        f"HTTP {err.code}: {_extract_message(body) or err.reason}",
        status=err.code, body=body, retry_after_ms=_parse_retry_after(err.headers.get("Retry-After")),
    )


def error_from_payload(payload: object) -> UpstreamError:
    """Builds an UpstreamError from an error object embedded in a stream event."""
    p = payload if isinstance(payload, dict) else {}
    message = p.get("message") if isinstance(p.get("message"), str) else "Upstream stream error"
    tag = f"{p.get('type', '')} {p.get('status', '')} {p.get('code', '')} {message}"
    code = p.get("code")
    status = code if isinstance(code, int) and 100 <= code < 600 else None
    if status is None:
        if re.search(r"overloaded", tag, re.I):
            status = 529
        elif re.search(r"rate.?limit|resource_exhausted", tag, re.I):
            status = 429
        elif re.search(r"quota|billing|credit|insufficient", tag, re.I):
            status = 402
        elif re.search(r"authentication|unauthorized|permission", tag, re.I):
            status = 401
        elif re.search(r"invalid_request|not_found", tag, re.I):
            status = 400
        else:
            status = 500
    return UpstreamError(f"HTTP {status}: {message}", status=status, body=json.dumps(p)[:1500])


def _sse_data(url: str, headers: Dict[str, str], payload: dict) -> Iterator[str]:
    """POSTs JSON and yields the payload of each SSE `data:` line."""
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                 "User-Agent": USER_AGENT, **headers},
    )
    try:
        response = urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S, context=_context())
    except urllib.error.HTTPError as err:
        raise _http_error(err) from None
    except Exception as err:
        raise _network_error(err) from None
    try:
        for raw in response:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("data:"):
                yield line[5:].strip()
    except Exception as err:
        raise _network_error(err) from None
    finally:
        response.close()


def stream_openai_compatible(key: KeyEntry, messages: List[Dict[str, str]]) -> Iterator[str]:
    url = key.base_url.rstrip("/") + "/chat/completions"
    finished = False
    for data in _sse_data(url, {"Authorization": f"Bearer {key.api_key}"},
                          {"model": key.model, "messages": messages, "stream": True}):
        if data == "[DONE]":
            finished = True
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            raise error_from_payload(chunk["error"])
        choices = chunk.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        text = (choice.get("delta") or {}).get("content")
        if isinstance(text, str) and text:
            yield text
        if choice.get("finish_reason"):
            finished = True
    if not finished:
        raise UpstreamError("Stream ended unexpectedly", network=True)


def stream_anthropic(key: KeyEntry, messages: List[Dict[str, str]]) -> Iterator[str]:
    base = re.sub(r"/v1$", "", key.base_url.rstrip("/"))
    finished = False
    system = "\n\n".join(m["content"] for m in messages if m.get("role") in ("system", "developer"))
    conversation = [m for m in messages if m.get("role") in ("user", "assistant")]
    payload = {"model": key.model, "max_tokens": 4096, "stream": True, "messages": conversation}
    if system:
        payload["system"] = system
    for data in _sse_data(base + "/v1/messages",
                          {"x-api-key": key.api_key, "anthropic-version": "2023-06-01"},
                          payload):
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        delta = event.get("delta") or {}
        if kind == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
            yield delta["text"]
        elif kind == "error":
            raise error_from_payload(event.get("error"))
        elif kind == "message_stop":
            finished = True
            break
    if not finished:
        raise UpstreamError("Stream ended unexpectedly", network=True)


def stream_mock(key: KeyEntry, messages: List[Dict[str, str]]) -> Iterator[str]:
    """Offline provider. The model name selects the behaviour:
    mock-ok, mock-429, mock-quota, mock-500, mock-401, mock-400, mock-timeout, mock-midstream, mock-retired."""
    time.sleep(MOCK_TOKEN_DELAY_S * 4)
    failures = {
        "mock-429": UpstreamError("HTTP 429: Rate limit reached (simulated)", status=429, body="rate limit", retry_after_ms=20_000),
        "mock-quota": UpstreamError("HTTP 402: You exceeded your current quota (simulated)", status=402, body="quota"),
        "mock-500": UpstreamError("HTTP 503: Service unavailable (simulated)", status=503),
        "mock-401": UpstreamError("HTTP 401: Invalid API key (simulated)", status=401),
        "mock-400": UpstreamError("HTTP 400: Malformed request (simulated)", status=400),
        "mock-timeout": UpstreamError("Request timed out", timeout=True),
        "mock-retired": UpstreamError("HTTP 404: This model is no longer available", status=404, body="model no longer available"),
    }
    if key.model in failures:
        raise failures[key.model]
    last = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    quoted = last[:200].replace("\n", " ")
    reply = (f"Hello from **{key.label}** (`{key.model}`). I can see {len(messages)} message(s) of context. "
             f"You said:\n\n> {quoted}\n\nThis reply comes from the built-in mock provider, so no network call was made.")
    for i, token in enumerate(re.split(r"(?<=\s)", reply)):
        if key.model == "mock-midstream" and i == 8:
            raise UpstreamError("Connection reset mid-stream (simulated)", network=True)
        time.sleep(MOCK_TOKEN_DELAY_S)
        yield token


def get_provider(kind: str) -> ProviderStream:
    if kind == "anthropic":
        return stream_anthropic
    if kind == "mock":
        return stream_mock
    return stream_openai_compatible


_NOT_CHAT = re.compile(r"embed|whisper|tts|moderation|guard|imagen|veo|aqa|rerank|transcribe|dall-e|image", re.I)
MOCK_MODELS = ["mock-ok", "mock-429", "mock-quota", "mock-500", "mock-401", "mock-400", "mock-timeout", "mock-midstream", "mock-retired"]


def list_models(key: KeyEntry) -> List[str]:
    """Asks the provider which models this key can use, so users never have to guess a model name."""
    if key.kind == "mock":
        return list(MOCK_MODELS)
    base = key.base_url.rstrip("/")
    if key.kind == "anthropic":
        url = re.sub(r"/v1$", "", base) + "/v1/models?limit=100"
        headers = {"x-api-key": key.api_key, "anthropic-version": "2023-06-01"}
    else:
        url = base + "/models"
        headers = {"Authorization": f"Bearer {key.api_key}"}
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=45, context=_context()) as response:
            data = json.loads(response.read(2_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as err:
        raise _http_error(err) from None
    except ValueError:
        raise UpstreamError("The provider returned an unreadable model list.", network=True) from None
    except Exception as err:
        raise _network_error(err) from None
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = data.get("models") if isinstance(data, dict) and isinstance(data.get("models"), list) else []
    ids = set()
    for m in items:
        if isinstance(m, dict):
            name = str(m.get("id") or m.get("name") or "")
            ids.add(name[7:] if name.startswith("models/") else name)
    return sorted(i for i in ids if i and not _NOT_CHAT.search(i))


_NOT_PREFERRED = re.compile(r"preview|lite|image|thinking|exp\b|audio|realtime|search|live|vision|instruct-\d|nano", re.I)
_RULES = {
    "gemini": [r"^gemini-[\d.]+-flash$", r"^gemini-[\d.]+-flash", r"flash", r"pro"],
    "anthropic": [r"haiku", r"sonnet"],
    "openai": [r"^gpt-[\d.o]+-mini$", r"^gpt-[\d.o]+$"],
}


def _version(name: str) -> tuple:
    return tuple(float(n) for n in re.findall(r"\d+(?:\.\d+)?", name)[:3]) or (0.0,)


def pick_model(provider: str, models: List[str], default: str = "") -> str:
    """Chooses a sensible chat model from the list a key can use: the newest fast model for the provider."""
    for pattern in _RULES.get(provider, []):
        hits = [m for m in models if re.search(pattern, m) and not _NOT_PREFERRED.search(m)]
        if hits:
            return max(hits, key=_version)
    if default in models:
        return default
    return models[0] if models else default
