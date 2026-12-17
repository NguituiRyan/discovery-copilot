"""Minimal client for free, OpenAI-compatible chat endpoints.

Discovery Copilot only runs on models that anyone can use for free:
open-weight models on Groq's free tier (default), Google AI Studio's free
Gemini tier, OpenRouter ":free" models, or a local Ollama model.

Configuration (environment variables):
    LLM_PROVIDER   groq | gemini | openrouter | ollama | mock   (default: groq)
    LLM_API_KEY    the provider's free API key (not needed for ollama/mock)
    LLM_MODEL      optional override of the provider's default model
    LLM_BASE_URL   optional override of the provider's endpoint

"mock" is a deterministic stand-in used ONLY by the automated tests. It does
not call any model and must never be used for a demo.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

import httpx

PRESETS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",  # open-weight (Meta Llama 3.3), Groq free tier
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.0-flash",  # Google AI Studio free tier
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "llama3.1:8b",
    },
}


class LLMError(RuntimeError):
    """Raised when the model can't be reached or keeps returning bad output."""


@dataclass
class LLMConfig:
    provider: str
    base_url: str
    model: str
    api_key: str

    @classmethod
    def from_env(cls) -> "LLMConfig":
        provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
        preset = PRESETS.get(provider, {"base_url": "", "model": "mock"})
        return cls(
            provider=provider,
            base_url=os.getenv("LLM_BASE_URL", preset["base_url"]).rstrip("/"),
            model=os.getenv("LLM_MODEL", preset["model"]),
            api_key=os.getenv("LLM_API_KEY", ""),
        )

    def public_info(self) -> dict:
        """What the UI shows about the model in use (never the key)."""
        return {"provider": self.provider, "model": self.model}


class LLMClient:
    """Calls the model and returns parsed JSON, with retries.

    Every call is counted so the app can report calls and tokens per run,
    which the AI Disclosure Statement asks for.
    """

    def __init__(self, config: LLMConfig | None = None, mock=None):
        self.config = config or LLMConfig.from_env()
        self.mock = mock
        self.calls = 0
        self.tokens = 0

    def chat_json(self, system: str, user: str, *, temperature: float = 0.2,
                  max_retries: int = 2, task: str = "") -> dict:
        """Ask for a JSON object. Retries on network errors and invalid JSON."""
        if self.config.provider == "mock":
            if self.mock is None:
                raise LLMError("Mock provider selected but no mock function supplied.")
            self.calls += 1
            return self.mock(task, user)

        if self.config.provider != "ollama" and not self.config.api_key:
            raise LLMError(
                f"No API key set for {self.config.provider}. Create a free key and set LLM_API_KEY."
            )

        messages = [
            {"role": "system", "content": system + "\nRespond with one valid JSON object only."},
            {"role": "user", "content": user},
        ]
        last_error = ""
        for attempt in range(max_retries + 1):
            try:
                data = self._post(messages, temperature)
                self.calls += 1
                usage = data.get("usage") or {}
                self.tokens += int(usage.get("total_tokens") or 0)
                content = data["choices"][0]["message"]["content"]
                return parse_json(content)
            except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
                last_error = str(exc)
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                    time.sleep(4 * (attempt + 1))  # free tiers rate-limit; back off
                else:
                    time.sleep(1)
                messages.append({
                    "role": "user",
                    "content": "Your last reply was not valid JSON for the schema. Reply again with valid JSON only.",
                })
        raise LLMError(f"Model call failed after {max_retries + 1} tries: {last_error[:300]}")

    def _post(self, messages: list, temperature: float) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        body = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        with httpx.Client(timeout=90) as client:
            resp = client.post(f"{self.config.base_url}/chat/completions", headers=headers, json=body)
            if resp.status_code == 400 and "response_format" in resp.text:
                body.pop("response_format")  # some free endpoints don't support JSON mode
                resp = client.post(f"{self.config.base_url}/chat/completions", headers=headers, json=body)
            resp.raise_for_status()
            return resp.json()


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json(text: str) -> dict:
    """Parse a JSON object from model output, tolerating code fences and chatter."""
    cleaned = _FENCE.sub("", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object in model output")
        value = json.loads(cleaned[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("Model output is not a JSON object")
    return value
