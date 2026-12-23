"""Explicit protocol and endpoint allowlist for hosted text inference."""

from typing import Literal

HostedProvider = Literal["groq", "openrouter", "openai", "anthropic", "google", "opencode_go"]
ProviderType = Literal[
    "cloudflare", "ollama", "groq", "openrouter", "openai", "anthropic", "google", "opencode_go"
]

HOSTED = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "opencode_go": "https://opencode.ai/inference/go/openai/v1/chat/completions",
}
