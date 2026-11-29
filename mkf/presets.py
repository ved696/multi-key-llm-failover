from __future__ import annotations

from typing import Optional

PRESETS = [
    {"id": "gemini", "name": "Google Gemini", "kind": "openai-compatible", "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-3.8-flash"},
    {"id": "groq", "name": "Groq", "kind": "openai-compatible", "baseUrl": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile"},
    {"id": "openai", "name": "OpenAI", "kind": "openai-compatible", "baseUrl": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    {"id": "openrouter", "name": "OpenRouter", "kind": "openai-compatible", "baseUrl": "https://openrouter.ai/api/v1", "model": "openai/gpt-4o-mini"},
    {"id": "anthropic", "name": "Anthropic", "kind": "anthropic", "baseUrl": "https://api.anthropic.com", "model": "claude-haiku-5-5"},
    {"id": "deepseek", "name": "DeepSeek", "kind": "openai-compatible", "baseUrl": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"id": "mistral", "name": "Mistral", "kind": "openai-compatible", "baseUrl": "https://api.mistral.ai/v1", "model": "mistral-small-latest"},
    {"id": "xai", "name": "xAI", "kind": "openai-compatible", "baseUrl": "https://api.x.ai/v1", "model": "grok-4"},
    {"id": "cerebras", "name": "Cerebras", "kind": "openai-compatible", "baseUrl": "https://api.cerebras.ai/v1", "model": "llama-3.3-70b"},
    {"id": "custom", "name": "Custom (OpenAI-compatible)", "kind": "openai-compatible", "baseUrl": "", "model": ""},
    {"id": "custom-anthropic", "name": "Custom (Anthropic-compatible)", "kind": "anthropic", "baseUrl": "", "model": ""},
    {"id": "mock", "name": "Mock (testing, no network)", "kind": "mock", "baseUrl": "", "model": "mock-ok"},
]


def get_preset(preset_id: str) -> Optional[dict]:
    return next((p for p in PRESETS if p["id"] == preset_id), None)
